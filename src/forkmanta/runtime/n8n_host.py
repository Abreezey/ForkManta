"""Self-contained isolated n8n host lifecycle manager for ForkManta Runtime.

Zero global state and zero `import lab` dependency: each experiment runs its own
disposable loopback n8n instance with an isolated `N8N_USER_FOLDER` and SQLite DB.
"""
from __future__ import annotations

from contextlib import ExitStack
import http.cookiejar
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import threading
import time
from typing import Any
from urllib import error, request

from .config import RuntimeConfig
from .databases import HOST, LOCAL, free_port, stop_proc


class IsolatedN8nHost(ExitStack):
    """Spawns and manages a disposable loopback n8n instance + local HTTP gateway server."""

    def __init__(self, run_dir: Path, cfg: RuntimeConfig, handler_cls):
        super().__init__()
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg
        self.port = free_port()
        self.broker_port = free_port()
        self.base_url = f"http://{HOST}:{self.port}"
        self.editor = request.build_opener(
            request.ProxyHandler({}),
            request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        self.server = ThreadingHTTPServer((HOST, 0), handler_cls)
        self.service_url = f"http://{HOST}:{self.server.server_port}"
        self._srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._proc: subprocess.Popen | None = None
        self._log_file = None
        self.sqlite_path = self.run_dir / ".n8n" / "database.sqlite"

    def _build_env(self) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "SYSTEMROOT", "PATH", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                "LOCALAPPDATA", "COMSPEC", "PATHEXT", "WINDIR", "HOME",
            )
        }
        env.update(
            N8N_USER_FOLDER=str(self.run_dir),
            N8N_HOST=HOST,
            N8N_LISTEN_ADDRESS=HOST,
            N8N_PORT=str(self.port),
            WEBHOOK_URL=self.base_url + "/",
            N8N_SECURE_COOKIE="false",
            N8N_DIAGNOSTICS_ENABLED="false",
            N8N_VERSION_NOTIFICATIONS_ENABLED="false",
            N8N_TEMPLATES_ENABLED="false",
            N8N_PERSONALIZATION_ENABLED="false",
            N8N_COMMUNITY_PACKAGES_ENABLED="false",
            N8N_RUNNERS_BROKER_PORT=str(self.broker_port),
            N8N_SSRF_PROTECTION_ENABLED="true",
            N8N_SSRF_BLOCKED_IP_RANGES="0.0.0.0/0,::/0",
            N8N_SSRF_ALLOWED_IP_RANGES="127.0.0.1/32",
            N8N_RUNNERS_BROKER_LISTEN_ADDRESS=HOST,
        )
        return env

    def _spawn_cmd(self) -> tuple[list[str], str]:
        if not self.cfg.n8n_entry or not Path(self.cfg.n8n_entry).exists():
            raise RuntimeError("Native n8n binary not found (set FORKMANTA_N8N_BIN or run `forkmanta runtime doctor`).")
        entry = Path(self.cfg.n8n_entry)
        cwd_path = Path(self.cfg.n8n_cwd) if self.cfg.n8n_cwd else self.run_dir
        if not cwd_path.exists():
            cwd_path.mkdir(parents=True, exist_ok=True)
        if not cwd_path.is_dir():
            cwd_path = self.run_dir
        if entry.suffix.lower() in (".exe", ".cmd", ".bat"):
            return [str(entry), "start"], str(cwd_path)
        node = self.cfg.node_bin or "node"
        return [node, str(entry), "start"], str(cwd_path)

    def _wait_ready(self) -> None:
        assert self._proc is not None
        for _ in range(180):
            if self._proc.poll() is not None:
                raise RuntimeError(f"n8n exited early (code={self._proc.returncode}); see {self.run_dir / 'n8n.log'}")
            try:
                self.call("/healthz/readiness")
                return
            except Exception:
                time.sleep(1.0)
        raise TimeoutError("Timed out waiting for isolated n8n readiness")

    def _log_has_port_error(self, start_offset: int) -> bool:
        log_path = self.run_dir / "n8n.log"
        if not log_path.exists():
            return False
        try:
            with log_path.open("rb") as f:
                f.seek(max(0, start_offset))
                tail = f.read().decode("utf8", errors="ignore")
            return ("EACCES" in tail) or ("EADDRINUSE" in tail)
        except Exception:
            return False

    def start(self) -> None:
        self._srv_thread.start()
        self.callback(self.server.shutdown)
        log_path = self.run_dir / "n8n.log"
        self._log_file = self.enter_context(log_path.open("a", encoding="utf8"))
        self.callback(lambda: stop_proc(self._proc))
        cmd, cwd = self._spawn_cmd()
        last_err: Exception | None = None
        for attempt in range(3):
            offset = log_path.stat().st_size if log_path.exists() else 0
            self._proc = subprocess.Popen(cmd, cwd=cwd, env=self._build_env(), stdout=self._log_file, stderr=subprocess.STDOUT)
            try:
                self._wait_ready()
                last_err = None
                break
            except Exception as ex:
                last_err = ex
                stop_proc(self._proc)
                self._proc = None
                if attempt < 2 and self._log_has_port_error(offset):
                    self.port = free_port()
                    self.broker_port = free_port()
                    self.base_url = f"http://{HOST}:{self.port}"
                    time.sleep(0.3)
                    continue
                raise
        if last_err is not None:
            raise last_err
        self.call(
            "/rest/owner/setup",
            dict(email="lab@example.org", firstName="ForkManta", lastName="Runtime", password="Tmp9!" + secrets.token_hex(12)),
        )

    def restart(self, before_restart_fn=None) -> dict[str, Any]:
        """Real process restart of n8n (and optional full DB restart hook)."""
        prev_pid = self._proc.pid if self._proc else None
        # Clear any stuck workflow_publication_outbox entries before restart (prevents n8n 2.50 lockup)
        if self.sqlite_path.exists():
            try:
                with sqlite3.connect(self.sqlite_path) as con:
                    con.execute("DELETE FROM workflow_publication_outbox")
                    con.commit()
            except Exception:
                pass
        stop_proc(self._proc)
        self._proc = None
        db_info = before_restart_fn() if before_restart_fn else None
        cmd, cwd = self._spawn_cmd()
        self._proc = subprocess.Popen(cmd, cwd=cwd, env=self._build_env(), stdout=self._log_file, stderr=subprocess.STDOUT)
        self._wait_ready()
        info = dict(previous=prev_pid, current=self._proc.pid, databases=db_info, n8n_restarted=True, db_restarted=bool(db_info))
        (self.run_dir / "restart.json").write_text(json.dumps(info, indent=2), encoding="utf8")
        return info

    def call(self, path: str, data: Any = None, method: str | None = None, headers: dict[str, str] | None = None) -> Any:
        is_api = path.startswith("/rest/")
        req = request.Request(
            self.base_url + path,
            json.dumps(data).encode() if data is not None else None,
            {"Content-Type": "application/json", **(headers or {})},
            method=method,
        )
        try:
            with (self.editor if is_api else LOCAL).open(req, timeout=25) as r:
                if is_api:
                    return json.load(r)["data"]
                return r.status
        except error.HTTPError as ex:
            raise RuntimeError(f"n8n {path} HTTP {ex.code}: {ex.read()[:400]!r}") from None

    def toggle_workflow(self, wf_id: str, version_id: str, active: bool) -> dict[str, Any]:
        if active:
            return self.call(f"/rest/workflows/{wf_id}/activate", dict(versionId=version_id), method="POST")
        return self.call(f"/rest/workflows/{wf_id}/deactivate", {}, method="POST")

    def _probe_webhook_route_live(self, webhook_path: str, invoke_kind: str = "webhook") -> bool:
        """Non-mutating HTTP probe verifying n8n's Express router has registered the POST webhook in memory.

        A GET request never triggers a POST webhook:
          - Unregistered route -> HTTP 404 with 'is not registered' (without 'for GET')
          - Registered POST route -> HTTP 404 with 'not registered for GET' OR HTTP 200/405/400
        """
        suffix = f"/webhook/{webhook_path}/chat" if invoke_kind == "chat" else f"/webhook/{webhook_path}"
        req = request.Request(self.base_url + suffix, method="GET")
        try:
            with LOCAL.open(req, timeout=3):
                return True
        except error.HTTPError as ex:
            body = ""
            try:
                body = ex.read().decode("utf8", errors="ignore").lower()
            except Exception:
                pass
            if ex.code == 404:
                if "for get" in body or "not registered for get" in body:
                    return True
                return False
            # 400 / 401 / 405 / 500 on GET means the route exists in Express router
            return True
        except Exception:
            return False

    def wait_webhook_registered(
        self,
        wf_id: str,
        webhook_path: str,
        timeout_s: float = 20.0,
        *,
        live_probe: bool = True,
        invoke_kind: str = "webhook",
    ) -> float:
        t0 = time.monotonic()
        deadline = t0 + timeout_s
        db_seen = False
        while time.monotonic() < deadline:
            if not db_seen and self.sqlite_path.exists():
                try:
                    with sqlite3.connect(self.sqlite_path.as_uri() + "?mode=ro", uri=True) as con:
                        rows = con.execute(
                            "SELECT webhookPath FROM webhook_entity WHERE workflowId = ?",
                            (wf_id,),
                        ).fetchall()
                        if any(webhook_path in str(r[0]) for r in rows):
                            db_seen = True
                except Exception:
                    pass
            if db_seen:
                if not live_probe or self._probe_webhook_route_live(webhook_path, invoke_kind=invoke_kind):
                    return round(time.monotonic() - t0, 2)
            time.sleep(0.15)
        return round(time.monotonic() - t0, 2)

    def execution_rows(self, min_id: int = 0) -> list[list[Any]]:
        if not self.sqlite_path.exists():
            return []
        with sqlite3.connect(self.sqlite_path.as_uri() + "?mode=ro", uri=True) as con:
            rows = con.execute(
                "SELECT id, workflowId, status, mode, startedAt, stoppedAt FROM execution_entity WHERE id > ? ORDER BY id",
                (min_id,),
            ).fetchall()
            return [list(r) for r in rows]

    def max_execution_id(self) -> int:
        if not self.sqlite_path.exists():
            return 0
        try:
            with sqlite3.connect(self.sqlite_path.as_uri() + "?mode=ro", uri=True) as con:
                row = con.execute("SELECT COALESCE(MAX(id), 0) FROM execution_entity").fetchone()
                return int(row[0] or 0) if row else 0
        except Exception:
            return 0
