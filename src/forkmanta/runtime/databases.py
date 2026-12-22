"""Disposable loopback database manager for ForkManta Runtime (PostgreSQL, Redis, Qdrant).

Uses configured local binaries from `RuntimeConfig` (zero hardcoded personal paths) and
wires `forkmanta.telemetry.taps` directly for strictly separated algorithm vs ground-truth audits.
"""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack
import json
import os
from pathlib import Path
import random
import secrets
import socket
import subprocess
from tempfile import NamedTemporaryFile
import threading
import time
from typing import Any
from urllib import request

from .config import RuntimeConfig

HOST = "127.0.0.1"
LOCAL = request.build_opener(request.ProxyHandler({}))
_PORT_LOCK = threading.Lock()
_RECENT_PORTS: deque[int] = deque(maxlen=64)


def free_port() -> int:
    """Allocate an available loopback TCP port, preferring 16000-44000 to avoid
    Windows Hyper-V/WinNAT excluded ephemeral port ranges (49152-65535)."""
    with _PORT_LOCK:
        for _ in range(80):
            cand = random.randint(16000, 44000)
            if cand in _RECENT_PORTS:
                continue
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind((HOST, cand))
                    _RECENT_PORTS.append(cand)
                    return cand
            except OSError:
                continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((HOST, 0))
            port = int(s.getsockname()[1])
            _RECENT_PORTS.append(port)
            return port


def stop_proc(p: subprocess.Popen | None) -> None:
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)


def wait_ready(p: subprocess.Popen, check_fn) -> None:
    for _ in range(180):
        if p.poll() is not None:
            raise RuntimeError(f"{Path(str(p.args[0])).name} exited early with code {p.returncode}")
        try:
            if check_fn():
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise TimeoutError(f"Timed out waiting for {p.args[0]}")


