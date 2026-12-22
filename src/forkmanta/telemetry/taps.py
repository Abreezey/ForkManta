"""Real-time database write/read audit taps and strictly separated ground-truth channels.

Algorithm-facing snapshots NEVER expose storage-layer actor identities (PG role names,
Redis client sockets, or Qdrant listener ports). Ground-truth snapshots are exposed ONLY
through dedicated evaluator-only methods and saved separately from algorithm inputs.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import select
import socket
import threading
import time
from urllib import error, request

try:
    import redis
except ImportError:
    redis = None

from urllib import request as _urlreq
HOST = '127.0.0.1'
LOCAL = _urlreq.build_opener(_urlreq.ProxyHandler({}))


_MONITOR_PREFIX = re.compile(
    r'^(\d+(?:\.\d+)?)\s+\[(\d+)\s+([^\]]+)\]\s+(.*)$'
)


def _decode_redis_quoted(text):
    """Losslessly decode Redis sdscatrepr()-quoted argument tokens."""
    args = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        if text[i] != '"':
            j = i
            while j < n and not text[j].isspace():
                j += 1
            args.append(text[i:j])
            i = j
            continue
        i += 1  # skip opening quote
        buf = bytearray()
        while i < n and text[i] != '"':
            ch = text[i]
            if ch == '\\' and i + 1 < n:
                nxt = text[i + 1]
                if nxt == 'x' and i + 3 < n:
                    try:
                        buf.append(int(text[i + 2:i + 4], 16))
                        i += 4
                        continue
                    except ValueError:
                        pass
                esc = {
                    '\\': b'\\',
                    '"': b'"',
                    'n': b'\n',
                    'r': b'\r',
                    't': b'\t',
                    'a': b'\x07',
                    'b': b'\x08',
                }.get(nxt)
                if esc is not None:
                    buf.extend(esc)
                    i += 2
                    continue
            buf.extend(ch.encode('utf-8'))
            i += 1
        if i < n and text[i] == '"':
            i += 1
        args.append(buf.decode('utf-8', errors='replace'))
    return args


def parse_redis_monitor_line(line):
    """Parse a raw Redis MONITOR protocol line into structured fields."""
    if not isinstance(line, str):
        return None
    m = _MONITOR_PREFIX.match(line.strip())
    if not m:
        return None
    ts_sec, db_str, client, rest = m.groups()
    tokens = _decode_redis_quoted(rest)
    if not tokens:
        return None
    cmd = tokens[0].upper()
    args = tokens[1:]
    key = args[0] if args else None
    return dict(
        ts_ms=float(ts_sec) * 1000.0,
        db=int(db_str),
        client=client,
        cmd=cmd,
        key=key,
        args=args,
    )


class RedisGroundTruthMux:
    """Transparent loopback TCP mux giving each workflow a separate port to the same Redis.

    Because resources.discover() identifies Redis via INFO server (run_id) + CLIENT INFO (db),
    all mux ports resolve to the exact same physical Redis scope while the mux independently
    maps each upstream TCP socket address (127.0.0.1:<ephemeral>) to its true actor ('A', 'B',
    'C', 'external') strictly for post-hoc ground-truth evaluation.
    """

    def __init__(self, host, target_port, actors=('A', 'B', 'C', 'external')):
        self.host = host
        self.target_port = target_port
        self.actors = tuple(actors)
        self.ports = {}
        self._servers = {}
        self._threads = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # local_addr ("127.0.0.1:<port>") -> list of [connect_ts_ms, close_ts_ms_or_None, actor]
        self._upstream_history = {}
        self._active_sockets = set()

    def start(self):
        for actor in self.actors:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.host, 0))
            srv.listen(64)
            srv.settimeout(0.3)
            self.ports[actor] = srv.getsockname()[1]
            self._servers[actor] = srv
            t = threading.Thread(
                target=self._accept_loop,
                args=(actor, srv),
                name=f'tg-redis-mux-{actor}',
                daemon=True,
            )
            t.start()
            self._threads.append(t)
        return self

    def port_for(self, actor):
        return self.ports[actor]

    def _accept_loop(self, actor, srv):
        while not self._stop.is_set():
            try:
                client_sock, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=self._handle_conn,
                args=(actor, client_sock),
                name=f'tg-redis-conn-{actor}',
                daemon=True,
            )
            t.start()

    def _handle_conn(self, actor, client_sock):
        upstream = None
        local_addr = None
        entry = None
        try:
            upstream = socket.create_connection((self.host, self.target_port), timeout=5)
            upstream.settimeout(None)
            client_sock.settimeout(None)
            ip, port = upstream.getsockname()
            local_addr = f'{ip}:{port}'
            entry = [time.time() * 1000.0, None, actor]
            with self._lock:
                self._upstream_history.setdefault(local_addr, []).append(entry)
                self._active_sockets.add(client_sock)
                self._active_sockets.add(upstream)

            def pump(src, dst):
                try:
                    while not self._stop.is_set():
                        data = src.recv(65536)
                        if not data:
                            break
                        dst.sendall(data)
                except OSError:
                    pass
                finally:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass

            t1 = threading.Thread(target=pump, args=(client_sock, upstream), daemon=True)
            t2 = threading.Thread(target=pump, args=(upstream, client_sock), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except OSError:
            pass
        finally:
            if entry is not None:
                entry[1] = time.time() * 1000.0
            with self._lock:
                self._active_sockets.discard(client_sock)
                if upstream is not None:
                    self._active_sockets.discard(upstream)
            for s in (client_sock, upstream):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def resolve_actor(self, client_addr, ts_ms=None):
        """Resolve a Redis MONITOR client addr to its independent true actor ('A'|'B'|'C'|'external')."""
        if not client_addr:
            return 'unknown'
        with self._lock:
            hist = list(self._upstream_history.get(client_addr) or [])
        if not hist:
            # Connected directly to raw Redis port (outside workflow muxes) -> external writer
            return 'external'
        if ts_ms is None or len(hist) == 1:
            return hist[-1][2]
        # Match interval [connect_ts - 500ms, close_ts + 500ms]
        for start_ms, end_ms, actor in reversed(hist):
            if ts_ms >= start_ms - 500.0 and (end_ms is None or ts_ms <= end_ms + 500.0):
                return actor
        return hist[-1][2]

    def stop(self):
        self._stop.set()
        for srv in self._servers.values():
            try:
                srv.close()
            except OSError:
                pass
        with self._lock:
            socks = list(self._active_sockets)
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(1.0)


class RedisAuditTap:
    """Capture Redis commands via MONITOR with explicit disconnect/gap health tracking."""

    TRACKED_CMDS = frozenset({
        'SET', 'SETEX', 'PSETEX', 'MSET', 'DEL', 'UNLINK',
        'INCR', 'INCRBY', 'DECR', 'DECRBY',
        'LPUSH', 'RPUSH', 'LPOP', 'RPOP', 'LSET', 'LTRIM', 'LREM',
        'HSET', 'HDEL', 'EXPIRE', 'PEXPIRE', 'EXPIREAT', 'PEXPIREAT', 'PERSIST',
        'RENAME', 'RENAMENX',
        'GET', 'LRANGE', 'LLEN', 'EXISTS', 'TYPE',
    })

    def __init__(self, host, port, password, ignored_client_name='tg_inspector',
                 log_path=None, auto_reconnect=True):
        self.host = host
        self.port = port
        self.password = password
        self.ignored_client_name = ignored_client_name
        self.log_path = log_path
        self.auto_reconnect = auto_reconnect
        self.events = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._ignored_clients = set()
        self._seq = 0
        self._client = None
        self._thread = None
        self._error = None
        self._connected = False
        self._disconnected_unexpectedly = False
        self._disconnect_events = []
        self._gap_intervals = []
        self._errors = []
        self._started_ts_ms = None
        self._active_mon_sock = None
        self._hold_disconnected = threading.Event()

    def ignore_client(self, client_addr):
        with self._lock:
            self._ignored_clients.add(client_addr)

    def start(self):
        self._started_ts_ms = time.time() * 1000.0
        self._thread = threading.Thread(target=self._run, name='tg-redis-monitor', daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            raise TimeoutError('Redis MONITOR did not become ready')
        if self._error is not None:
            raise RuntimeError(f'Redis MONITOR failed: {self._error}') from self._error
        return self

    def _connect_client(self):
        return redis.Redis(
            host=self.host,
            port=self.port,
            password=self.password,
            decode_responses=True,
            socket_timeout=None,
            socket_connect_timeout=3,
        )

    def simulate_disconnect(self, hold=True):
        """Forcefully drop the MONITOR socket (for real telemetry-gap negative controls)."""
        if hold:
            self._hold_disconnected.set()
        sock = self._active_mon_sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass

    def resume_after_disconnect(self):
        """Allow MONITOR to reconnect after a simulated disconnect (gap interval stays recorded)."""
        self._hold_disconnected.clear()

    def _run(self):
        first_connect = True
        open_gap_start = None
        while not self._stop.is_set():
            if self._hold_disconnected.is_set():
                time.sleep(0.05)
                continue
            client = None
            try:
                client = self._connect_client()
                self._client = client
                with client.monitor() as mon:
                    self._active_mon_sock = getattr(mon.connection, '_sock', None)
                    with self._lock:
                        self._connected = True
                        if open_gap_start is not None:
                            self._gap_intervals.append([open_gap_start, time.time() * 1000.0])
                            open_gap_start = None
                    if first_connect:
                        first_connect = False
                        self._ready.set()
                    while not self._stop.is_set():
                        try:
                            buf = getattr(getattr(mon.connection, '_parser', None), '_buffer', None)
                            has_buffered = bool(buf is not None and getattr(buf, 'length', 0) > 0)
                            if not has_buffered:
                                sock = getattr(mon.connection, '_sock', None)
                                self._active_mon_sock = sock
                                if sock is None:
                                    raise redis.ConnectionError('MONITOR socket disappeared')
                                rlist, _, _ = select.select([sock], [], [], 0.2)
                                if not rlist:
                                    continue
                            line = mon.connection.read_response()
                        except (redis.ConnectionError, OSError, ValueError) as exc:
                            if not self._stop.is_set():
                                now_ms = time.time() * 1000.0
                                with self._lock:
                                    self._connected = False
                                    self._disconnected_unexpectedly = True
                                    self._disconnect_events.append(dict(ts_ms=now_ms, reason=str(exc)))
                                    self._errors.append(str(exc))
                                    if open_gap_start is None:
                                        open_gap_start = now_ms
                            break
                        if isinstance(line, bytes):
                            line = line.decode('utf-8', errors='replace')
                        ev = parse_redis_monitor_line(line)
                        if not ev:
                            continue
                        if ev['cmd'] == 'CLIENT' and len(ev['args']) >= 2:
                            if ev['args'][0].upper() == 'SETNAME' and ev['args'][1] == self.ignored_client_name:
                                self.ignore_client(ev['client'])
                            continue
                        with self._lock:
                            if ev['client'] in self._ignored_clients:
                                continue
                        if ev['cmd'] not in self.TRACKED_CMDS:
                            continue
                        with self._lock:
                            self._seq += 1
                            ev['seq'] = self._seq
                            self.events.append(ev)
                            if self.log_path is not None:
                                with self.log_path.open('a', encoding='utf8') as f:
                                    print(json.dumps(ev, ensure_ascii=False), file=f)
            except Exception as exc:
                if first_connect:
                    self._error = exc
                    self._ready.set()
                    return
                if not self._stop.is_set():
                    now_ms = time.time() * 1000.0
                    with self._lock:
                        self._connected = False
                        self._disconnected_unexpectedly = True
                        self._disconnect_events.append(dict(ts_ms=now_ms, reason=str(exc)))
                        self._errors.append(str(exc))
                        if open_gap_start is None:
                            open_gap_start = now_ms
            finally:
                self._active_mon_sock = None
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            if not self.auto_reconnect or self._stop.is_set():
                break
            time.sleep(0.1)

        with self._lock:
            self._connected = False
            if open_gap_start is not None:
                self._gap_intervals.append([open_gap_start, None])
        self._ready.set()

    def health(self, since_ts_ms=None):
        with self._lock:
            gaps = []
            for s, e in self._gap_intervals:
                if since_ts_ms is None or e is None or e >= since_ts_ms:
                    gaps.append([s, e])
            discs = [
                d for d in self._disconnect_events
                if since_ts_ms is None or d['ts_ms'] >= since_ts_ms
            ]
            # If currently disconnected unexpectedly (even before reconnect finishes), include open gap!
            if self._disconnected_unexpectedly and not self._connected and not self._stop.is_set():
                if not any(e is None for _, e in gaps):
                    start_t = discs[-1]['ts_ms'] if discs else (since_ts_ms or self._started_ts_ms or 0.0)
                    gaps.append([start_t, None])
            healthy = (not gaps) and (not discs) and self._connected
            return dict(
                store='redis',
                healthy=healthy,
                connected=self._connected,
                disconnected_unexpectedly=bool(discs or gaps),
                gap_intervals=gaps,
                disconnect_events=discs,
                errors=list(self._errors[-10:]),
                event_count=len(self.events),
            )

    def snapshot(self, since_seq=0, include_reads=True, sanitize=True):
        """Return Redis events. sanitize=True strips client socket addr for algorithm input."""
        reads = {'GET', 'LRANGE', 'LLEN', 'EXISTS', 'TYPE'}
        with self._lock:
            out = []
            for e in self.events:
                if e['seq'] <= since_seq:
                    continue
                if not include_reads and e['cmd'] in reads:
                    continue
                row = dict(e)
                if sanitize:
                    row['client'] = 'redacted'
                out.append(row)
            return out

    def raw_snapshot(self, since_seq=0, include_reads=True):
        """Evaluator-only snapshot retaining raw client socket addresses for mux ground truth."""
        return self.snapshot(since_seq=since_seq, include_reads=include_reads, sanitize=False)

    def current_seq(self):
        with self._lock:
            return self._seq

    def stop(self):
        self._stop.set()
        self._hold_disconnected.clear()
        sock = self._active_mon_sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(2)
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass


class PgAuditTap:
    """Install a native PostgreSQL DDL event trigger + row audit table in _forkmanta_audit."""

    def __init__(self, conn):
        self.conn = conn

    def install(self):
        self.conn.execute("""
            CREATE SCHEMA IF NOT EXISTS _forkmanta_audit;
            CREATE TABLE IF NOT EXISTS _forkmanta_audit.write_log (
                audit_id bigserial PRIMARY KEY,
                committed_at_ms double precision NOT NULL,
                txid bigint NOT NULL,
                backend_pid int NOT NULL,
                db_user text NOT NULL,
                table_name text NOT NULL,
                op text NOT NULL,
                row_id bigint,
                session_id text,
                message jsonb
            );
            CREATE OR REPLACE FUNCTION _forkmanta_audit.log_row() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER AS $$
            DECLARE
                rec jsonb;
                rid bigint := NULL;
                sid text := NULL;
                msg jsonb := NULL;
            BEGIN
                rec := to_jsonb(CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END);
                IF rec ? 'id' AND (rec->>'id') ~ '^[0-9]+$' THEN
                    rid := (rec->>'id')::bigint;
                END IF;
                IF rec ? 'session_id' THEN
                    sid := rec->>'session_id';
                END IF;
                IF rec ? 'message' THEN
                    msg := rec->'message';
                END IF;
                INSERT INTO _forkmanta_audit.write_log
                    (committed_at_ms, txid, backend_pid, db_user, table_name, op, row_id, session_id, message)
                VALUES (
                    extract(epoch from clock_timestamp()) * 1000.0,
                    pg_current_xact_id()::text::bigint,
                    pg_backend_pid(),
                    session_user,
                    TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME,
                    TG_OP,
                    rid,
                    sid,
                    msg
                );
                RETURN NULL;
            END;
            $$;
            CREATE OR REPLACE FUNCTION _forkmanta_audit.attach_trigger() RETURNS event_trigger
            LANGUAGE plpgsql SECURITY DEFINER AS $$
            DECLARE
                obj record;
            BEGIN
                FOR obj IN SELECT * FROM pg_event_trigger_ddl_commands()
                LOOP
                    IF obj.object_type = 'table' AND obj.schema_name = 'public' THEN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_trigger
                            WHERE tgname = '_tg_audit_trg'
                              AND tgrelid = obj.object_identity::regclass
                        ) THEN
                            EXECUTE format(
                                'CREATE TRIGGER _tg_audit_trg AFTER INSERT OR UPDATE OR DELETE ON %s FOR EACH ROW EXECUTE FUNCTION _forkmanta_audit.log_row()',
                                obj.object_identity
                            );
                        END IF;
                    END IF;
                END LOOP;
            END;
            $$;
            DROP EVENT TRIGGER IF EXISTS _tg_ddl_watch;
            CREATE EVENT TRIGGER _tg_ddl_watch ON ddl_command_end
                WHEN TAG IN ('CREATE TABLE')
                EXECUTE FUNCTION _forkmanta_audit.attach_trigger();
        """)
        existing = self.conn.execute("""
            SELECT schemaname || '.' || tablename
            FROM pg_tables
            WHERE schemaname = 'public'
        """).fetchall()
        for (tbl,) in existing:
            self.conn.execute(f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_trigger
                        WHERE tgname = '_tg_audit_trg' AND tgrelid = '{tbl}'::regclass
                    ) THEN
                        CREATE TRIGGER _tg_audit_trg AFTER INSERT OR UPDATE OR DELETE ON {tbl}
                        FOR EACH ROW EXECUTE FUNCTION _forkmanta_audit.log_row();
                    END IF;
                END $$;
            """)
        return self

    def health(self, tables=None):
        """Verify audit trigger presence and enabled state across target tables."""
        missing = []
        disabled = []
        checked = []
        if tables is None:
            rows = self.conn.execute(
                "SELECT schemaname || '.' || tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
            tables = [r[0] for r in rows]
        for tbl in tables:
            exists = self.conn.execute('SELECT to_regclass(%s)', (tbl,)).fetchone()[0]
            if not exists:
                continue
            checked.append(tbl)
            trg = self.conn.execute(
                "SELECT tgenabled FROM pg_trigger WHERE tgname = '_tg_audit_trg' AND tgrelid = %s::regclass",
                (tbl,),
            ).fetchone()
            if trg is None:
                missing.append(tbl)
            elif trg[0] == 'D':
                disabled.append(tbl)
        return dict(
            store='pg',
            healthy=(not missing) and (not disabled),
            checked_tables=checked,
            missing_triggers=missing,
            disabled_triggers=disabled,
        )

    def current_id(self):
        return self.conn.execute(
            'SELECT coalesce(max(audit_id), 0) FROM _forkmanta_audit.write_log'
        ).fetchone()[0]

    def fetch(self, since_audit_id=0, tables=None, sanitize=True):
        """Return PG write audit rows. sanitize=True masks db_user so algorithms cannot cheat."""
        sql_txt = (
            'SELECT audit_id, committed_at_ms, txid, backend_pid, db_user, '
            'table_name, op, row_id, session_id, message '
            'FROM _forkmanta_audit.write_log WHERE audit_id > %s'
        )
        params = [since_audit_id]
        if tables:
            sql_txt += ' AND table_name = ANY(%s)'
            params.append(list(tables))
        sql_txt += ' ORDER BY audit_id'
        rows = self.conn.execute(sql_txt, params).fetchall()
        return [
            dict(
                audit_id=r[0],
                ts_ms=r[1],
                txid=r[2],
                pid=r[3],
                db_user='redacted' if sanitize else r[4],
                table=r[5],
                op=r[6],
                row_id=r[7],
                session_id=r[8],
                message=r[9],
            )
            for r in rows
        ]

    def fetch_ground_truth(self, since_audit_id=0, tables=None):
        """Evaluator-only fetch preserving true PostgreSQL session_user role."""
        return self.fetch(since_audit_id=since_audit_id, tables=tables, sanitize=False)


_QDRANT_POINTS_RE = re.compile(r'^/collections/([^/]+)/points(?:/(search|query|delete|scroll))?$')


class QdrantAuditProxy:
    """Transparent loopback HTTP reverse proxy for Qdrant with separated ground-truth listeners.

    Algorithm-facing snapshot() NEVER exposes true_side. Dedicated per-actor loopback ports
    (url_for('A'), url_for('B'), url_for('external')) forward to the exact same physical Qdrant
    instance with the exact same API key so resources.discover() sees identical telemetry/aliases
    while ground_truth_snapshot() records the independent transport-layer actor for evaluation.
    """

    def __init__(self, target_url, log_path=None, gt_actors=('A', 'B', 'C', 'external')):
        self.target_url = target_url.rstrip('/')
        self.log_path = log_path
        self.gt_actors = tuple(gt_actors)
        self.events = []
        self._gt_events = []
        self._lock = threading.Lock()
        self._seq = 0
        self._server = None
        self._thread = None
        self._actor_servers = {}
        self._actor_threads = []
        self.url = None
        self.actor_urls = {}
        self._audit_enabled = True
        self._audit_gaps = []
        self._errors = []

    def _record(self, ev, true_side=None):
        with self._lock:
            if not self._audit_enabled:
                return
            self._seq += 1
            seq = self._seq
            alg_ev = dict(ev, seq=seq)
            self.events.append(alg_ev)
            gt_ev = dict(
                seq=seq,
                kind=ev.get('kind'),
                collection=ev.get('collection'),
                ts_start_ms=ev.get('ts_start_ms'),
                ts_end_ms=ev.get('ts_end_ms'),
                true_side=true_side or 'external',
                point_ids=[p['id'] for p in ev.get('points', [])] if ev.get('kind') == 'upsert' else ev.get('returned_ids', []),
            )
            self._gt_events.append(gt_ev)
            if self.log_path is not None:
                with self.log_path.open('a', encoding='utf8') as f:
                    print(json.dumps(alg_ev, ensure_ascii=False), file=f)

    def set_audit_enabled(self, enabled):
        """Toggle audit capture (used in real audit-gap negative controls)."""
        now_ms = time.time() * 1000.0
        with self._lock:
            if not enabled and self._audit_enabled:
                self._audit_gaps.append([now_ms, None])
            elif enabled and not self._audit_enabled:
                if self._audit_gaps and self._audit_gaps[-1][1] is None:
                    self._audit_gaps[-1][1] = now_ms
            self._audit_enabled = bool(enabled)

    def health(self, since_ts_ms=None):
        with self._lock:
            gaps = [
                [s, e] for s, e in self._audit_gaps
                if since_ts_ms is None or e is None or e >= since_ts_ms
            ]
            return dict(
                store='qdrant',
                healthy=bool(self._server is not None and self._audit_enabled and not gaps and not self._errors),
                running=self._server is not None,
                audit_enabled=self._audit_enabled,
                gap_intervals=gaps,
                errors=list(self._errors[-10:]),
                event_count=len(self.events),
            )

    def _make_handler(self, bound_actor=None):
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _forward(self, method):
                t_start = time.time() * 1000.0
                clen = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(clen) if clen > 0 else b''
                fwd_headers = {}
                for k, v in self.headers.items():
                    kl = k.lower()
                    if kl in ('host', 'content-length', 'connection', 'transfer-encoding', 'accept-encoding'):
                        continue
                    fwd_headers[k] = v
                fwd_headers['Accept-Encoding'] = 'identity'
                url = proxy.target_url + self.path
                req = request.Request(
                    url,
                    data=body if method in ('POST', 'PUT', 'PATCH', 'DELETE') else None,
                    headers=fwd_headers,
                    method=method,
                )
                try:
                    with LOCAL.open(req, timeout=30) as resp:
                        status = resp.status
                        resp_body = resp.read()
                        resp_ctype = resp.headers.get('Content-Type', 'application/json')
                except error.HTTPError as exc:
                    status = exc.code
                    resp_body = exc.read()
                    resp_ctype = exc.headers.get('Content-Type', 'application/json')
                except Exception as exc:
                    with proxy._lock:
                        proxy._errors.append(str(exc))
                    raise
                t_end = time.time() * 1000.0

                clean_path = self.path.split('?', 1)[0]
                m = _QDRANT_POINTS_RE.match(clean_path)
                if m and 200 <= status < 300:
                    col, sub = m.groups()
                    if method == 'PUT' and sub is None:
                        try:
                            req_json = json.loads(body.decode('utf8')) if body else {}
                        except ValueError:
                            req_json = {}
                        pts = []
                        if isinstance(req_json.get('points'), list):
                            for p in req_json['points']:
                                if isinstance(p, dict) and 'id' in p:
                                    pts.append(dict(id=str(p['id']), payload=p.get('payload') or {}))
                        elif isinstance(req_json.get('batch'), dict):
                            ids = req_json['batch'].get('ids') or []
                            payloads = req_json['batch'].get('payloads') or [{} for _ in ids]
                            for pid, pl in zip(ids, payloads):
                                pts.append(dict(id=str(pid), payload=pl or {}))
                        if pts:
                            proxy._record(dict(
                                kind='upsert',
                                collection=col,
                                ts_start_ms=t_start,
                                ts_end_ms=t_end,
                                points=pts,
                            ), true_side=bound_actor)
                    elif method == 'POST' and sub in ('search', 'query'):
                        try:
                            res_json = json.loads(resp_body.decode('utf8')) if resp_body else {}
                        except ValueError:
                            res_json = {}
                        res = res_json.get('result')
                        items = res.get('points', []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
                        returned_ids = [str(p['id']) for p in items if isinstance(p, dict) and 'id' in p]
                        proxy._record(dict(
                            kind='search',
                            collection=col,
                            ts_start_ms=t_start,
                            ts_end_ms=t_end,
                            returned_ids=returned_ids,
                        ), true_side=bound_actor)
                    elif method == 'POST' and sub == 'delete':
                        try:
                            req_json = json.loads(body.decode('utf8')) if body else {}
                        except ValueError:
                            req_json = {}
                        proxy._record(dict(
                            kind='delete',
                            collection=col,
                            ts_start_ms=t_start,
                            ts_end_ms=t_end,
                            body=req_json,
                        ), true_side=bound_actor)

                self.send_response(status)
                self.send_header('Content-Type', resp_ctype)
                self.send_header('Content-Length', str(len(resp_body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(resp_body)

            def do_GET(self):
                self._forward('GET')

            def do_POST(self):
                self._forward('POST')

            def do_PUT(self):
                self._forward('PUT')

            def do_PATCH(self):
                self._forward('PATCH')

            def do_DELETE(self):
                self._forward('DELETE')

        return Handler

    def start(self):
        self._server = ThreadingHTTPServer((HOST, 0), self._make_handler(bound_actor='external'))
        self.url = f'http://{HOST}:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, name='tg-qdrant-proxy', daemon=True)
        self._thread.start()
        for actor in self.gt_actors:
            srv = ThreadingHTTPServer((HOST, 0), self._make_handler(bound_actor=actor))
            self._actor_servers[actor] = srv
            self.actor_urls[actor] = f'http://{HOST}:{srv.server_port}'
            t = threading.Thread(target=srv.serve_forever, name=f'tg-qdrant-proxy-{actor}', daemon=True)
            t.start()
            self._actor_threads.append(t)
        return self

    def url_for(self, actor):
        return self.actor_urls.get(actor, self.url)

    def snapshot(self, since_seq=0):
        """Algorithm-visible Qdrant audit events (contains ZERO true_side fields)."""
        with self._lock:
            return [dict(e) for e in self.events if e['seq'] > since_seq]

    def ground_truth_snapshot(self, since_seq=0):
        """Evaluator-only Qdrant ground-truth events with independent transport true_side."""
        with self._lock:
            return [dict(e) for e in self._gt_events if e['seq'] > since_seq]

    def current_seq(self):
        with self._lock:
            return self._seq

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        for srv in self._actor_servers.values():
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self._actor_servers.clear()