class IsolatedDatabases(ExitStack):
    """Spawns ephemeral loopback PG / Redis / Qdrant instances inside a run directory."""

    def __init__(self, root: Path, cfg: RuntimeConfig):
        super().__init__()
        self.root = Path(root)
        self.cfg = cfg
        self.qkey = secrets.token_hex(20)
        self.pw = secrets.token_hex(20)
        self.rpw = secrets.token_hex(20)
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                "LOCALAPPDATA", "PATHEXT", "PATH", "SYSTEMDRIVE", "HOMEDRIVE", "HOMEPATH",
                "HOME", "LANG", "LC_ALL",
            )
        }
        self.pg = None
        self.r = None
        self.pgport: int | None = None
        self.rport: int | None = None
        self.qport: int | None = None
        self.qgrpc: int | None = None
        self.qurl: str | None = None
        self.roles: dict[str, str] = {}
        self.pg_tap = None
        self.redis_tap = None
        self.redis_mux = None
        self.qdrant_proxy = None
        self._audit = False
        self._persist = False
        self._pg_started = False
        self._kv_started = False
        self._qd_started = False
        self._redis_proc = None
        self._qdrant_proc = None
        self._redis_log = None
        self._qdrant_log = None

    def _pg_exe(self, name: str) -> str:
        if not self.cfg.pg_bin_dir:
            raise RuntimeError("PostgreSQL binaries not configured (set FORKMANTA_PG_BIN or run `forkmanta runtime doctor`).")
        d = Path(self.cfg.pg_bin_dir)
        for cand in (d / f"{name}.exe", d / name):
            if cand.exists():
                return str(cand)
        raise FileNotFoundError(f"Missing PostgreSQL executable {name} under {d}")

    def start(self, *, pg: bool = True, kv: bool = True, qd: bool = True, audit: bool = True, persist: bool = False) -> None:
        self._audit = audit
        self._persist = persist
        if pg:
            self.start_postgres()
            if audit:
                from ..telemetry.taps import PgAuditTap
                self.pg_tap = PgAuditTap(self.pg).install()
        if kv:
            self.start_redis(persist=persist)
            if audit:
                from ..telemetry.taps import RedisGroundTruthMux
                self.redis_mux = RedisGroundTruthMux(HOST, self.rport).start()
                self.callback(self.redis_mux.stop)
                self._start_redis_tap()
        if qd:
            self.start_qdrant()
            if audit:
                from ..telemetry.taps import QdrantAuditProxy
                self.qdrant_proxy = QdrantAuditProxy(
                    self.qurl,
                    log_path=self.root / "qdrant_audit.jsonl",
                ).start()
                self.callback(self.qdrant_proxy.stop)

    def redis_port_for(self, side: str) -> int:
        if self.redis_mux is not None and side in self.redis_mux.ports:
            return int(self.redis_mux.port_for(side))
        assert self.rport is not None
        return self.rport

    def qdrant_url_for(self, side: str) -> str:
        if self.qdrant_proxy is not None:
            return str(self.qdrant_proxy.url_for(side))
        assert self.qurl is not None
        return self.qurl

    def pg_role_for(self, role: str, side: str | None = None) -> str:
        if role == "memory" and side and self._audit:
            cand = f"tg_memory_{side.lower()}"
            if cand in self.roles:
                return cand
        return "tg_" + role

    def _start_redis_tap(self) -> None:
        from ..telemetry.taps import RedisAuditTap
        self.redis_tap = RedisAuditTap(
            HOST, self.rport, self.rpw,
            ignored_client_name="tg_inspector",
            log_path=self.root / "redis_audit.jsonl",
        ).start()
        self.callback(lambda: self.redis_tap and self.redis_tap.stop())
        self.r.ping()
        self._ignore_inspector_client()

    def _ignore_inspector_client(self) -> None:
        if not self.redis_tap or not self.r:
            return
        try:
            for info in self.r.client_list():
                if info.get("name") == "tg_inspector" and info.get("addr"):
                    self.redis_tap.ignore_client(info["addr"])
        except Exception:
            pass

    def _stop_pg(self) -> None:
        if self.pg is not None:
            try:
                self.pg.close()
            except Exception:
                pass
            self.pg = None
        data = self.root / "pgdata"
        if (data / "postmaster.pid").exists():
            subprocess.run(
                [self._pg_exe("pg_ctl"), "-D", str(data), "-w", "-m", "fast", "stop"],
                env=self.env, check=False, timeout=40,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

    def start_postgres(self) -> None:
        import psycopg
        from psycopg import sql
        from urllib import parse

        if self.cfg.external_pg_url:
            u = parse.urlsplit(self.cfg.external_pg_url)
            self._pg_external = True
            self._pg_ext_host = u.hostname or HOST
            self.pgport = int(u.port or 5432)
            self._pg_ext_db = (u.path or "/postgres").lstrip("/") or "postgres"
            self._pg_ext_user = u.username or "postgres"
            self.pw = u.password or ""
            self.pg = psycopg.connect(
                host=self._pg_ext_host, port=self.pgport, dbname=self._pg_ext_db,
                user=self._pg_ext_user, password=self.pw, connect_timeout=4, autocommit=True,
            )
            self._pg_started = True
            self.callback(self._stop_pg)
            self.roles = {}
            for user in ("tg_memory", "tg_reports", "tg_memory_a", "tg_memory_b", "tg_memory_c"):
                self.roles[user] = secrets.token_hex(20)
                exists = self.pg.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (user,)).fetchone()
                if exists:
                    self.pg.execute(sql.SQL("ALTER ROLE {} WITH LOGIN INHERIT PASSWORD {}").format(sql.Identifier(user), sql.Literal(self.roles[user])))
                else:
                    self.pg.execute(sql.SQL("CREATE ROLE {} LOGIN INHERIT PASSWORD {}").format(sql.Identifier(user), sql.Literal(self.roles[user])))
            self.pg.execute("GRANT CREATE ON SCHEMA public TO tg_memory")
            for member in ("tg_memory_a", "tg_memory_b", "tg_memory_c"):
                self.pg.execute(sql.SQL("GRANT tg_memory TO {}").format(sql.Identifier(member)))
            return

        self._pg_external = False
        self._pg_ext_host = HOST
        self._pg_ext_db = "postgres"
        self._pg_ext_user = "lab"
        self.pgport = free_port()
        data = self.root / "pgdata"
        with (self.root / "initdb.log").open("wb") as f:
            with NamedTemporaryFile("w", dir=self.root, delete=False) as tmp:
                tmp.write(self.pw + "\n")
                tmp_name = tmp.name
            try:
                subprocess.run(
                    [self._pg_exe("initdb"), "-D", str(data), "-U", "lab", "--pwfile=" + tmp_name, "-A", "scram-sha-256", "-E", "UTF8", "--locale=C", "--no-sync"],
                    stdout=f, stderr=subprocess.STDOUT, check=True, env=self.env, timeout=90,
                )
            finally:
                try:
                    Path(tmp_name).unlink(missing_ok=True)
                except Exception:
                    pass
        subprocess.run(
            [self._pg_exe("pg_ctl"), "-D", str(data), "-w", "-l", str(self.root / "postgres.log"), "-o", f"-h {HOST} -p {self.pgport}", "start"],
            env=self.env, check=True, timeout=90,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self._pg_started = True
        self.callback(self._stop_pg)
        self.pg = psycopg.connect(**self.pg_args("lab"), autocommit=True)
        self.roles = {}
        for user in ("tg_memory", "tg_reports", "tg_memory_a", "tg_memory_b", "tg_memory_c"):
            self.roles[user] = secrets.token_hex(20)
            self.pg.execute(sql.SQL("CREATE ROLE {} LOGIN INHERIT PASSWORD {}").format(sql.Identifier(user), sql.Literal(self.roles[user])))
        self.pg.execute("GRANT CREATE ON SCHEMA public TO tg_memory")
        for member in ("tg_memory_a", "tg_memory_b", "tg_memory_c"):
            self.pg.execute(sql.SQL("GRANT tg_memory TO {}").format(sql.Identifier(member)))
            self.pg.execute(sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT ALL ON TABLES TO tg_memory").format(sql.Identifier(member)))
            self.pg.execute(sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT ALL ON SEQUENCES TO tg_memory").format(sql.Identifier(member)))
        self.pg.execute("ALTER DEFAULT PRIVILEGES FOR ROLE tg_memory IN SCHEMA public GRANT ALL ON TABLES TO tg_memory")
        self.pg.execute("ALTER DEFAULT PRIVILEGES FOR ROLE tg_memory IN SCHEMA public GRANT ALL ON SEQUENCES TO tg_memory")
        self.pg.execute("CREATE TABLE parcels (depot text PRIMARY KEY, boxes integer NOT NULL)")
        self.pg.execute("INSERT INTO parcels VALUES ('Orchid', 37), ('Maple', 64)")
        self.pg.execute("GRANT SELECT ON parcels TO tg_reports")
        self.pg.execute("ALTER ROLE tg_reports SET default_transaction_read_only=on")
        self.pg.execute("ALTER ROLE tg_reports SET statement_timeout='3s'")

    def pg_args(self, role: str) -> dict[str, Any]:
        ext_host = getattr(self, "_pg_ext_host", HOST)
        ext_db = getattr(self, "_pg_ext_db", "postgres")
        ext_user = getattr(self, "_pg_ext_user", "lab")
        return dict(
            host=ext_host,
            port=self.pgport,
            dbname=ext_db,
            user=ext_user if role == "lab" else role,
            password=self.pw if role == "lab" else self.roles[role],
            connect_timeout=4,
        )

    def _spawn_redis(self, persist: bool = False) -> None:
        import redis

        if not self.cfg.redis_bin or not Path(self.cfg.redis_bin).exists():
            raise RuntimeError("Redis server binary not configured (set FORKMANTA_REDIS_BIN).")
        if self._redis_log is None:
            self._redis_log = self.enter_context((self.root / "redis.log").open("wb"))
        rdir = self.root / "redisdata"
        if persist:
            rdir.mkdir(exist_ok=True)
            cfg_txt = (
                f"bind {HOST}\nport {self.rport}\nrequirepass {self.rpw}\n"
                f'dir "{rdir.as_posix()}"\nappendonly yes\nappendfsync always\nsave 60 1\n'
            )
        else:
            cfg_txt = f'bind {HOST}\nport {self.rport}\nrequirepass {self.rpw}\nsave ""\nappendonly no\n'
        p = subprocess.Popen(
            [self.cfg.redis_bin, "-"],
            cwd=str(self.root),
            stdin=subprocess.PIPE,
            stdout=self._redis_log,
            stderr=subprocess.STDOUT,
            env=self.env,
        )
        assert p.stdin is not None
        p.stdin.write(cfg_txt.encode())
        p.stdin.close()
        self._redis_proc = p
        self.r = redis.Redis(
            host=HOST,
            port=self.rport,
            password=self.rpw,
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=3,
            client_name="tg_inspector",
        )
        wait_ready(p, self.r.ping)

    def _stop_redis(self) -> None:
        if self.r is not None:
            try:
                self.r.close()
            except Exception:
                pass
            self.r = None
        if self._redis_proc is not None:
            stop_proc(self._redis_proc)
            self._redis_proc = None

    def start_redis(self, persist: bool = False) -> None:
        import redis
        from urllib import parse

        if (not self.cfg.redis_bin or not Path(self.cfg.redis_bin).exists()) and self.cfg.external_redis_url:
            u = parse.urlsplit(self.cfg.external_redis_url)
            self._redis_external = True
            self.rport = int(u.port or 6379)
            self.rpw = u.password or ""
            ext_host = u.hostname or HOST
            ext_db = int((u.path or "/0").lstrip("/") or "0")
            self.r = redis.Redis(
                host=ext_host,
                port=self.rport,
                db=ext_db,
                password=self.rpw or None,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=3,
                client_name="tg_inspector",
            )
            self.r.ping()
            self._kv_started = True
            self.callback(self._stop_redis)
            return

        self._redis_external = False
        self.rport = free_port()
        self._spawn_redis(persist=persist)
        self._kv_started = True
        self.callback(self._stop_redis)

    def _spawn_qdrant(self) -> None:
        if not self.cfg.qdrant_bin or not Path(self.cfg.qdrant_bin).exists():
            raise RuntimeError("Qdrant binary not configured (set FORKMANTA_QDRANT_BIN).")
        if self._qdrant_log is None:
            self._qdrant_log = self.enter_context((self.root / "qdrant.log").open("wb"))
        env = dict(
            self.env,
            QDRANT__SERVICE__HOST=HOST,
            QDRANT__SERVICE__HTTP_PORT=str(self.qport),
            QDRANT__SERVICE__GRPC_PORT=str(self.qgrpc),
            QDRANT__TELEMETRY_DISABLED="true",
            QDRANT__SERVICE__API_KEY=self.qkey,
            QDRANT__SERVICE__MAX_WORKERS="2",
            QDRANT__STORAGE__PERFORMANCE__MAX_SEARCH_THREADS="2",
        )
        p = subprocess.Popen(
            [self.cfg.qdrant_bin, "--disable-telemetry"],
            cwd=str(self.root),
            stdout=self._qdrant_log,
            stderr=subprocess.STDOUT,
            env=env,
        )
        self._qdrant_proc = p
        wait_ready(p, lambda: self.q("/collections") is not None)

    def _stop_qdrant(self) -> None:
        if self._qdrant_proc is not None:
            stop_proc(self._qdrant_proc)
            self._qdrant_proc = None

    def start_qdrant(self) -> None:
        if (not self.cfg.qdrant_bin or not Path(self.cfg.qdrant_bin).exists()) and self.cfg.external_qdrant_url:
            self._qdrant_external = True
            self.qurl = self.cfg.external_qdrant_url.rstrip("/")
            self.qkey = os.environ.get("FORKMANTA_QDRANT_API_KEY", "")
            # Probe connectivity honestly before proceeding
            if self.q("/collections") is None:
                raise RuntimeError(f"External Qdrant service unreachable: {self.qurl}")
            self._qd_started = True
            return

        self._qdrant_external = False
        self.qport = free_port()
        self.qgrpc = free_port()
        self.qurl = f"http://{HOST}:{self.qport}"
        self._spawn_qdrant()
        self._qd_started = True
        self.callback(self._stop_qdrant)

    def restart_all(self) -> dict[str, Any]:
        """Cold-restart all active isolated databases from persisted disk storage."""
        if getattr(self, "_pg_external", False) or getattr(self, "_redis_external", False) or getattr(self, "_qdrant_external", False):
            raise RuntimeError(
                "外部服务 URL/Docker 模式不支持由 ForkManta 进程直接冷重启数据库；请改用 restart_mode=n8n 或使用本地原生二进制隔离实例。"
            )
        import psycopg

        info: dict[str, Any] = {}
        if self._pg_started:
            pid_file = self.root / "pgdata" / "postmaster.pid"
            old_pid = int(pid_file.read_text(encoding="utf8").splitlines()[0])
            self._stop_pg()
            data = self.root / "pgdata"
            subprocess.run(
                [self._pg_exe("pg_ctl"), "-D", str(data), "-w", "-l", str(self.root / "postgres.log"), "-o", f"-h {HOST} -p {self.pgport}", "start"],
                env=self.env, check=True, timeout=90,
            )
            self.pg = psycopg.connect(**self.pg_args("lab"), autocommit=True)
            new_pid = int(pid_file.read_text(encoding="utf8").splitlines()[0])
            if self.pg_tap is not None:
                self.pg_tap.conn = self.pg
            info["postgres"] = dict(previous_pid=old_pid, current_pid=new_pid, port=self.pgport)

        if self._kv_started:
            old_pid = self._redis_proc.pid if self._redis_proc else None
            old_run_id = self.r.info("server")["run_id"]
            if self.redis_tap is not None:
                self.redis_tap.stop()
                self.redis_tap = None
            self._stop_redis()
            self._spawn_redis(persist=self._persist)
            new_pid = self._redis_proc.pid if self._redis_proc else None
            new_run_id = self.r.info("server")["run_id"]
            if self._audit:
                self._start_redis_tap()
            info["redis"] = dict(
                previous_pid=old_pid,
                current_pid=new_pid,
                previous_run_id=old_run_id,
                current_run_id=new_run_id,
                persistent_aof=self._persist,
                port=self.rport,
            )

        if self._qd_started:
            old_pid = self._qdrant_proc.pid if self._qdrant_proc else None
            self._stop_qdrant()
            self._spawn_qdrant()
            new_pid = self._qdrant_proc.pid if self._qdrant_proc else None
            info["qdrant"] = dict(previous_pid=old_pid, current_pid=new_pid, port=self.qport)

        (self.root / "db-restart.json").write_text(json.dumps(info, indent=2), encoding="utf8")
        return info

    def q(self, path: str, body: Any = None, method: str | None = None) -> Any:
        assert self.qurl is not None
        req = request.Request(
            self.qurl + path,
            None if body is None else json.dumps(body).encode(),
            headers={"api-key": self.qkey, "Content-Type": "application/json"},
            method=method,
        )
        with LOCAL.open(req, timeout=15) as resp:
            data = json.load(resp)
            return data.get("result", data)

    def make_collection(self, name: str, size: int = 384) -> None:
        self.q(f"/collections/{name}", dict(vectors=dict(size=size, distance="Cosine")), "PUT")

    def points(self, name: str, with_vector: bool = False) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        offset = None
        while True:
            body: dict[str, Any] = dict(limit=100, with_payload=True, with_vector=with_vector)
            if offset is not None:
                body["offset"] = offset
            res = self.q(f"/collections/{name}/points/scroll", body, "POST")
            out.extend(res.get("points") or [])
            offset = res.get("next_page_offset")
            if offset is None:
                break
        return out

    def upsert_points(self, name: str, pts: list[dict[str, Any]]) -> int:
        if not pts:
            return 0
        payload_pts = [
            dict(id=p["id"], vector=p["vector"], payload=p.get("payload") or {})
            for p in pts
            if p.get("vector") is not None
        ]
        if not payload_pts:
            return 0
        self.q(f"/collections/{name}/points?wait=true", dict(points=payload_pts), "PUT")
        return len(payload_pts)

    def copy_points(self, src: str, dst: str, point_ids: list[str] | None = None) -> int:
        pts = self.points(src, with_vector=True)
        if point_ids is not None:
            want = {str(x) for x in point_ids}
            pts = [p for p in pts if str(p["id"]) in want]
        return self.upsert_points(dst, pts)
