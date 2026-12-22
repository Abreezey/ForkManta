"""Concurrency-safe causal provenance tracking and selective state recovery.

Zero manual annotation and zero access to scenario expected/foreign labels.
All attribution is grounded in:
  1. Native n8n execution traces (workflowId, node runData, timestamps, inputs/outputs),
  2. Authenticated per-workflow LLM gateway calls (token -> side, tool_call_ids),
  3. Real database audit streams (Redis MONITOR, PostgreSQL DDL+row audit log, Qdrant HTTP proxy),
     with explicit telemetry health / gap verification.

Explicit 4-level attribution taxonomy:
  - attributed_exact:         proven writer side AND proven exact execution ID
  - attributed_side_only:     proven writer side, but >=2 same-side executions ambiguous
  - ambiguous_owner:          conflicting candidates across multiple writer sides
  - external_or_unattributed: no matching workflow execution (external/preexisting write)
  - insufficient_evidence:    telemetry disconnect/gap, approximate-only match, or unverified TTL
"""
from collections import Counter, defaultdict, deque
import hashlib
import json
import re
import time

try:
    from psycopg import sql
except ImportError:
    sql = None

from ..adapters.n8n_trace import message_signature, normalize_lc_message
from ..identity.resolver import resolve_identity_from_trace_and_flow
from .forensics import build_memory_forensics

NODE_TOL_MS = 15.0
EXEC_TOL_MS = 350.0
WINDOW_TOL_MS = 500.0
LOAD_FUTURE_TOL_MS = 50.0

STATUS_EXACT = 'attributed_exact'
STATUS_SIDE_ONLY = 'attributed_side_only'
STATUS_AMBIGUOUS_OWNER = 'ambiguous_owner'
STATUS_EXTERNAL = 'external_or_unattributed'
STATUS_INSUFFICIENT = 'insufficient_evidence'

ATTRIBUTED_STATUSES = frozenset({STATUS_EXACT, STATUS_SIDE_ONLY, 'attributed'})


def _is_exact_status(status):
    return status in (STATUS_EXACT, 'attributed')


def _is_attributed_status(status):
    return status in ATTRIBUTED_STATUSES


def _pick_narrowest_window(ts_ms, cands, start_key='start_ms', end_key='end_ms',
                           tiers=(15.0, 80.0, 350.0)):
    for tol in tiers:
        hit = [c for c in cands if _in_window(ts_ms, c.get(start_key), c.get(end_key), tol=tol)]
        if hit:
            return hit
    return []


def _canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def _sha256(obj):
    if isinstance(obj, bytes):
        data = obj
    elif isinstance(obj, str):
        data = obj.encode('utf-8', errors='replace')
    else:
        data = _canon(obj).encode('utf-8', errors='replace')
    return hashlib.sha256(data).hexdigest()


def _chunk_sig(content, metadata):
    return (str(content or ''), _canon(metadata or {}))


def _selector_regex(selector):
    parts = selector.split('{session}')
    if len(parts) == 1:
        return re.compile('^' + re.escape(selector) + '$')
    return re.compile('^' + re.escape(parts[0]) + '(?P<session>.+)' + re.escape(parts[-1]) + '$')


def _matches_selector(selector, key):
    if key is None:
        return False
    return _selector_regex(selector).fullmatch(key) is not None


def _in_window(ts_ms, start_ms, end_ms, tol=WINDOW_TOL_MS):
    if ts_ms is None or start_ms is None:
        return True
    lo = start_ms - tol
    hi = (end_ms if end_ms is not None else start_ms) + tol
    return lo <= ts_ms <= hi


def _identifier(name):
    return sql.Identifier(*name.split('.'))


def _live_get(mapping, scope, key):
    if not mapping:
        return None
    if (scope, key) in mapping:
        return mapping[(scope, key)]
    if f'{scope}::{key}' in mapping:
        return mapping[f'{scope}::{key}']
    return mapping.get(key)


def _parse_set_expiry_ms(cmd, args, event_ts_ms):
    """Extract (has_ttl, expires_at_ms, clears_ttl) from a Redis SET/SETEX/PSETEX command."""
    if cmd == 'SETEX' and len(args) >= 3:
        try:
            sec = float(args[1])
            return True, (event_ts_ms + sec * 1000.0 if event_ts_ms is not None else None), False
        except ValueError:
            return False, None, False
    if cmd == 'PSETEX' and len(args) >= 3:
        try:
            ms = float(args[1])
            return True, (event_ts_ms + ms if event_ts_ms is not None else None), False
        except ValueError:
            return False, None, False
    if cmd == 'SET' and len(args) >= 2:
        opts = [a.upper() for a in args[2:]]
        keep_ttl = 'KEEPTTL' in opts
        i = 0
        while i < len(opts):
            tok = opts[i]
            if tok in ('EX', 'PX', 'EXAT', 'PXAT') and i + 1 < len(args[2:]):
                try:
                    num = float(args[2 + i + 1])
                except ValueError:
                    i += 2
                    continue
                if tok == 'EX':
                    return True, (event_ts_ms + num * 1000.0 if event_ts_ms is not None else None), False
                if tok == 'PX':
                    return True, (event_ts_ms + num if event_ts_ms is not None else None), False
                if tok == 'EXAT':
                    return True, num * 1000.0, False
                if tok == 'PXAT':
                    return True, num, False
                i += 2
                continue
            i += 1
        # Plain SET without KEEPTTL clears any previous TTL in Redis
        return False, None, (not keep_ttl)
    return False, None, False


def _link_gateway_calls(executions, gateway_calls):
    """Map Gateway chat calls to their exact ExecutionTrace without forced same-side guessing."""
    chat_calls = [c for c in (gateway_calls or []) if c.get('kind') == 'chat']
    exec_calls = defaultdict(list)
    tool_call_owner = {}  # tool_call_id -> {side, exec_id, candidate_execs, ambiguous_exec, call_seq, t_start_ms}

    by_side = defaultdict(list)
    for ex in executions:
        if ex.get('side'):
            by_side[ex['side']].append(ex)

    for call in chat_calls:
        side = call.get('side')
        t_start = call.get('t_start_ms') or (call.get('time', 0) * 1000.0)
        reply_content = (call.get('reply') or {}).get('content') or ''
        tc_ids = list(call.get('tool_call_ids') or [])
        if not tc_ids:
            tc_ids = [
                t['id'] for t in ((call.get('reply') or {}).get('tool_calls') or [])
                if isinstance(t, dict) and t.get('id')
            ]
        user_msgs = [
            m.get('content') for m in (call.get('messages') or [])
            if m.get('role') == 'user' and isinstance(m.get('content'), str)
        ]
        last_u = user_msgs[-1].rstrip('\n') if user_msgs else ''
        prior_user_msgs = [u.rstrip('\n') for u in user_msgs[:-1]]

        candidates = []
        pool = by_side.get(side, []) if side else executions
        for ex in pool:
            if not _in_window(t_start, ex.get('run_start_ms'), ex.get('run_end_ms'), tol=300.0):
                continue
            ain = (ex.get('agent_input') or '').rstrip('\n')
            tin = ((ex.get('trigger') or {}).get('chat_input') or '').rstrip('\n')
            input_match = bool(last_u and (last_u == ain or last_u == tin))
            llm_runs = ex.get('llm_runs') or []
            llm_replies = [lr.get('reply_text') or '' for lr in llm_runs]
            reply_match = bool(reply_content and (ex.get('agent_output') == reply_content or reply_content in llm_replies))
            inner_tool_responses = [
                (tr.get('output') or {}).get('response')
                for tr in (ex.get('tool_runs') or [])
                if tr.get('kind') == 'toolVectorStore' and isinstance((tr.get('output') or {}).get('response'), str)
            ]
            is_inner_summary_call = bool(
                not call.get('tools')
                and reply_content
                and reply_content in inner_tool_responses
            )

            ex_mem_humans = None
            if ex.get('memory_loads'):
                ex_mem_humans = [
                    str(m.get('content', '')).rstrip('\n')
                    for m in (ex['memory_loads'][0].get('messages') or [])
                    if m.get('type') == 'human'
                ]
            if ex_mem_humans is not None and not is_inner_summary_call:
                if prior_user_msgs != ex_mem_humans:
                    if not (prior_user_msgs and ex_mem_humans and ex_mem_humans[-len(prior_user_msgs):] == prior_user_msgs):
                        continue

            matched_lr = [
                lr for lr in llm_runs
                if _in_window(t_start, lr['start_ms'], lr['end_ms'], tol=200.0)
                and (not reply_content or lr.get('reply_text') == reply_content)
                and (not tc_ids or lr.get('reply_text') == '' or ex.get('tool_runs'))
            ]
            if tc_ids and not ex.get('tool_runs'):
                continue
            if last_u and (ain or tin) and not input_match:
                if not (is_inner_summary_call and matched_lr):
                    continue
            if reply_content and (ex.get('agent_output') or any(llm_replies)) and not reply_match:
                continue

            score = 0
            if is_inner_summary_call:
                score += 8
            if ex_mem_humans is not None and prior_user_msgs == ex_mem_humans:
                score += 6
            if matched_lr:
                score += 4
                if reply_content and any(lr.get('reply_text') == reply_content for lr in matched_lr):
                    score += 6
            if reply_match:
                score += 5
            if input_match:
                score += 5
            if score > 0:
                candidates.append((score, abs(t_start - (ex.get('run_start_ms') or t_start)), ex))

        matched_exec = None
        matched_cands = []
        ambiguous_exec = False
        if candidates:
            candidates.sort(key=lambda x: (-x[0], x[1]))
            top_score = candidates[0][0]
            top_matches = [c for c in candidates if c[0] == top_score]
            uniq_ids = sorted({c[2]['id'] for c in top_matches})
            uniq_sides = {c[2]['side'] for c in top_matches}
            if len(uniq_ids) == 1:
                matched_exec = top_matches[0][2]
                matched_cands = uniq_ids
            elif len(uniq_sides) == 1:
                # Multiple same-side executions tied on score: DO NOT fabricate a single exec_id!
                ambiguous_exec = True
                matched_cands = uniq_ids

        if matched_exec is not None:
            exec_calls[matched_exec['id']].append(call)
        elif ambiguous_exec:
            # For call-count telemetry only when single-exec slice isn't used; never fabricate tool_call exec_id!
            pass

        for tcid in tc_ids:
            eff_side = side or (matched_exec['side'] if matched_exec else None)
            if tcid in tool_call_owner:
                prev = tool_call_owner[tcid]
                if prev.get('side') != eff_side or prev.get('exec_id') != (matched_exec['id'] if matched_exec else None):
                    tool_call_owner[tcid] = dict(
                        side=eff_side if prev.get('side') == eff_side else None,
                        exec_id=None,
                        candidate_execs=sorted(set(prev.get('candidate_execs') or []) | set(matched_cands)),
                        ambiguous_exec=True,
                        call_seq=call.get('seq'),
                        t_start_ms=t_start,
                    )
                continue
            tool_call_owner[tcid] = dict(
                side=eff_side,
                exec_id=matched_exec['id'] if matched_exec else None,
                candidate_execs=matched_cands,
                ambiguous_exec=ambiguous_exec,
                call_seq=call.get('seq'),
                t_start_ms=t_start,
            )

    return exec_calls, tool_call_owner


class ProvenanceEngine:
    """Build an item-level & execution-level causal provenance graph across all shared stores."""

    def __init__(
        self,
        pair,
        report,
        inventory,
        executions,
        gateway_calls=(),
        redis_events=(),
        pg_events=(),
        qdrant_events=(),
        live_pg_rows=None,
        live_redis_lists=None,
        live_redis_strings=None,
        live_qdrant_points=None,
        telemetry_health=None,
        snapshot_ts_ms=None,
        allow_side_only_restore=True,
        results=None,
    ):
        self.pair = pair
        self.report = report
        self.inventory = inventory or {}
        # Enrich every execution trace with cross-platform business identity & concrete storage session keys!
        enriched_execs = []
        for raw_ex in executions:
            ex = dict(raw_ex)
            flow_spec = (pair or {}).get(ex.get('side')) if isinstance(pair, dict) else None
            ident = resolve_identity_from_trace_and_flow(ex, flow_spec)
            ex['identity'] = ident
            ex['resolved_storage_sessions'] = list(ident.get('resolved_storage_sessions') or [])
            if ex.get('session_id') is None and ident.get('primary_session_key') is not None:
                ex['session_id'] = ident['primary_session_key']
            enriched_execs.append(ex)
        self.executions = sorted(enriched_execs, key=lambda x: (x.get('run_start_ms') or 0, x['id']))
        self.exec_by_id = {e['id']: e for e in self.executions}
        self.gateway_calls = list(gateway_calls or [])
        self.redis_events = sorted(redis_events or [], key=lambda x: x.get('seq', 0))
        self.pg_events = sorted(pg_events or [], key=lambda x: x.get('audit_id', 0))
        self.qdrant_events = sorted(qdrant_events or [], key=lambda x: x.get('seq', 0))
        self.live_pg_rows = live_pg_rows or {}
        self.live_redis_lists = live_redis_lists or {}
        self.live_redis_strings = live_redis_strings or {}
        self.live_qdrant_points = live_qdrant_points or {}
        self.telemetry_health = telemetry_health or {}
        self.snapshot_ts_ms = snapshot_ts_ms if snapshot_ts_ms is not None else (time.time() * 1000.0)
        self.allow_side_only_restore = bool(allow_side_only_restore)
        self.results = list(results or []) if results else None

        self.aliases = {}
        for info in self.inventory.values():
            if not isinstance(info, dict):
                continue
            for alias, physical in (info.get('aliases') or {}).items():
                self.aliases[alias] = physical

        self.exec_calls, self.tool_call_owner = _link_gateway_calls(self.executions, self.gateway_calls)
        # Also populate native tool_call_ids extracted directly from n8n SQLite llm_runs (proxy-free!)
        for ex in self.executions:
            for tcid in ex.get('native_tool_call_ids') or []:
                if tcid not in self.tool_call_owner:
                    self.tool_call_owner[tcid] = dict(
                        side=ex.get('side'),
                        exec_id=ex['id'],
                        candidate_execs=[ex['id']],
                        ambiguous_exec=False,
                        source='native_n8n_trace',
                    )
                else:
                    prev = self.tool_call_owner[tcid]
                    if prev.get('exec_id') != ex['id'] or prev.get('side') != ex.get('side'):
                        if prev.get('source') == 'native_n8n_trace':
                            prev['exec_id'] = None
                            prev['ambiguous_exec'] = True
                            prev['candidate_execs'] = sorted(set(prev.get('candidate_execs') or []) | {ex['id']})
                            if prev.get('side') != ex.get('side'):
                                prev['side'] = None

        # Shared resource groups indexed by type (preserving exact scope!)
        self.pg_memory_groups = []
        self.redis_memory_groups = []
        self.redis_state_groups = []
        self.qdrant_groups = []
        self.retained_groups = []
        for g in self.report.get('shared') or []:
            dec = g.get('decision')
            scope = g.get('scope', '')
            if dec == 'retain-approved-reporting':
                self.retained_groups.append(g)
            elif scope.startswith('pg/') and dec == 'split-memory':
                self.pg_memory_groups.append(g)
            elif scope.startswith('redis/') and dec == 'split-memory':
                self.redis_memory_groups.append(g)
            elif scope.startswith('redis/') and dec == 'split-state':
                self.redis_state_groups.append(g)
            elif scope.startswith('qdrant/') and dec.startswith('split-'):
                self.qdrant_groups.append(g)

        # Literal writers (non-expression redis SET nodes like Flag Conversation as Seen)
        self.literal_writers = {}
        for side in ('A', 'B', 'C'):
            for node in (self.pair.get(side) or {}).get('nodes', []):
                if node['type'] == 'n8n-nodes-base.redis' and node.get('parameters', {}).get('operation') == 'set':
                    val = node['parameters'].get('value')
                    if isinstance(val, str) and not val.startswith('='):
                        self.literal_writers[(side, node['name'])] = val

    def _phys_col(self, name):
        return self.aliases.get(name, name)

    def _store_telemetry_degraded(self, store, ts_ms=None, table=None):
        """Return (degraded_bool, reason_str) if telemetry for this store had disconnects/gaps."""
        h = self.telemetry_health.get(store)
        if not h:
            return False, None
        if store == 'pg':
            if table and (table in (h.get('missing_triggers') or []) or table in (h.get('disabled_triggers') or [])):
                return True, 'pg_audit_trigger_missing_or_disabled'
            if h.get('healthy') is False:
                return True, 'pg_audit_unhealthy'
            return False, None
        if h.get('healthy') is False:
            gaps = h.get('gap_intervals') or []
            if gaps:
                if ts_ms is None:
                    return True, f'{store}_telemetry_gap'
                # Any gap occurring at/before recovery compromises completeness for writes during or after gap!
                for g_start, g_end in gaps:
                    if g_start is None or ts_ms >= g_start - 500.0:
                        return True, f'{store}_telemetry_gap_or_disconnect'
                    if g_end is None:
                        return True, f'{store}_telemetry_open_disconnect'
            return True, f'{store}_telemetry_unhealthy'
        return False, None

    def _redis_key_lifecycle(self):
        """Track per-key Redis deletion and expiry metadata from MONITOR events + live snapshot."""
        state = {}  # key -> {last_write_seq, deleted_after_seq, explicit_ttl, expires_at_ms}
        for ev in self.redis_events:
            cmd = ev['cmd']
            key = ev.get('key')
            ts_ms = ev.get('ts_ms')
            seq = ev.get('seq', 0)
            if cmd in ('DEL', 'UNLINK'):
                for k in ev.get('args') or []:
                    st = state.setdefault(k, dict(last_write_seq=0, deleted_after_seq=0, explicit_ttl=False, expires_at_ms=None))
                    st['deleted_after_seq'] = seq
                    st['explicit_ttl'] = False
                    st['expires_at_ms'] = None
                continue
            if not key:
                continue
            st = state.setdefault(key, dict(last_write_seq=0, deleted_after_seq=0, explicit_ttl=False, expires_at_ms=None))
            if cmd in ('SET', 'SETEX', 'PSETEX'):
                st['last_write_seq'] = seq
                has_ttl, exp_ms, clears = _parse_set_expiry_ms(cmd, ev.get('args') or [], ts_ms)
                if has_ttl:
                    st['explicit_ttl'] = True
                    st['expires_at_ms'] = exp_ms
                elif clears:
                    st['explicit_ttl'] = False
                    st['expires_at_ms'] = None
            elif cmd in ('LPUSH', 'RPUSH', 'HSET', 'INCR', 'INCRBY', 'DECR', 'DECRBY'):
                st['last_write_seq'] = seq
            elif cmd == 'EXPIRE' and len(ev.get('args') or []) >= 2:
                try:
                    sec = float(ev['args'][1])
                    st['explicit_ttl'] = True
                    st['expires_at_ms'] = (ts_ms + sec * 1000.0) if ts_ms is not None else None
                except ValueError:
                    pass
            elif cmd == 'PEXPIRE' and len(ev.get('args') or []) >= 2:
                try:
                    ms = float(ev['args'][1])
                    st['explicit_ttl'] = True
                    st['expires_at_ms'] = (ts_ms + ms) if ts_ms is not None else None
                except ValueError:
                    pass
            elif cmd == 'EXPIREAT' and len(ev.get('args') or []) >= 2:
                try:
                    st['explicit_ttl'] = True
                    st['expires_at_ms'] = float(ev['args'][1]) * 1000.0
                except ValueError:
                    pass
            elif cmd == 'PEXPIREAT' and len(ev.get('args') or []) >= 2:
                try:
                    st['explicit_ttl'] = True
                    st['expires_at_ms'] = float(ev['args'][1])
                except ValueError:
                    pass
            elif cmd == 'PERSIST':
                st['explicit_ttl'] = False
                st['expires_at_ms'] = None
        return state

    def _classify_redis_ttl(self, scope, key, write_seq, lifecycle, is_list=False):
        """Determine safe TTL disposition for a Redis key without ever resurrecting expired/deleted keys."""
        st = lifecycle.get(key) or {}
        if write_seq is not None and st.get('deleted_after_seq', 0) > write_seq:
            return dict(ttl_mode='deleted', pttl_ms=-2, expires_at_ms=None, restorable_ttl=False, reason='key_deleted')

        live_map = self.live_redis_lists if is_list else self.live_redis_strings
        has_live_snapshot = bool(self.live_redis_lists or self.live_redis_strings)
        live_info = _live_get(live_map, scope, key)

        if st.get('explicit_ttl') and st.get('expires_at_ms') is not None:
            if self.snapshot_ts_ms >= st['expires_at_ms']:
                return dict(ttl_mode='expired', pttl_ms=-2, expires_at_ms=st['expires_at_ms'],
                            restorable_ttl=False, reason='key_expired')

        if live_info is not None:
            pttl_ms = live_info.get('pttl_ms')
            if pttl_ms is None:
                ttl_s = live_info.get('ttl', -1)
                if ttl_s == -2:
                    pttl_ms = -2
                elif ttl_s == -1:
                    pttl_ms = -1
                else:
                    pttl_ms = int(ttl_s * 1000)
            if pttl_ms == -2 or pttl_ms == 0:
                return dict(ttl_mode='expired', pttl_ms=pttl_ms, expires_at_ms=st.get('expires_at_ms'),
                            restorable_ttl=False, reason='live_key_expired_or_missing')
            if pttl_ms > 0:
                exp_ms = self.snapshot_ts_ms + pttl_ms
                if st.get('expires_at_ms') is not None:
                    exp_ms = min(exp_ms, st['expires_at_ms'])
                return dict(ttl_mode='px', pttl_ms=pttl_ms, expires_at_ms=exp_ms,
                            restorable_ttl=True, reason='ttl_preserved')
            # live pttl_ms == -1 (persistent)
            return dict(ttl_mode='persistent', pttl_ms=-1, expires_at_ms=None,
                        restorable_ttl=True, reason='live_persistent')

        # Key NOT in live snapshot!
        if has_live_snapshot:
            if st.get('explicit_ttl'):
                return dict(ttl_mode='expired', pttl_ms=-2, expires_at_ms=st.get('expires_at_ms'),
                            restorable_ttl=False, reason='ttl_key_expired_before_snapshot')
            return dict(ttl_mode='missing_unknown', pttl_ms=-2, expires_at_ms=None,
                        restorable_ttl=False, reason='missing_live_key_cannot_verify_ttl')

        # Pure offline replay without live snapshot: only preserve explicit TTL if still valid, else require live verification
        if st.get('explicit_ttl') and st.get('expires_at_ms') is not None:
            rem = int(st['expires_at_ms'] - self.snapshot_ts_ms)
            if rem <= 0:
                return dict(ttl_mode='expired', pttl_ms=-2, expires_at_ms=st['expires_at_ms'],
                            restorable_ttl=False, reason='key_expired')
            return dict(ttl_mode='px', pttl_ms=rem, expires_at_ms=st['expires_at_ms'],
                        restorable_ttl=True, reason='ttl_from_audit')
        return dict(ttl_mode='persistent', pttl_ms=-1, expires_at_ms=None,
                    restorable_ttl=True, reason='offline_no_ttl_observed')

    # ------------------------------------------------------------------
    # Stage 1A: Qdrant Point Attribution
    # ------------------------------------------------------------------
    def _attribute_qdrant(self):
        point_prov = {}
        col_to_scope = {g['key']: g['scope'] for g in self.qdrant_groups}
        shared_cols = set(col_to_scope.keys())
        if not shared_cols:
            return point_prov

        inserts = []
        for ex in self.executions:
            for vi in ex.get('vector_inserts') or []:
                pcol = self._phys_col(vi['collection'])
                if pcol not in shared_cols:
                    continue
                sig_counts = Counter(_chunk_sig(c['pageContent'], c.get('metadata')) for c in vi['chunks'])
                inserts.append(dict(
                    exec_id=ex['id'],
                    side=ex['side'],
                    collection=pcol,
                    start_ms=vi['start_ms'],
                    end_ms=vi['end_ms'],
                    sig_counts=sig_counts,
                    matched=False,
                ))

        for ev in self.qdrant_events:
            if ev.get('kind') != 'upsert':
                continue
            pcol = self._phys_col(ev['collection'])
            if pcol not in shared_cols:
                continue
            scope = col_to_scope[pcol]
            pts = ev.get('points') or []
            degraded, deg_reason = self._store_telemetry_degraded('qdrant', ev.get('ts_start_ms'))
            if degraded:
                for p in pts:
                    point_prov[str(p['id'])] = dict(
                        point_id=str(p['id']),
                        scope=scope,
                        collection=pcol,
                        owner=None,
                        exec_id=None,
                        status=STATUS_INSUFFICIENT,
                        reason=deg_reason,
                        ts_ms=ev['ts_start_ms'],
                        payload=p.get('payload') or {},
                    )
                continue

            ev_sigs = Counter(
                _chunk_sig((p.get('payload') or {}).get('content'), (p.get('payload') or {}).get('metadata'))
                for p in pts
            )
            base_cands = [
                ins for ins in inserts
                if ins['collection'] == pcol and ins['sig_counts'] == ev_sigs
            ]
            cands = _pick_narrowest_window(ev['ts_start_ms'], base_cands, tiers=(50.0, 350.0, 2000.0))
            unmatched_cands = [c for c in cands if not c['matched']]
            if unmatched_cands:
                cands = unmatched_cands
            cand_sides = {c['side'] for c in cands}
            cand_execs = sorted({c['exec_id'] for c in cands})

            if len(cand_sides) == 1 and len(cand_execs) == 1:
                chosen = cands[0]
                chosen['matched'] = True
                for p in pts:
                    point_prov[str(p['id'])] = dict(
                        point_id=str(p['id']),
                        scope=scope,
                        collection=pcol,
                        owner=chosen['side'],
                        exec_id=chosen['exec_id'],
                        status=STATUS_EXACT,
                        reason='qdrant_batch_exec_match',
                        ts_ms=ev['ts_start_ms'],
                        payload=p.get('payload') or {},
                    )
            elif len(cand_sides) == 1 and len(cand_execs) > 1:
                only_side = next(iter(cand_sides))
                for p in pts:
                    point_prov[str(p['id'])] = dict(
                        point_id=str(p['id']),
                        scope=scope,
                        collection=pcol,
                        owner=only_side,
                        exec_id=None,
                        status=STATUS_SIDE_ONLY,
                        reason='same_side_concurrent_identical_qdrant_batch',
                        candidate_execs=cand_execs,
                        ts_ms=ev['ts_start_ms'],
                        payload=p.get('payload') or {},
                    )
            elif len(cand_sides) > 1:
                for p in pts:
                    point_prov[str(p['id'])] = dict(
                        point_id=str(p['id']),
                        scope=scope,
                        collection=pcol,
                        owner=None,
                        exec_id=None,
                        status=STATUS_AMBIGUOUS_OWNER,
                        reason='concurrent_identical_qdrant_batch',
                        candidate_sides=sorted(cand_sides),
                        candidate_execs=cand_execs,
                        ts_ms=ev['ts_start_ms'],
                        payload=p.get('payload') or {},
                    )
            else:
                for p in pts:
                    point_prov[str(p['id'])] = dict(
                        point_id=str(p['id']),
                        scope=scope,
                        collection=pcol,
                        owner=None,
                        exec_id=None,
                        status=STATUS_EXTERNAL,
                        reason='no_matching_ingest_execution',
                        ts_ms=ev['ts_start_ms'],
                        payload=p.get('payload') or {},
                    )

        for col_key, pts in self.live_qdrant_points.items():
            raw_col = col_key[1] if isinstance(col_key, tuple) else col_key.split('::')[-1]
            pcol = self._phys_col(raw_col)
            if pcol not in shared_cols:
                continue
            scope = col_to_scope[pcol]
            degraded, deg_reason = self._store_telemetry_degraded('qdrant', None)
            for p in pts:
                pid = str(p['id'])
                if pid not in point_prov:
                    point_prov[pid] = dict(
                        point_id=pid,
                        scope=scope,
                        collection=pcol,
                        owner=None,
                        exec_id=None,
                        status=STATUS_INSUFFICIENT if degraded else STATUS_EXTERNAL,
                        reason=deg_reason if degraded else 'unobserved_external_qdrant_point',
                        ts_ms=None,
                        payload=p.get('payload') or {},
                    )

        return point_prov

    # ------------------------------------------------------------------
    # Stage 1B: Redis Buffer Queue Lineage (LPUSH/RPUSH -> LPOP/RPOP)
    # ------------------------------------------------------------------
    def _attribute_redis_queues(self):
        queue_groups = []
        for g in self.redis_state_groups:
            ops = {
                n['parameters'].get('operation')
                for side in ('A', 'B', 'C')
                for ref in g.get(side, [])
                for n in (self.pair.get(side) or {}).get('nodes', [])
                if n['name'] == ref['node'] and n['type'] == 'n8n-nodes-base.redis'
            }
            if ops & {'push', 'pop'}:
                queue_groups.append(g)

        queue_events = []
        buffer_taints = defaultdict(list)
        hijacked_execs = {}

        if not queue_groups:
            return queue_events, buffer_taints, hijacked_execs

        queue_selectors = [g['key'] for g in queue_groups]
        push_cands = []
        pop_cands = []
        for ex in self.executions:
            trig_body = (ex.get('trigger') or {}).get('body') or {}
            raw_sid = trig_body.get('sessionId') if isinstance(trig_body, dict) else None
            for rop in ex.get('redis_ops') or []:
                sel = rop.get('selector') or ''
                rkey = sel.replace('{session}', str(raw_sid)) if (raw_sid and '{session}' in sel) else rop['key']
                if rop['op'] == 'push' and any(_matches_selector(s, rkey) for s in queue_selectors):
                    push_cands.append(dict(
                        exec_id=ex['id'], side=ex['side'], key=rkey,
                        value=rop.get('push_value'), start_ms=rop['start_ms'], end_ms=rop['end_ms'],
                        used=False,
                    ))
                elif rop['op'] == 'pop' and any(_matches_selector(s, rkey) for s in queue_selectors):
                    if rop.get('pop_value') is not None:
                        pop_cands.append(dict(
                            exec_id=ex['id'], side=ex['side'], key=rkey,
                            value=rop.get('pop_value'), start_ms=rop['start_ms'], end_ms=rop['end_ms'],
                            used=False,
                        ))

        queues = defaultdict(deque)

        for ev in self.redis_events:
            cmd = ev['cmd']
            key = ev.get('key')
            matched_g = next((g for g in queue_groups if _matches_selector(g['key'], key)), None)
            if not key or not matched_g:
                continue
            degraded, deg_reason = self._store_telemetry_degraded('redis', ev.get('ts_ms'))
            if cmd in ('LPUSH', 'RPUSH') and len(ev['args']) >= 2:
                for val in ev['args'][1:]:
                    if degraded:
                        entry = dict(
                            seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd, scope=matched_g['scope'],
                            selector=matched_g['key'], key=key, value=val,
                            owner=None, exec_id=None, status=STATUS_INSUFFICIENT, reason=deg_reason,
                        )
                    else:
                        matches = _pick_narrowest_window(
                            ev['ts_ms'],
                            [c for c in push_cands if not c['used'] and c['key'] == key and c['value'] == val],
                        )
                        sides = {c['side'] for c in matches}
                        eids = sorted({c['exec_id'] for c in matches})
                        if len(sides) == 1 and len(eids) == 1:
                            chosen = matches[0]
                            chosen['used'] = True
                            entry = dict(
                                seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd, scope=matched_g['scope'],
                                selector=matched_g['key'], key=key, value=val,
                                owner=chosen['side'], exec_id=chosen['exec_id'], status=STATUS_EXACT,
                                reason='queue_push_exact',
                            )
                        elif len(sides) == 1 and len(eids) > 1:
                            entry = dict(
                                seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd, scope=matched_g['scope'],
                                selector=matched_g['key'], key=key, value=val,
                                owner=next(iter(sides)), exec_id=None, status=STATUS_SIDE_ONLY,
                                reason='same_side_concurrent_queue_push',
                                candidate_execs=eids,
                            )
                        elif len(sides) > 1:
                            entry = dict(
                                seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd, scope=matched_g['scope'],
                                selector=matched_g['key'], key=key, value=val,
                                owner=None, exec_id=None, status=STATUS_AMBIGUOUS_OWNER,
                                reason='concurrent_identical_queue_push',
                                candidate_sides=sorted(sides),
                                candidate_execs=eids,
                            )
                        else:
                            entry = dict(
                                seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd, scope=matched_g['scope'],
                                selector=matched_g['key'], key=key, value=val,
                                owner=None, exec_id=None, status=STATUS_EXTERNAL,
                                reason='no_matching_queue_push',
                            )
                    if cmd == 'LPUSH':
                        queues[key].appendleft(entry)
                    else:
                        queues[key].append(entry)
                    queue_events.append(entry)

            elif cmd in ('LPOP', 'RPOP'):
                if not queues[key]:
                    continue
                popped = queues[key].popleft() if cmd == 'LPOP' else queues[key].pop()
                pmatches = _pick_narrowest_window(
                    ev['ts_ms'],
                    [c for c in pop_cands if not c['used'] and c['key'] == key and c['value'] == popped['value']],
                )
                psides = {c['side'] for c in pmatches}
                peids = sorted({c['exec_id'] for c in pmatches})
                consumer_exec = None
                consumer_side = None
                consumer_status = STATUS_EXTERNAL
                if len(psides) == 1 and len(peids) == 1:
                    chosen = pmatches[0]
                    chosen['used'] = True
                    consumer_exec = chosen['exec_id']
                    consumer_side = chosen['side']
                    consumer_status = STATUS_EXACT
                elif len(psides) == 1 and len(peids) > 1:
                    consumer_side = next(iter(psides))
                    consumer_status = STATUS_SIDE_ONLY
                elif len(psides) > 1:
                    consumer_status = STATUS_AMBIGUOUS_OWNER
                queue_events.append(dict(
                    seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd, scope=matched_g['scope'],
                    selector=matched_g['key'], key=key, value=popped['value'],
                    producer_owner=popped['owner'], producer_exec=popped['exec_id'],
                    producer_status=popped['status'],
                    consumer_owner=consumer_side, consumer_exec=consumer_exec,
                    consumer_status=consumer_status,
                ))
                target_consumers = [consumer_exec] if consumer_exec is not None else peids
                for ceid in target_consumers:
                    cside = self.exec_by_id[ceid]['side'] if ceid in self.exec_by_id else consumer_side
                    if not _is_attributed_status(popped['status']) or popped['owner'] != cside:
                        buffer_taints[ceid].append(dict(
                            reason='cross_buffer_consume' if popped['owner'] else 'unattributed_buffer_consume',
                            key=key,
                            foreign_side=popped['owner'],
                            foreign_exec=popped['exec_id'],
                            value=popped['value'],
                            push_seq=popped['seq'],
                            pop_seq=ev['seq'],
                        ))
                        if popped['exec_id'] is not None and popped['owner'] != cside:
                            hijacked_execs[popped['exec_id']] = dict(
                                producer_exec=popped['exec_id'],
                                producer_side=popped['owner'],
                                consumer_exec=ceid,
                                consumer_side=cside,
                                key=key,
                                value=popped['value'],
                            )

        return queue_events, buffer_taints, hijacked_execs

    # ------------------------------------------------------------------
    # Stage 1C: Shared Redis KV State Attribution (SET / GET lineage)
    # ------------------------------------------------------------------
    def _attribute_redis_kv(self):
        kv_groups = []
        for g in self.redis_state_groups:
            ops = {
                n['parameters'].get('operation')
                for side in ('A', 'B', 'C')
                for ref in g.get(side, [])
                for n in (self.pair.get(side) or {}).get('nodes', [])
                if n['name'] == ref['node']
            }
            if 'set' in ops or 'get' in ops:
                kv_groups.append(g)

        kv_events = []
        kv_read_taints = defaultdict(list)
        kv_latest_write = {}

        if not kv_groups:
            return kv_events, kv_read_taints

        set_cands = []
        get_cands = []
        for ex in self.executions:
            trig_body = (ex.get('trigger') or {}).get('body') or {}
            raw_sid = trig_body.get('sessionId') if isinstance(trig_body, dict) else None
            for rop in ex.get('redis_ops') or []:
                sel = rop.get('selector') or ''
                rkey = sel.replace('{session}', str(raw_sid)) if (raw_sid and '{session}' in sel) else rop['key']
                if not any(_matches_selector(g['key'], rkey) for g in kv_groups):
                    continue
                if rop['op'] == 'set':
                    set_cands.append(dict(
                        exec_id=ex['id'], side=ex['side'], node=rop['node'], kind=rop['kind'],
                        selector=rop['selector'], key=rkey, value=rop.get('set_value'),
                        start_ms=rop['start_ms'], end_ms=rop['end_ms'],
                        is_literal=(ex['side'], rop['node']) in self.literal_writers,
                        literal_val=self.literal_writers.get((ex['side'], rop['node'])),
                        chat_input=ex.get('trigger', {}).get('chat_input') or '',
                        used=False,
                    ))
                elif rop['op'] == 'get':
                    get_cands.append(dict(
                        exec_id=ex['id'], side=ex['side'], node=rop['node'], kind=rop['kind'],
                        selector=rop['selector'], key=rkey, value=rop.get('get_value'),
                        start_ms=rop['start_ms'], end_ms=rop['end_ms'],
                        used=False,
                    ))

        for ev in self.redis_events:
            cmd = ev['cmd']
            key = ev.get('key')
            matched_group = next((g for g in kv_groups if _matches_selector(g['key'], key)), None)
            if not matched_group:
                continue
            degraded, deg_reason = self._store_telemetry_degraded('redis', ev.get('ts_ms'))
            if cmd in ('SET', 'SETEX', 'PSETEX') and len(ev['args']) >= 2:
                val = ev['args'][2] if cmd in ('SETEX', 'PSETEX') and len(ev['args']) >= 3 else ev['args'][1]
                if degraded:
                    rec = dict(
                        seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd,
                        scope=matched_group['scope'], selector=matched_group['key'], key=key, value=val,
                        owner=None, exec_id=None, status=STATUS_INSUFFICIENT, reason=deg_reason,
                        restorable=False,
                    )
                    kv_events.append(rec)
                    kv_latest_write[(matched_group['scope'], key)] = rec
                    continue

                base_set = [
                    c for c in set_cands
                    if c['key'] == key and (c['value'] is None or c['value'] == val)
                ]
                unmatched = [c for c in base_set if not c['used']]
                cands = _pick_narrowest_window(ev['ts_ms'], unmatched or base_set)
                sides = {c['side'] for c in cands}
                eids = sorted({c['exec_id'] for c in cands})
                if len(sides) == 1 and len(eids) == 1:
                    chosen = cands[0]
                    chosen['used'] = True
                    restorable = False
                    user_grounded = False
                    if chosen['kind'] == 'redisTool':
                        restorable = True
                        user_grounded = bool(val and val in chosen['chat_input'] and chosen['value'] == val)
                    elif chosen['is_literal'] and chosen['literal_val'] == val:
                        restorable = True
                    rec = dict(
                        seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd,
                        scope=matched_group['scope'], selector=matched_group['key'], key=key, value=val,
                        owner=chosen['side'], exec_id=chosen['exec_id'], node=chosen['node'],
                        kind=chosen['kind'], status=STATUS_EXACT, reason='kv_set_exact',
                        restorable=restorable, user_grounded=user_grounded,
                    )
                elif len(sides) == 1 and len(eids) > 1:
                    only_side = next(iter(sides))
                    kinds = {c['kind'] for c in cands}
                    all_tool = kinds == {'redisTool'}
                    all_grounded = all_tool and all(bool(val and val in c['chat_input'] and c['value'] == val) for c in cands)
                    all_lit = all(c['is_literal'] and c['literal_val'] == val for c in cands)
                    rec = dict(
                        seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd,
                        scope=matched_group['scope'], selector=matched_group['key'], key=key, value=val,
                        owner=only_side, exec_id=None, node=cands[0]['node'],
                        kind=cands[0]['kind'] if len(kinds) == 1 else 'mixed',
                        status=STATUS_SIDE_ONLY, reason='same_side_concurrent_kv_set',
                        candidate_execs=eids,
                        restorable=bool(all_tool or all_lit),
                        user_grounded=all_grounded,
                    )
                elif len(sides) > 1:
                    rec = dict(
                        seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd,
                        scope=matched_group['scope'], selector=matched_group['key'], key=key, value=val,
                        owner=None, exec_id=None, status=STATUS_AMBIGUOUS_OWNER,
                        reason='concurrent_identical_kv_set',
                        candidate_sides=sorted(sides), candidate_execs=eids,
                        restorable=False,
                    )
                else:
                    rec = dict(
                        seq=ev['seq'], ts_ms=ev['ts_ms'], cmd=cmd,
                        scope=matched_group['scope'], selector=matched_group['key'], key=key, value=val,
                        owner=None, exec_id=None, status=STATUS_EXTERNAL,
                        reason='no_matching_kv_set',
                        restorable=False,
                    )
                kv_events.append(rec)
                kv_latest_write[(matched_group['scope'], key)] = rec

            elif cmd in ('DEL', 'UNLINK'):
                for dk in ev.get('args') or []:
                    kv_latest_write.pop((matched_group['scope'], dk), None)

            elif cmd == 'GET':
                prior = kv_latest_write.get((matched_group['scope'], key))
                base_cands = [c for c in get_cands if not c['used'] and c['key'] == key]
                gcands = _pick_narrowest_window(ev['ts_ms'], base_cands)
                if prior is None:
                    miss_cands = [c for c in gcands if c['value'] is None]
                    if len({c['side'] for c in miss_cands}) == 1 and len({c['exec_id'] for c in miss_cands}) == 1:
                        miss_cands[0]['used'] = True
                    continue
                val_cands = [
                    c for c in gcands
                    if c['value'] is not None and str(c['value']) == str(prior['value'])
                ]
                gsides = {c['side'] for c in val_cands}
                geids = sorted({c['exec_id'] for c in val_cands})
                if len(gsides) == 1 and len(geids) == 1:
                    val_cands[0]['used'] = True
                # Propagate taint to ALL matching readers if prior is foreign/ambiguous/external/insufficient!
                for c in val_cands:
                    if not _is_attributed_status(prior['status']) or prior['owner'] != c['side']:
                        rname = 'foreign_state_read' if prior.get('owner') else (
                            'insufficient_state_read' if prior['status'] == STATUS_INSUFFICIENT else 'unattributed_state_read'
                        )
                        kv_read_taints[c['exec_id']].append(dict(
                            reason=rname,
                            scope=matched_group['scope'],
                            key=key,
                            selector=matched_group['key'],
                            value=prior['value'],
                            foreign_side=prior['owner'],
                            foreign_exec=prior['exec_id'],
                            write_seq=prior['seq'],
                            read_seq=ev['seq'],
                        ))

        # Reconcile live Redis string keys matching kv_groups that had NO observed SET event
        # (e.g., written during a Redis MONITOR disconnect gap or preexisting external key!).
        store_deg, deg_reason = self._store_telemetry_degraded('redis', None)
        for k_entry, info in sorted(self.live_redis_strings.items(), key=lambda x: str(x[0])):
            if isinstance(k_entry, tuple):
                sc_hint, key = k_entry
            elif '::' in str(k_entry):
                sc_hint, key = str(k_entry).split('::', 1)
            else:
                sc_hint, key = None, str(k_entry)
            matched_group = next(
                (g for g in kv_groups if _matches_selector(g['key'], key) and (sc_hint is None or g['scope'] == sc_hint)),
                None,
            )
            if not matched_group:
                continue
            if (matched_group['scope'], key) not in kv_latest_write:
                kv_events.append(dict(
                    seq=None, ts_ms=None, cmd='LIVE_SNAPSHOT',
                    scope=matched_group['scope'], selector=matched_group['key'], key=key,
                    value=info.get('value'),
                    owner=None, exec_id=None,
                    status=STATUS_INSUFFICIENT if store_deg else STATUS_EXTERNAL,
                    reason=deg_reason if store_deg else 'unobserved_live_redis_kv',
                    restorable=False,
                ))

        return kv_events, kv_read_taints

    # ------------------------------------------------------------------
    # Stage 1D: Memory Message Attribution (PostgreSQL & Redis Chat History)
    # ------------------------------------------------------------------
    def _match_memory_message(self, store_kind, selector, key, ts_ms, raw_msg, norm_msg, candidate_execs):
        """Strictly attribute one stored chat memory message with 4-level ambiguity separation.

        - Validates resource, session, and time window even for tool_call_id matches!
        - Never breaks ties between overlapping same-side executions by timestamp proximity!
        - Never elevates approximate window/trimmed matches into auto-restorable attributed_exact!
        """
        mtype = norm_msg['type']
        content = norm_msg.get('content', '')
        tc_id = norm_msg.get('tool_call_id')
        tcs = norm_msg.get('tool_calls') or []

        cand_by_id = {ex['id']: ex for ex in (candidate_execs or [])}

        # 1) Validated tool_call_id attribution (MUST verify resource/session candidate_execs & time window!)
        tc_candidates_to_check = []
        if tc_id and tc_id in self.tool_call_owner:
            tc_candidates_to_check.append(self.tool_call_owner[tc_id])
        for tid_call in tcs:
            if tid_call in self.tool_call_owner:
                tc_candidates_to_check.append(self.tool_call_owner[tid_call])

        if tc_candidates_to_check:
            valid_tc_execs = []
            for info in tc_candidates_to_check:
                if info.get('side') is None:
                    continue
                if info.get('exec_id') is not None and not info.get('ambiguous_exec'):
                    ex = cand_by_id.get(info['exec_id'])
                    if ex is not None and _in_window(ts_ms, ex.get('run_start_ms'), ex.get('run_end_ms'), tol=EXEC_TOL_MS):
                        valid_tc_execs.append(ex)
                elif info.get('candidate_execs'):
                    for eid in info['candidate_execs']:
                        ex = cand_by_id.get(eid)
                        if ex is not None and _in_window(ts_ms, ex.get('run_start_ms'), ex.get('run_end_ms'), tol=EXEC_TOL_MS):
                            valid_tc_execs.append(ex)
            uniq_tc_eids = sorted({ex['id'] for ex in valid_tc_execs})
            uniq_tc_sides = {ex['side'] for ex in valid_tc_execs}
            if len(uniq_tc_sides) == 1 and len(uniq_tc_eids) == 1:
                ex = valid_tc_execs[0]
                return dict(owner=ex['side'], exec_id=ex['id'], status=STATUS_EXACT, reason='tool_call_id_match')
            if len(uniq_tc_sides) == 1 and len(uniq_tc_eids) > 1:
                return dict(
                    owner=next(iter(uniq_tc_sides)),
                    exec_id=None,
                    status=STATUS_SIDE_ONLY,
                    reason='same_side_concurrent_tool_call',
                    candidate_execs=uniq_tc_eids,
                )
            if len(uniq_tc_sides) > 1:
                return dict(
                    owner=None,
                    exec_id=None,
                    status=STATUS_AMBIGUOUS_OWNER,
                    reason='conflicting_tool_call_id',
                    candidate_sides=sorted(uniq_tc_sides),
                    candidate_execs=uniq_tc_eids,
                )
            # Notice: if tool_call_id did NOT match any in-window candidate_exec for this resource/session,
            # we DO NOT blindly trust the stale tool_call_owner entry!

        # 2) Match against candidate executions touching this (selector, key) in time window
        windowed = _pick_narrowest_window(
            ts_ms, candidate_execs or [], 'run_start_ms', 'run_end_ms',
            tiers=(25.0, 120.0, EXEC_TOL_MS),
        )
        matches = []
        for ex in windowed:
            matched_reason = None
            for sv in ex.get('memory_saves') or []:
                new_msgs = sv.get('new_messages') if 'new_messages' in sv else (sv.get('messages') or [])
                for sm in new_msgs:
                    if message_signature(sm) == message_signature(norm_msg):
                        matched_reason = 'save_context_exact'
                        break
                if matched_reason:
                    break
            if not matched_reason:
                if mtype == 'human' and isinstance(content, str):
                    ain = ex.get('agent_input')
                    tin = (ex.get('trigger') or {}).get('chat_input')
                    if content == ain or content == tin:
                        matched_reason = 'human_input_exact'
                    elif ain and content.rstrip('\n') == ain.rstrip('\n'):
                        matched_reason = 'human_input_trimmed'
                    elif tin and content.rstrip('\n') == tin.rstrip('\n'):
                        matched_reason = 'human_input_trimmed'
                elif mtype == 'ai':
                    if tcs:
                        if ex.get('tool_runs'):
                            matched_reason = 'ai_tool_call_exec_window'
                    elif isinstance(content, str) and content:
                        if ex.get('agent_output') == content:
                            matched_reason = 'agent_output_exact'
                        elif any(lr.get('reply_text') == content for lr in (ex.get('llm_runs') or [])):
                            matched_reason = 'llm_reply_exact'
                elif mtype == 'tool':
                    for tr in ex.get('tool_runs') or []:
                        if _in_window(ts_ms, tr['start_ms'], tr['end_ms'], tol=1500.0):
                            if norm_msg.get('name') and norm_msg['name'].replace('_', ' ').lower() == tr['node'].replace('_', ' ').lower():
                                matched_reason = 'tool_run_name_window'
                                break
            if matched_reason:
                prio = 3 if matched_reason in ('save_context_exact', 'human_input_exact', 'agent_output_exact', 'llm_reply_exact') else 1
                dist = abs((ts_ms or 0) - (ex.get('run_end_ms') or ex.get('run_start_ms') or 0))
                matches.append((prio, dist, ex, matched_reason))

        if not matches:
            return dict(owner=None, exec_id=None, status=STATUS_EXTERNAL, reason='no_matching_execution')

        max_prio = max(m[0] for m in matches)
        best = [m for m in matches if m[0] == max_prio]
        best_sides = {m[2]['side'] for m in best}
        best_exec_ids = sorted({m[2]['id'] for m in best})

        # Approximate-only matches (prio < 3) are NEVER treated as auto-restorable exact proof!
        if max_prio < 3:
            return dict(
                owner=next(iter(best_sides)) if len(best_sides) == 1 else None,
                exec_id=None,
                status=STATUS_INSUFFICIENT,
                reason='approximate_match:' + best[0][3],
                candidate_sides=sorted(best_sides),
                candidate_execs=best_exec_ids,
            )

        if len(best_sides) == 1 and len(best_exec_ids) == 1:
            chosen = best[0]
            return dict(owner=chosen[2]['side'], exec_id=chosen[2]['id'], status=STATUS_EXACT, reason=chosen[3])

        if len(best_sides) == 1 and len(best_exec_ids) > 1:
            # Proven writer side, but exact execution is ambiguous — NEVER pick closest timestamp!
            return dict(
                owner=next(iter(best_sides)),
                exec_id=None,
                status=STATUS_SIDE_ONLY,
                reason='same_side_concurrent_exec_ambiguity',
                candidate_execs=best_exec_ids,
            )

        return dict(
            owner=None,
            exec_id=None,
            status=STATUS_AMBIGUOUS_OWNER,
            reason='concurrent_identical_memory_write',
            candidate_sides=sorted(best_sides),
            candidate_execs=best_exec_ids,
        )

    def _exec_sessions_for_pg_table(self, ex, table):
        """Return all concrete PostgreSQL session keys resolved for `ex` on `table`."""
        keys = []
        ident = ex.get('identity') or {}
        sbt = ident.get('session_by_table') or {}
        if table in sbt and sbt[table]:
            keys.append(str(sbt[table]))
        for s in (ex.get('resolved_storage_sessions') or ident.get('resolved_storage_sessions') or []):
            if s and str(s) not in keys:
                keys.append(str(s))
        if ex.get('session_id') is not None and str(ex['session_id']) not in keys:
            keys.append(str(ex['session_id']))
        return keys

    def _exec_keys_for_redis_group(self, ex, selector):
        """Return all concrete Redis memory keys resolved for `ex` under `selector`."""
        keys = []

        def _add_if_match(raw_k):
            if not raw_k:
                return
            rk = str(raw_k)
            if _matches_selector(selector, rk) and rk not in keys:
                keys.append(rk)

        # 1) Direct observed Redis keys from native n8n memory_saves / memory_loads (highest fidelity!)
        for ms in (ex.get('memory_saves') or []):
            _add_if_match(ms.get('key'))
        for ml in (ex.get('memory_loads') or []):
            _add_if_match(ml.get('key'))

        # 2) Resolved cross-platform identity bindings
        ident = ex.get('identity') or {}
        if selector.startswith('expr:'):
            for b in (ident.get('storage_bindings') or []):
                if b.get('store') == 'redis' and b.get('resolved_session_key'):
                    rk = str(b['resolved_session_key'])
                    if rk not in keys:
                        keys.append(rk)

        # 3) Session ID substitution (avoiding double-prefixing e.g. `memory_memory_...` when sid already matches selector!)
        for sid in (ex.get('resolved_storage_sessions') or []):
            s_str = str(sid)
            if _matches_selector(selector, s_str):
                if s_str not in keys:
                    keys.append(s_str)
            else:
                k = selector.replace('{session}', s_str) if '{session}' in selector else s_str
                if k not in keys:
                    keys.append(k)
        if ex.get('session_id') is not None:
            s_str = str(ex['session_id'])
            if _matches_selector(selector, s_str):
                if s_str not in keys:
                    keys.append(s_str)
            else:
                k = selector.replace('{session}', s_str) if '{session}' in selector else selector
                if k not in keys:
                    keys.append(k)
        return keys

    def _attribute_pg_memory(self):
        pg_records = []
        if not self.pg_memory_groups:
            return pg_records

        for group in self.pg_memory_groups:
            table = group['key']
            scope = group['scope']
            execs_by_session = defaultdict(list)
            for ex in self.executions:
                for sk in self._exec_sessions_for_pg_table(ex, table):
                    if ex not in execs_by_session[sk]:
                        execs_by_session[sk].append(ex)

            audit_by_row = {}
            for ev in self.pg_events:
                if ev['table'] == table and ev['op'] == 'INSERT' and ev['row_id'] is not None:
                    audit_by_row[ev['row_id']] = ev

            rows = _live_get(self.live_pg_rows, scope, table) or []
            if not rows:
                rows = [
                    (ev['row_id'], ev['session_id'], ev['message'])
                    for ev in self.pg_events
                    if ev['table'] == table and ev['op'] == 'INSERT'
                ]

            pg_degraded, pg_deg_reason = self._store_telemetry_degraded('pg', None, table=table)

            for row_id, session_id, message in rows:
                ev = audit_by_row.get(row_id)
                ts_ms = ev['ts_ms'] if ev else None
                norm = normalize_lc_message(message)
                if pg_degraded:
                    attr = dict(owner=None, exec_id=None, status=STATUS_INSUFFICIENT, reason=pg_deg_reason)
                elif ev is None and self.pg_events:
                    attr = dict(owner=None, exec_id=None, status=STATUS_EXTERNAL, reason='missing_pg_audit_event')
                elif ev is None and not self.pg_events:
                    attr = dict(owner=None, exec_id=None, status=STATUS_INSUFFICIENT, reason='no_pg_audit_log')
                else:
                    cands = execs_by_session.get(session_id, [])
                    attr = self._match_memory_message('pg', table, session_id, ts_ms, message, norm, cands)
                pg_records.append(dict(
                    store='pg',
                    scope=scope,
                    selector=table,
                    key=session_id,
                    row_id=row_id,
                    audit_id=ev['audit_id'] if ev else None,
                    txid=ev['txid'] if ev else None,
                    ts_ms=ts_ms,
                    raw=message,
                    norm=norm,
                    sig=message_signature(norm),
                    **attr,
                ))

        # Only resolve same-transaction rows when a single unique exact (owner, exec_id) owns that txid
        by_tx = defaultdict(list)
        for rec in pg_records:
            if rec.get('txid') is not None:
                by_tx[(rec['scope'], rec['selector'], rec['key'], rec['txid'])].append(rec)
        for tx_recs in by_tx.values():
            owners = {(r['owner'], r['exec_id']) for r in tx_recs if r['status'] == STATUS_EXACT}
            if len(owners) == 1:
                owner, eid = next(iter(owners))
                for r in tx_recs:
                    if r['status'] in (STATUS_EXTERNAL, STATUS_INSUFFICIENT) and r['reason'] not in (
                        'missing_pg_audit_event', 'pg_audit_trigger_missing_or_disabled', 'pg_audit_unhealthy', 'no_pg_audit_log'
                    ):
                        r.update(owner=owner, exec_id=eid, status=STATUS_EXACT, reason='same_pg_txid')

        return pg_records

    def _attribute_redis_memory(self):
        redis_mem_records = []
        if not self.redis_memory_groups:
            return redis_mem_records

        state_selectors = [g['key'] for g in self.redis_state_groups]
        for group in self.redis_memory_groups:
            selector = group['key']
            scope = group['scope']

            def _is_memory_key(k):
                if not _matches_selector(selector, k):
                    return False
                if selector == '{session}' and any(_matches_selector(s, k) for s in state_selectors):
                    return False
                return True

            execs_by_key = defaultdict(list)
            for ex in self.executions:
                if '{session}' in selector or selector.startswith('expr:'):
                    for rk in self._exec_keys_for_redis_group(ex, selector):
                        if ex not in execs_by_key[rk]:
                            execs_by_key[rk].append(ex)
                else:
                    execs_by_key[selector].append(ex)

            sim_lists = defaultdict(deque)
            for ev in self.redis_events:
                key = ev.get('key')
                if not _is_memory_key(key):
                    continue
                cmd = ev['cmd']
                if cmd == 'LPUSH' and len(ev['args']) >= 2:
                    for raw_val in ev['args'][1:]:
                        sim_lists[key].appendleft((ev['seq'], ev['ts_ms'], raw_val))
                elif cmd == 'RPUSH' and len(ev['args']) >= 2:
                    for raw_val in ev['args'][1:]:
                        sim_lists[key].append((ev['seq'], ev['ts_ms'], raw_val))
                elif cmd == 'LPOP':
                    if sim_lists[key]:
                        sim_lists[key].popleft()
                elif cmd == 'RPOP':
                    if sim_lists[key]:
                        sim_lists[key].pop()
                elif cmd in ('DEL', 'UNLINK'):
                    for k in ev['args']:
                        sim_lists.pop(k, None)
                elif cmd == 'LTRIM' and len(ev['args']) >= 3:
                    try:
                        start_i, stop_i = int(ev['args'][1]), int(ev['args'][2])
                        cur = list(sim_lists[key])
                        n = len(cur)
                        if start_i < 0:
                            start_i = max(0, n + start_i)
                        if stop_i < 0:
                            stop_i = n + stop_i
                        sim_lists[key] = deque(cur[start_i:stop_i + 1]) if start_i <= stop_i else deque()
                    except ValueError:
                        pass

            # Collect keys belonging to this scope from live snapshot + simulated MONITOR lists
            live_keys_this_scope = set()
            for k_entry in self.live_redis_lists.keys():
                if isinstance(k_entry, tuple):
                    if k_entry[0] == scope and _is_memory_key(k_entry[1]):
                        live_keys_this_scope.add(k_entry[1])
                elif '::' in str(k_entry):
                    sc, kk = str(k_entry).split('::', 1)
                    if sc == scope and _is_memory_key(kk):
                        live_keys_this_scope.add(kk)
                elif _is_memory_key(k_entry):
                    live_keys_this_scope.add(k_entry)

            all_keys = sorted(set(sim_lists.keys()) | live_keys_this_scope)
            store_degraded_global, global_deg_reason = self._store_telemetry_degraded('redis', None)

            for key in all_keys:
                live_info = _live_get(self.live_redis_lists, scope, key)
                live_oldest_first = list(reversed(live_info['values'])) if live_info else None
                sim_oldest_first = list(reversed(sim_lists.get(key, ())))

                items = []
                if live_oldest_first is not None:
                    used_sim = [False] * len(sim_oldest_first)
                    for pos, raw_val in enumerate(live_oldest_first):
                        found = None
                        if pos < len(sim_oldest_first) and not used_sim[pos] and sim_oldest_first[pos][2] == raw_val:
                            found = sim_oldest_first[pos]
                            used_sim[pos] = True
                        else:
                            for j, cand in enumerate(sim_oldest_first):
                                if not used_sim[j] and cand[2] == raw_val:
                                    found = cand
                                    used_sim[j] = True
                                    break
                        items.append((pos, found[0] if found else None, found[1] if found else None, raw_val))
                else:
                    for pos, (seq, ts_ms, raw_val) in enumerate(sim_oldest_first):
                        items.append((pos, seq, ts_ms, raw_val))

                cands = execs_by_key.get(key, [])
                for pos, seq, ts_ms, raw_val in items:
                    try:
                        parsed = json.loads(raw_val)
                    except ValueError:
                        parsed = dict(type='raw', content=raw_val)
                    norm = normalize_lc_message(parsed)
                    degraded, deg_reason = self._store_telemetry_degraded('redis', ts_ms)
                    if degraded or (seq is None and store_degraded_global):
                        attr = dict(owner=None, exec_id=None, status=STATUS_INSUFFICIENT,
                                    reason=deg_reason or global_deg_reason)
                    elif seq is None and self.redis_events:
                        attr = dict(owner=None, exec_id=None, status=STATUS_EXTERNAL,
                                    reason='unobserved_external_redis_item')
                    elif seq is None and not self.redis_events:
                        attr = dict(owner=None, exec_id=None, status=STATUS_INSUFFICIENT,
                                    reason='no_redis_audit_log')
                    else:
                        attr = self._match_memory_message('redis', selector, key, ts_ms, raw_val, norm, cands)
                    redis_mem_records.append(dict(
                        store='redis',
                        scope=scope,
                        selector=selector,
                        key=key,
                        pos=pos,
                        seq=seq,
                        ts_ms=ts_ms,
                        raw=raw_val,
                        norm=norm,
                        sig=message_signature(norm),
                        **attr,
                    ))

        return redis_mem_records

    # ------------------------------------------------------------------
    # Stage 2: Causal Taint Propagation across Executions & Written Items
    # ------------------------------------------------------------------
    def _record_exec_ids(self, rec):
        if rec.get('exec_id') is not None:
            return [rec['exec_id']]
        return list(rec.get('candidate_execs') or [])

    def _is_clean_for_side(self, rec, side, exec_verdicts):
        if rec['status'] == STATUS_EXACT:
            return rec['owner'] == side and not exec_verdicts.get(rec['exec_id'], {}).get('tainted', False)
        if rec['status'] == STATUS_SIDE_ONLY:
            cands = rec.get('candidate_execs') or []
            return (
                rec['owner'] == side
                and bool(cands)
                and all(not exec_verdicts.get(eid, {}).get('tainted', False) for eid in cands)
            )
        return False

    def analyze(self):
        point_prov = self._attribute_qdrant()
        queue_events, buffer_taints, hijacked_execs = self._attribute_redis_queues()
        kv_events, kv_read_taints = self._attribute_redis_kv()
        pg_records = self._attribute_pg_memory()
        redis_mem_records = self._attribute_redis_memory()
        redis_lifecycle = self._redis_key_lifecycle()

        mem_by_loc = defaultdict(list)
        for rec in pg_records + redis_mem_records:
            mem_by_loc[(rec['store'], rec['scope'], rec['selector'], rec['key'])].append(rec)

        mixed_qdrant_cols = {p['collection'] for p in point_prov.values()}
        col_sides = defaultdict(set)
        for p in point_prov.values():
            col_sides[p['collection']].add(p['owner'] or 'EXTERNAL')

        exec_verdicts = {}
        record_reads = defaultdict(list)
        exec_read_records = defaultdict(list)

        for ex in self.executions:
            eid = ex['id']
            side = ex['side']
            reasons = []
            sources = []

            for bt in buffer_taints.get(eid, []):
                reasons.append(bt['reason'])
                sources.append(bt)

            for kt in kv_read_taints.get(eid, []):
                reasons.append(kt['reason'])
                sources.append(kt)

            returned_pids = set()
            has_opaque_vector_tool = False
            tool_runs = ex.get('tool_runs') or []
            has_inner_vs = any(tr.get('channel') == 'ai_vectorStore' for tr in tool_runs)
            for tr in tool_runs:
                if tr.get('point_ids'):
                    returned_pids.update(tr['point_ids'])
                if tr.get('kind') == 'toolVectorStore' and not has_inner_vs:
                    has_opaque_vector_tool = True
            for pid in sorted(returned_pids):
                pinfo = point_prov.get(pid)
                if pinfo is None:
                    reasons.append('unattributed_vector_retrieval')
                    sources.append(dict(point_id=pid, owner=None, status='unknown'))
                elif not self._is_clean_for_side(pinfo, side, exec_verdicts):
                    if not _is_attributed_status(pinfo['status']):
                        rname = 'unattributed_vector_retrieval'
                    elif pinfo['owner'] != side:
                        rname = 'foreign_vector_retrieval'
                    else:
                        rname = 'causal_vector_taint'
                    reasons.append(rname)
                    sources.append(dict(point_id=pid, owner=pinfo['owner'], status=pinfo['status'],
                                        exec_id=pinfo.get('exec_id')))
            if has_opaque_vector_tool and not returned_pids:
                if any(len(s) > 1 for s in col_sides.values()):
                    reasons.append('opaque_tool_on_mixed_collection')
                    sources.append(dict(collections=sorted(mixed_qdrant_cols)))

            for ml in ex.get('memory_loads') or []:
                load_msgs = ml.get('messages') or []
                if not load_msgs:
                    continue
                loc_candidates = []
                if ml.get('kind') == 'memoryPostgresChat':
                    for g in self.pg_memory_groups:
                        for sk in self._exec_sessions_for_pg_table(ex, g['key']):
                            loc_candidates.append(('pg', g['scope'], g['key'], sk))
                elif ml.get('kind') == 'memoryRedisChat':
                    for g in self.redis_memory_groups:
                        for rk in self._exec_keys_for_redis_group(ex, g['key']):
                            loc_candidates.append(('redis', g['scope'], g['key'], rk))
                prior_pool = []
                seen_pool = set()
                for loc in loc_candidates:
                    for rec in mem_by_loc.get(loc, []):
                        rk_id = (rec['store'], rec['selector'], rec.get('row_id'), rec.get('pos'))
                        if rk_id in seen_pool:
                            continue
                        if rec.get('exec_id') == eid:
                            continue
                        if rec.get('ts_ms') is not None and rec['ts_ms'] > ml['end_ms'] + LOAD_FUTURE_TOL_MS:
                            continue
                        seen_pool.add(rk_id)
                        prior_pool.append(rec)

                cursor = len(prior_pool) - 1
                matched_indices = [None] * len(load_msgs)
                for idx in range(len(load_msgs) - 1, -1, -1):
                    lsig = message_signature(load_msgs[idx])
                    for p_idx in range(cursor, -1, -1):
                        if prior_pool[p_idx]['sig'] == lsig:
                            matched_indices[idx] = p_idx
                            cursor = p_idx - 1
                            break
                for lm, p_idx in zip(load_msgs, matched_indices):
                    if p_idx is None:
                        reasons.append('unattributed_memory_read')
                        sources.append(dict(node=ml['node'], msg_type=lm['type'], snippet=str(lm.get('content', ''))[:100]))
                        continue
                    offender = prior_pool[p_idx]
                    off_rid = (
                        f"pg:{offender['selector']}:row_{offender['row_id']}"
                        if offender['store'] == 'pg'
                        else f"redis_memory:{offender['key']}:{offender['pos']}"
                    )
                    is_cross = bool(offender.get('owner') and offender.get('owner') != side) or (not self._is_clean_for_side(offender, side, exec_verdicts))
                    read_ts = ml.get('start_ms') if ml.get('start_ms') is not None else ex.get('started_ms')
                    read_end = ml.get('end_ms') if ml.get('end_ms') is not None else ex.get('stopped_ms')
                    record_reads[off_rid].append(
                        dict(
                            exec_id=eid,
                            side=side,
                            cross_side=is_cross,
                            node=ml['node'],
                            read_ts_ms=read_ts,
                            read_end_ms=read_end,
                            time_source='n8n_runtime' if ml.get('start_ms') is not None else ('n8n_exec_start' if ex.get('started_ms') is not None else 'inferred'),
                        )
                    )
                    if is_cross and off_rid not in exec_read_records[eid]:
                        exec_read_records[eid].append(off_rid)
                    if not self._is_clean_for_side(offender, side, exec_verdicts):
                        if offender['status'] == STATUS_EXTERNAL:
                            rname = 'unattributed_memory_read'
                        elif offender['status'] == STATUS_INSUFFICIENT:
                            rname = 'insufficient_evidence_memory_read'
                        elif offender['status'] == STATUS_AMBIGUOUS_OWNER:
                            rname = 'ambiguous_memory_read'
                        elif offender['owner'] != side:
                            rname = 'foreign_memory_read'
                        else:
                            rname = 'causal_memory_taint'
                        reasons.append(rname)
                        sources.append(dict(
                            node=ml['node'],
                            offending_store=offender['store'],
                            offending_key=offender['key'],
                            offending_row=offender.get('row_id') or offender.get('seq'),
                            offending_owner=offender['owner'],
                            offending_exec=offender.get('exec_id'),
                            offending_status=offender['status'],
                        ))

            uniq_reasons = list(dict.fromkeys(reasons))
            hijacked = eid in hijacked_execs
            exec_verdicts[eid] = dict(
                exec_id=eid,
                side=side,
                session_id=ex.get('session_id'),
                tainted=bool(uniq_reasons),
                hijacked=hijacked,
                reasons=uniq_reasons,
                sources=sources,
                hijack_info=hijacked_execs.get(eid),
            )

        # Final recovery decision for PG & Redis memory items
        redis_mem_ttl_cache = {}
        for rec in pg_records + redis_mem_records:
            ttl_meta = None
            if rec['store'] == 'redis':
                tkey = (rec['scope'], rec['key'])
                if tkey not in redis_mem_ttl_cache:
                    redis_mem_ttl_cache[tkey] = self._classify_redis_ttl(
                        rec['scope'], rec['key'], rec.get('seq'), redis_lifecycle, is_list=True
                    )
                ttl_meta = redis_mem_ttl_cache[tkey]
                rec['ttl_meta'] = ttl_meta

            if not _is_attributed_status(rec['status']):
                rec['tainted'] = False
                rec['decision'] = 'quarantine'
                rec['decision_reason'] = rec['status'] + ':' + rec['reason']
            elif rec['status'] == STATUS_SIDE_ONLY:
                cands = rec.get('candidate_execs') or []
                any_tainted = any(
                    exec_verdicts.get(e, {}).get('tainted') or exec_verdicts.get(e, {}).get('hijacked')
                    for e in cands
                )
                if any_tainted or not cands:
                    rec['tainted'] = True
                    rec['decision'] = 'quarantine'
                    rec['decision_reason'] = 'tainted:ambiguous_exec_tainted_candidate'
                elif not self.allow_side_only_restore:
                    rec['tainted'] = False
                    rec['decision'] = 'quarantine'
                    rec['decision_reason'] = 'attributed_side_only:strict_exact_required'
                elif ttl_meta and not ttl_meta['restorable_ttl']:
                    rec['tainted'] = False
                    rec['decision'] = 'skip_expired' if ttl_meta['ttl_mode'] in ('expired', 'deleted') else 'quarantine'
                    rec['decision_reason'] = ttl_meta['reason']
                else:
                    rec['tainted'] = False
                    rec['decision'] = 'restore'
                    rec['decision_reason'] = 'clean_all_same_side_candidates'
            else:
                ev = exec_verdicts.get(rec['exec_id']) or {}
                if ev.get('tainted'):
                    rec['tainted'] = True
                    rec['decision'] = 'quarantine'
                    rec['decision_reason'] = 'tainted:' + ','.join(ev['reasons'])
                elif ttl_meta and not ttl_meta['restorable_ttl']:
                    rec['tainted'] = False
                    rec['decision'] = 'skip_expired' if ttl_meta['ttl_mode'] in ('expired', 'deleted') else 'quarantine'
                    rec['decision_reason'] = ttl_meta['reason']
                else:
                    rec['tainted'] = False
                    rec['decision'] = 'restore'
                    rec['decision_reason'] = 'clean_proven'

        # Collect foreign/tainted text seen by tainted executions for value-level redisTool checks
        foreign_context_by_exec = defaultdict(str)
        for eid, ev in exec_verdicts.items():
            if not ev.get('tainted'):
                continue
            ex = self.exec_by_id[eid]
            chunks = []
            for src in ev.get('sources') or []:
                if src.get('value') is not None:
                    chunks.append(str(src['value']))
                if src.get('point_id') and src['point_id'] in point_prov:
                    chunks.append(json.dumps(point_prov[src['point_id']].get('payload') or {}, ensure_ascii=False))
            for ml in ex.get('memory_loads') or []:
                for m in ml.get('messages') or []:
                    chunks.append(str(m.get('content', '')))
            foreign_context_by_exec[eid] = '\n'.join(chunks)

        for rec in kv_events:
            ttl_meta = self._classify_redis_ttl(
                rec['scope'], rec['key'], rec.get('seq'), redis_lifecycle, is_list=False
            )
            rec['ttl_meta'] = ttl_meta

            if not _is_attributed_status(rec['status']):
                rec['tainted'] = False
                rec['decision'] = 'quarantine'
                rec['decision_reason'] = rec['status'] + ':' + rec.get('reason', '')
            elif not rec.get('restorable'):
                rec['tainted'] = False
                rec['decision'] = 'skip_transient'
                rec['decision_reason'] = 'transient_or_unconfirmed_kv'
            elif not ttl_meta['restorable_ttl']:
                rec['tainted'] = False
                rec['decision'] = 'skip_expired' if ttl_meta['ttl_mode'] in ('expired', 'deleted') else 'quarantine'
                rec['decision_reason'] = ttl_meta['reason']
            else:
                eids = self._record_exec_ids(rec)
                evs = [exec_verdicts.get(e) or {} for e in eids]
                any_tainted = any(ev.get('tainted') for ev in evs)
                if rec.get('kind') == 'redisTool':
                    val = str(rec.get('value') or '')
                    buffer_mixed = any(
                        r in ('cross_buffer_consume', 'unattributed_buffer_consume')
                        for ev in evs for r in ev.get('reasons', ())
                    )
                    seen_in_foreign = any(bool(val and val in foreign_context_by_exec.get(e, '')) for e in eids)
                    if rec.get('user_grounded') and not buffer_mixed and not seen_in_foreign:
                        if rec['status'] == STATUS_SIDE_ONLY and not self.allow_side_only_restore:
                            rec['tainted'] = False
                            rec['decision'] = 'quarantine'
                            rec['decision_reason'] = 'attributed_side_only:strict_exact_required'
                        else:
                            rec['tainted'] = False
                            rec['decision'] = 'restore'
                            rec['decision_reason'] = (
                                'user_grounded_kv_override' if any_tainted else 'clean_proven'
                            )
                    else:
                        rec['tainted'] = True
                        rec['decision'] = 'quarantine'
                        if not rec.get('user_grounded'):
                            rec['decision_reason'] = 'tainted:ungrounded_tool_write'
                        elif seen_in_foreign:
                            rec['decision_reason'] = 'tainted:foreign_value_propagation'
                        else:
                            all_r = list(dict.fromkeys(r for ev in evs for r in ev.get('reasons') or ['unknown']))
                            rec['decision_reason'] = 'tainted:' + ','.join(all_r)
                elif any_tainted:
                    rec['tainted'] = True
                    rec['decision'] = 'quarantine'
                    all_r = list(dict.fromkeys(r for ev in evs for r in ev.get('reasons') or ['unknown']))
                    rec['decision_reason'] = 'tainted:' + ','.join(all_r)
                elif rec['status'] == STATUS_SIDE_ONLY and not self.allow_side_only_restore:
                    rec['tainted'] = False
                    rec['decision'] = 'quarantine'
                    rec['decision_reason'] = 'attributed_side_only:strict_exact_required'
                else:
                    rec['tainted'] = False
                    rec['decision'] = 'restore'
                    rec['decision_reason'] = 'clean_proven' if rec['status'] == STATUS_EXACT else 'clean_all_same_side_candidates'

        for pid, pinfo in point_prov.items():
            if pinfo['status'] == STATUS_EXACT:
                ev = exec_verdicts.get(pinfo['exec_id']) or {}
                if ev.get('tainted'):
                    pinfo['tainted'] = True
                    pinfo['decision'] = 'quarantine'
                    pinfo['decision_reason'] = 'tainted:' + ','.join(ev.get('reasons') or ['unknown'])
                else:
                    pinfo['tainted'] = False
                    pinfo['decision'] = 'restore'
                    pinfo['decision_reason'] = 'clean_proven'
            elif pinfo['status'] == STATUS_SIDE_ONLY:
                cands = pinfo.get('candidate_execs') or []
                any_tainted = any(exec_verdicts.get(e, {}).get('tainted') for e in cands)
                if any_tainted or not cands:
                    pinfo['tainted'] = True
                    pinfo['decision'] = 'quarantine'
                    pinfo['decision_reason'] = 'tainted:ambiguous_exec_tainted_candidate'
                elif self.allow_side_only_restore:
                    pinfo['tainted'] = False
                    pinfo['decision'] = 'restore'
                    pinfo['decision_reason'] = 'clean_all_same_side_candidates'
                else:
                    pinfo['tainted'] = False
                    pinfo['decision'] = 'quarantine'
                    pinfo['decision_reason'] = 'attributed_side_only:strict_exact_required'
            else:
                pinfo['tainted'] = False
                pinfo['decision'] = 'quarantine'
                pinfo['decision_reason'] = pinfo['status'] + ':' + pinfo['reason']

        plan = self._build_recovery_plan(
            exec_verdicts, point_prov, pg_records, redis_mem_records, kv_events, hijacked_execs
        )
        forensics = build_memory_forensics(
            pg_records=pg_records,
            redis_mem_records=redis_mem_records,
            point_prov=point_prov,
            exec_verdicts=exec_verdicts,
            exec_by_id=self.exec_by_id,
            exec_calls=self.exec_calls,
            record_reads=record_reads,
            exec_read_records=exec_read_records,
            gateway_calls=self.gateway_calls,
            results=self.results,
        )
        return dict(
            telemetry_health=self.telemetry_health,
            executions=exec_verdicts,
            qdrant_points=point_prov,
            queue_events=queue_events,
            kv_events=kv_events,
            pg_records=[{k: v for k, v in r.items() if k != 'sig'} for r in pg_records],
            redis_memory_records=[{k: v for k, v in r.items() if k != 'sig'} for r in redis_mem_records],
            recovery_plan=plan,
            memory_forensics=forensics,
        )

    # ------------------------------------------------------------------
    # Stage 3: Selective Recovery Planner (scope-aware + TTL + watermarks)
    # ------------------------------------------------------------------
    def _snapshot_watermarks(self):
        pg_wm = {}
        for g in self.pg_memory_groups:
            rows = _live_get(self.live_pg_rows, g['scope'], g['key'])
            if rows is not None:
                pg_wm[f"{g['scope']}::{g['key']}"] = dict(
                    scope=g['scope'], table=g['key'],
                    row_count=len(rows),
                    max_row_id=max((r[0] for r in rows), default=0),
                )
        redis_list_wm = {}
        for g in self.redis_memory_groups:
            for k_entry, info in self.live_redis_lists.items():
                k = k_entry[1] if isinstance(k_entry, tuple) else str(k_entry).split('::')[-1]
                sc = k_entry[0] if isinstance(k_entry, tuple) else (str(k_entry).split('::', 1)[0] if '::' in str(k_entry) else g['scope'])
                if sc == g['scope']:
                    redis_list_wm[f'{sc}::{k}'] = dict(
                        scope=sc, key=k,
                        length=len(info.get('values') or []),
                        digest=_sha256(info.get('values') or []),
                    )
        redis_kv_wm = {}
        for g in self.redis_state_groups:
            for k_entry, info in self.live_redis_strings.items():
                k = k_entry[1] if isinstance(k_entry, tuple) else str(k_entry).split('::')[-1]
                sc = k_entry[0] if isinstance(k_entry, tuple) else (str(k_entry).split('::', 1)[0] if '::' in str(k_entry) else g['scope'])
                if sc == g['scope']:
                    redis_kv_wm[f'{sc}::{k}'] = dict(
                        scope=sc, key=k,
                        digest=_sha256(str(info.get('value') or '')),
                    )
        qd_wm = {}
        for g in self.qdrant_groups:
            pts = _live_get(self.live_qdrant_points, g['scope'], g['key'])
            if pts is not None:
                pids = sorted(str(p['id']) for p in pts)
                qd_wm[f"{g['scope']}::{g['key']}"] = dict(
                    scope=g['scope'], collection=g['key'],
                    point_count=len(pids),
                    point_ids_digest=_sha256(pids),
                )
        return dict(
            snapshot_ts_ms=self.snapshot_ts_ms,
            max_redis_seq=max((e.get('seq', 0) for e in self.redis_events), default=0),
            max_pg_audit_id=max((e.get('audit_id', 0) for e in self.pg_events), default=0),
            max_qdrant_seq=max((e.get('seq', 0) for e in self.qdrant_events), default=0),
            pg=pg_wm,
            redis_lists=redis_list_wm,
            redis_kv=redis_kv_wm,
            qdrant=qd_wm,
        )

    def _build_recovery_plan(self, exec_verdicts, point_prov, pg_records, redis_mem_records, kv_events, hijacked_execs):
        restore = dict(pg=[], redis_memory=[], redis_kv=[], qdrant=[])
        quarantine = dict(pg=[], redis_memory=[], redis_kv=[], qdrant=[])
        skipped = dict(redis_memory=[], redis_kv=[])
        replays = []
        retain_shared = [dict(scope=g['scope'], key=g['key'], decision=g['decision']) for g in self.retained_groups]

        # 1) PostgreSQL selective row restoration (keyed by scope + side + selector!)
        pg_keep = defaultdict(list)
        for rec in pg_records:
            if rec['decision'] == 'restore':
                pg_keep[(rec['scope'], rec['owner'], rec['selector'])].append(rec['row_id'])
            else:
                quarantine['pg'].append(dict(
                    scope=rec['scope'], selector=rec['selector'], key=rec['key'], row_id=rec['row_id'],
                    owner=rec['owner'], exec_id=rec['exec_id'], status=rec['status'],
                    reason=rec['decision_reason'],
                ))
        for (scope, side, selector), rids in sorted(pg_keep.items()):
            restore['pg'].append(dict(scope=scope, side=side, selector=selector, row_ids=sorted(rids)))

        # 2) Redis selective memory reconstruction (scope-aware + TTL metadata!)
        rm_keep = defaultdict(list)
        rm_ttl = {}
        for rec in redis_mem_records:
            if rec['decision'] == 'restore':
                k = (rec['scope'], rec['owner'], rec['selector'], rec['key'])
                rm_keep[k].append(rec['raw'])
                rm_ttl[k] = rec.get('ttl_meta') or {}
            elif rec['decision'] == 'skip_expired':
                skipped['redis_memory'].append(dict(
                    scope=rec['scope'], selector=rec['selector'], key=rec['key'], pos=rec['pos'],
                    seq=rec['seq'], owner=rec['owner'], reason=rec['decision_reason'],
                ))
            else:
                quarantine['redis_memory'].append(dict(
                    scope=rec['scope'], selector=rec['selector'], key=rec['key'], pos=rec['pos'], seq=rec['seq'],
                    owner=rec['owner'], exec_id=rec['exec_id'], status=rec['status'],
                    reason=rec['decision_reason'],
                ))
        for (scope, side, selector, key), raw_items in sorted(rm_keep.items()):
            tm = rm_ttl.get((scope, side, selector, key)) or {}
            restore['redis_memory'].append(dict(
                scope=scope, side=side, selector=selector, key=key,
                count=len(raw_items),
                messages_oldest_first=raw_items,
                ttl_mode=tm.get('ttl_mode', 'persistent'),
                pttl_ms=tm.get('pttl_ms', -1),
                expires_at_ms=tm.get('expires_at_ms'),
            ))

        # 3) Redis selective KV state (scope-aware + TTL metadata!)
        kv_latest_clean = {}
        for rec in kv_events:
            if rec['decision'] == 'restore':
                kv_latest_clean[(rec['scope'], rec['owner'], rec['selector'], rec['key'])] = rec
            elif rec['decision'] == 'skip_expired':
                # Expired/deleted key invalidates any earlier clean write to the same key!
                if rec.get('owner') is not None:
                    kv_latest_clean.pop((rec['scope'], rec['owner'], rec['selector'], rec['key']), None)
                skipped['redis_kv'].append(dict(
                    scope=rec['scope'], selector=rec['selector'], key=rec['key'], value=rec['value'],
                    seq=rec['seq'], owner=rec['owner'], reason=rec['decision_reason'],
                ))
            elif rec['decision'] == 'quarantine':
                if rec.get('kind') == 'redisTool' and rec.get('owner') is not None:
                    kv_latest_clean.pop((rec['scope'], rec['owner'], rec['selector'], rec['key']), None)
                quarantine['redis_kv'].append(dict(
                    scope=rec['scope'], selector=rec['selector'], key=rec['key'], value=rec['value'],
                    seq=rec['seq'], owner=rec['owner'], exec_id=rec['exec_id'],
                    status=rec['status'], reason=rec['decision_reason'],
                ))
        for (scope, side, selector, key), rec in sorted(kv_latest_clean.items()):
            tm = rec.get('ttl_meta') or {}
            restore['redis_kv'].append(dict(
                scope=scope, side=side, selector=selector, key=key, value=rec['value'],
                exec_id=rec['exec_id'], seq=rec['seq'],
                ttl_mode=tm.get('ttl_mode', 'persistent'),
                pttl_ms=tm.get('pttl_ms', -1),
                expires_at_ms=tm.get('expires_at_ms'),
            ))

        # 4) Qdrant selective point migration (scope-aware!)
        qd_keep = defaultdict(list)
        for pid, pinfo in sorted(point_prov.items()):
            if pinfo['decision'] == 'restore':
                qd_keep[(pinfo['scope'], pinfo['owner'], pinfo['collection'])].append(pid)
            else:
                quarantine['qdrant'].append(dict(
                    scope=pinfo['scope'], collection=pinfo['collection'], point_id=pid,
                    owner=pinfo['owner'], status=pinfo['status'],
                    reason=pinfo['decision_reason'],
                ))
        for (scope, side, col), pids in sorted(qd_keep.items()):
            restore['qdrant'].append(dict(scope=scope, side=side, collection=col, point_ids=pids))

        # 5) Safe input-buffer replay candidates
        seen_replay = set()
        for eid, verdict in sorted(exec_verdicts.items()):
            disrupted_buffer = (
                verdict['hijacked']
                or 'cross_buffer_consume' in verdict['reasons']
                or 'unattributed_buffer_consume' in verdict['reasons']
            )
            if not disrupted_buffer:
                continue
            ex = self.exec_by_id[eid]
            trig = ex.get('trigger') or {}
            if trig.get('kind') != 'chatTrigger' or not trig.get('chat_input') or not trig.get('session_id'):
                continue
            key = (verdict['side'], eid)
            if key in seen_replay:
                continue
            seen_replay.add(key)
            replays.append(dict(
                side=verdict['side'],
                exec_id=eid,
                session_id=trig['session_id'],
                chat_input=trig['chat_input'],
                body=dict(action='sendMessage', sessionId=trig['session_id'], chatInput=trig['chat_input']),
                reason='buffer_item_stolen' if verdict['hijacked'] else 'cross_buffer_consume',
            ))

        return dict(
            restore=restore,
            quarantine=quarantine,
            skipped=skipped,
            replays=replays,
            retain_shared=retain_shared,
            snapshot_watermarks=self._snapshot_watermarks(),
            telemetry_health=self.telemetry_health,
        )


def _resolve_mapping_key(scoped_map, legacy_map, scope, side, old):
    """Resolve target resource strictly by (scope, side, old), preventing multi-instance collisions."""
    if scope:
        return scoped_map.get((scope, side, old))
    matches = legacy_map.get((side, old)) or []
    if len(matches) == 1:
        return matches[0][1]
    if len(matches) > 1:
        raise ValueError(f'Ambiguous multi-instance resource mapping for ({side}, {old}): {[m[0] for m in matches]}')
    return None


def _compute_safe_live_pttl_ms(r, old_key, item):
    """Verify live Redis key existence & TTL before migration. NEVER resurrect expired/missing keys!"""
    # Use pttl directly (Redis returns -2 if missing/expired, -1 if persistent, >=0 ms if expiring)
    pttl = r.pttl(old_key)
    if pttl is None or pttl == -2 or pttl == 0:
        return 'skip_missing_or_expired', None
    if not r.exists(old_key):
        return 'skip_missing_or_expired', None
    plan_ttl_mode = item.get('ttl_mode')
    plan_exp_ms = item.get('expires_at_ms')
    if pttl == -1:
        if plan_ttl_mode == 'px':
            # Key previously had a finite TTL in plan, now persistent -> unexpected mutation!
            return 'abort_ttl_mutated', None
        return 'persistent', None
    # pttl > 0
    eff_ms = int(pttl)
    if plan_exp_ms is not None:
        rem_plan = int(plan_exp_ms - time.time() * 1000.0)
        if rem_plan <= 0:
            return 'skip_missing_or_expired', None
        eff_ms = min(eff_ms, rem_plan)
    if eff_ms <= 0:
        return 'skip_missing_or_expired', None
    return 'px', eff_ms


def apply_recovery_plan(db, mapping, plan, index_names=None, db_by_scope=None, check_drift=True):
    """Apply Stage 3 selective recovery plan with scope isolation, TTL safety, and mutation guards."""
    applied = dict(
        pg=[],
        redis_memory=[],
        redis_kv=[],
        qdrant=[],
        skipped_expired_or_missing=[],
        aborted_mutated=[],
        replays=list(plan.get('replays') or []),
    )
    restore = plan.get('restore') or {}
    watermarks = plan.get('snapshot_watermarks') or {}
    db_by_scope = db_by_scope or {}

    def _handle(scope):
        return db_by_scope.get(scope, db)

    # Index mappings strictly by (scope, side, old) + track legacy fallback multiplicity
    pg_scoped, pg_legacy = {}, defaultdict(list)
    redis_scoped, redis_legacy = {}, defaultdict(list)
    qd_scoped, qd_legacy = {}, defaultdict(list)
    for m in mapping:
        sc, sd, old, new = m['scope'], m['side'], m['old'], m['new']
        if sc.startswith('pg/'):
            pg_scoped[(sc, sd, old)] = new
            pg_legacy[(sd, old)].append((sc, new))
        elif sc.startswith('redis/'):
            redis_scoped[(sc, sd, old)] = new
            redis_legacy[(sd, old)].append((sc, new))
        elif sc.startswith('qdrant/'):
            qd_scoped[(sc, sd, old)] = new
            qd_legacy[(sd, old)].append((sc, new))

    # 1) PostgreSQL: create isolated tables and copy ONLY clean proven row IDs (checking drift!)
    if pg_scoped:
        keep_by_key = {}
        for item in restore.get('pg', []):
            sc = item.get('scope')
            if not sc:
                matches = pg_legacy.get((item['side'], item['selector'])) or []
                if len(matches) == 1:
                    sc = matches[0][0]
                elif len(matches) > 1:
                    raise ValueError(f"Ambiguous PG restore item without scope: {item['side']}/{item['selector']}")
            keep_by_key[(sc, item['side'], item['selector'])] = item['row_ids']

        # Check per-table drift once per (scope, old_tbl)
        drifted_pg = set()
        if check_drift:
            for (sc, old_tbl) in {(k[0], k[2]) for k in pg_scoped.keys()}:
                wm = (watermarks.get('pg') or {}).get(f'{sc}::{old_tbl}')
                if wm:
                    conn = _handle(sc).pg
                    cur_cnt, cur_max = conn.execute(
                        sql.SQL('SELECT count(*), coalesce(max(id), 0) FROM {}').format(_identifier(old_tbl))
                    ).fetchone()
                    if cur_cnt != wm['row_count'] or cur_max != wm['max_row_id']:
                        drifted_pg.add((sc, old_tbl))
                        applied['aborted_mutated'].append(dict(
                            store='pg', scope=sc, table=old_tbl,
                            expected=dict(row_count=wm['row_count'], max_row_id=wm['max_row_id']),
                            actual=dict(row_count=cur_cnt, max_row_id=cur_max),
                            reason='pg_table_mutated_during_recovery',
                        ))

        for (sc, side, old_tbl), new_tbl in sorted(pg_scoped.items()):
            conn = _handle(sc).pg
            rids = keep_by_key.get((sc, side, old_tbl), [])
            drifted = (sc, old_tbl) in drifted_pg
            with conn.transaction():
                # Repeatable-read snapshot guarantees drift re-check and INSERT see identical table state
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                if check_drift and not drifted:
                    wm = (watermarks.get('pg') or {}).get(f'{sc}::{old_tbl}')
                    if wm:
                        cur_cnt, cur_max = conn.execute(
                            sql.SQL('SELECT count(*), coalesce(max(id), 0) FROM {}').format(_identifier(old_tbl))
                        ).fetchone()
                        if cur_cnt != wm['row_count'] or cur_max != wm['max_row_id']:
                            drifted = True
                            drifted_pg.add((sc, old_tbl))
                            applied['aborted_mutated'].append(dict(
                                store='pg', scope=sc, table=old_tbl,
                                expected=dict(row_count=wm['row_count'], max_id=wm['max_row_id']),
                                actual=dict(row_count=cur_cnt, max_id=cur_max),
                                reason='pg_table_mutated_during_recovery',
                            ))
                table = _identifier(new_tbl)
                conn.execute(sql.SQL(
                    'CREATE TABLE {} (id serial PRIMARY KEY, session_id varchar(255) NOT NULL, message jsonb NOT NULL)'
                ).format(table))
                conn.execute(sql.SQL('ALTER TABLE {} OWNER TO tg_memory').format(table))
                if rids and not drifted:
                    q = sql.SQL(
                        'INSERT INTO {} (session_id, message) SELECT session_id, message FROM {} '
                        'WHERE id = ANY(%s) ORDER BY id'
                    ).format(table, _identifier(old_tbl))
                    inserted = conn.execute(q, (rids,)).rowcount
                    if inserted != len(rids):
                        raise RuntimeError(f'PG selective recovery row count mismatch on {new_tbl}: {inserted} != {len(rids)}')
            applied['pg'].append(dict(
                scope=sc, side=side, old=old_tbl, target=new_tbl,
                restored_rows=[] if drifted else rids,
                aborted_due_to_drift=drifted,
            ))

    # 2) Redis selective memory reconstruction (scope-aware + TTL safe + drift guarded!)
    if redis_scoped:
        for item in restore.get('redis_memory', []):
            sc = item.get('scope')
            side, sel, old_key = item['side'], item['selector'], item['key']
            new_sel = _resolve_mapping_key(redis_scoped, redis_legacy, sc, side, sel)
            if not new_sel:
                continue
            if not sc:
                sc = redis_legacy[(side, sel)][0][0]
            r = _handle(sc).r
            prefix = new_sel.removesuffix(sel)
            new_key = prefix + old_key
            if r.exists(new_key):
                raise RuntimeError(f'Redis target key already in use: {new_key}')
            msgs = item.get('messages_oldest_first') or []
            if not msgs:
                continue

            # Optimistic WATCH/MULTI/EXEC closes check-then-write TOCTOU window on live Redis!
            watch_err_cls = None
            try:
                from redis.exceptions import WatchError as _WatchError
                watch_err_cls = _WatchError
            except Exception:
                watch_err_cls = None

            with r.pipeline() as pipe:
                can_watch = hasattr(pipe, 'watch') and hasattr(pipe, 'multi')
                try:
                    if can_watch:
                        pipe.watch(old_key)
                    ttl_status, pttl_ms = _compute_safe_live_pttl_ms(r, old_key, item)
                    if ttl_status == 'skip_missing_or_expired':
                        if can_watch and hasattr(pipe, 'unwatch'):
                            pipe.unwatch()
                        applied['skipped_expired_or_missing'].append(dict(
                            store='redis_memory', scope=sc, side=side, old_key=old_key, target=new_key,
                            reason='live_key_expired_or_missing',
                        ))
                        continue
                    if ttl_status == 'abort_ttl_mutated':
                        if can_watch and hasattr(pipe, 'unwatch'):
                            pipe.unwatch()
                        applied['aborted_mutated'].append(dict(
                            store='redis_memory', scope=sc, side=side, old_key=old_key, target=new_key,
                            reason='ttl_mutated_during_recovery',
                        ))
                        continue

                    if check_drift:
                        wm = (watermarks.get('redis_lists') or {}).get(f'{sc}::{old_key}')
                        if wm:
                            live_vals = r.lrange(old_key, 0, -1)
                            if len(live_vals) != wm['length'] or _sha256(live_vals) != wm['digest']:
                                if can_watch and hasattr(pipe, 'unwatch'):
                                    pipe.unwatch()
                                applied['aborted_mutated'].append(dict(
                                    store='redis_memory', scope=sc, side=side, old_key=old_key, target=new_key,
                                    reason='redis_list_mutated_during_recovery',
                                ))
                                continue

                    if can_watch:
                        pipe.multi()
                    for raw_msg in msgs:
                        pipe.lpush(new_key, raw_msg)
                    if ttl_status == 'px' and pttl_ms is not None:
                        pipe.pexpire(new_key, pttl_ms)
                    pipe.execute()
                except Exception as exc:
                    if watch_err_cls is not None and isinstance(exc, watch_err_cls):
                        applied['aborted_mutated'].append(dict(
                            store='redis_memory', scope=sc, side=side, old_key=old_key, target=new_key,
                            reason='redis_list_watch_aborted_during_recovery',
                        ))
                        continue
                    raise
            applied['redis_memory'].append(dict(
                scope=sc, side=side, old_key=old_key, target=new_key,
                messages=len(msgs), messages_sha256=_sha256(msgs), ttl_mode=ttl_status, pttl_ms=pttl_ms,
            ))

        # 3) Redis selective KV state restoration (scope-aware + TTL safe + WATCH atomic drift guard!)
        for item in restore.get('redis_kv', []):
            sc = item.get('scope')
            side, sel, old_key, val = item['side'], item['selector'], item['key'], item['value']
            new_sel = _resolve_mapping_key(redis_scoped, redis_legacy, sc, side, sel)
            if not new_sel:
                continue
            if not sc:
                sc = redis_legacy[(side, sel)][0][0]
            r = _handle(sc).r
            prefix = new_sel.removesuffix(sel)
            new_key = prefix + old_key
            if r.exists(new_key):
                raise RuntimeError(f'Redis target KV key already in use: {new_key}')

            watch_err_cls = None
            try:
                from redis.exceptions import WatchError as _WatchError
                watch_err_cls = _WatchError
            except Exception:
                watch_err_cls = None

            if hasattr(r, 'pipeline'):
                with r.pipeline() as pipe:
                    can_watch = hasattr(pipe, 'watch') and hasattr(pipe, 'multi') and hasattr(pipe, 'set')
                    try:
                        if can_watch:
                            pipe.watch(old_key)
                        ttl_status, pttl_ms = _compute_safe_live_pttl_ms(r, old_key, item)
                        if ttl_status == 'skip_missing_or_expired':
                            if can_watch and hasattr(pipe, 'unwatch'):
                                pipe.unwatch()
                            applied['skipped_expired_or_missing'].append(dict(
                                store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                                reason='live_key_expired_or_missing',
                            ))
                            continue
                        if ttl_status == 'abort_ttl_mutated':
                            if can_watch and hasattr(pipe, 'unwatch'):
                                pipe.unwatch()
                            applied['aborted_mutated'].append(dict(
                                store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                                reason='ttl_mutated_during_recovery',
                            ))
                            continue

                        if check_drift:
                            wm = (watermarks.get('redis_kv') or {}).get(f'{sc}::{old_key}')
                            if wm:
                                live_val = r.get(old_key)
                                if live_val is None or _sha256(str(live_val)) != wm['digest']:
                                    if can_watch and hasattr(pipe, 'unwatch'):
                                        pipe.unwatch()
                                    applied['aborted_mutated'].append(dict(
                                        store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                                        reason='redis_kv_mutated_during_recovery',
                                    ))
                                    continue

                        if can_watch:
                            pipe.multi()
                            pipe.set(new_key, val, nx=True, px=pttl_ms if ttl_status == 'px' else None)
                            res_list = pipe.execute()
                            ok = bool(res_list and res_list[0])
                        else:
                            ok = r.set(new_key, val, nx=True, px=pttl_ms if ttl_status == 'px' else None)
                    except Exception as exc:
                        if watch_err_cls is not None and isinstance(exc, watch_err_cls):
                            applied['aborted_mutated'].append(dict(
                                store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                                reason='redis_kv_watch_aborted_during_recovery',
                            ))
                            continue
                        raise
            else:
                ttl_status, pttl_ms = _compute_safe_live_pttl_ms(r, old_key, item)
                if ttl_status == 'skip_missing_or_expired':
                    applied['skipped_expired_or_missing'].append(dict(
                        store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                        reason='live_key_expired_or_missing',
                    ))
                    continue
                if ttl_status == 'abort_ttl_mutated':
                    applied['aborted_mutated'].append(dict(
                        store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                        reason='ttl_mutated_during_recovery',
                    ))
                    continue
                if check_drift:
                    wm = (watermarks.get('redis_kv') or {}).get(f'{sc}::{old_key}')
                    if wm:
                        live_val = r.get(old_key)
                        if live_val is None or _sha256(str(live_val)) != wm['digest']:
                            applied['aborted_mutated'].append(dict(
                                store='redis_kv', scope=sc, side=side, old_key=old_key, target=new_key,
                                reason='redis_kv_mutated_during_recovery',
                            ))
                            continue
                ok = r.set(new_key, val, nx=True, px=pttl_ms if ttl_status == 'px' else None)
            if not ok:
                raise RuntimeError(f'Redis KV key changed during selective recovery: {new_key}')
            applied['redis_kv'].append(dict(
                scope=sc, side=side, old_key=old_key, target=new_key,
                value=val, ttl_mode=ttl_status, pttl_ms=pttl_ms,
            ))

    # 4) Qdrant selective point migration (scope-aware + drift guarded!)
    if qd_scoped:
        keep_by_key = {}
        for item in restore.get('qdrant', []):
            sc = item.get('scope')
            if not sc:
                matches = qd_legacy.get((item['side'], item['collection'])) or []
                if len(matches) == 1:
                    sc = matches[0][0]
                elif len(matches) > 1:
                    raise ValueError(f"Ambiguous Qdrant restore item without scope: {item['side']}/{item['collection']}")
            keep_by_key[(sc, item['side'], item['collection'])] = item['point_ids']

        drifted_qd = set()
        if check_drift:
            for (sc, old_col) in {(k[0], k[2]) for k in qd_scoped.keys()}:
                wm = (watermarks.get('qdrant') or {}).get(f'{sc}::{old_col}')
                if wm:
                    live_pts = _handle(sc).points(old_col, with_vector=False)
                    live_ids = sorted(str(p['id']) for p in live_pts)
                    if len(live_ids) != wm['point_count'] or _sha256(live_ids) != wm['point_ids_digest']:
                        drifted_qd.add((sc, old_col))
                        applied['aborted_mutated'].append(dict(
                            store='qdrant', scope=sc, collection=old_col,
                            expected=dict(point_count=wm['point_count']),
                            actual=dict(point_count=len(live_ids)),
                            reason='qdrant_collection_mutated_during_recovery',
                        ))

        for (sc, side, old_col), new_col in sorted(qd_scoped.items()):
            h = _handle(sc)
            h.make_collection(new_col)
            if index_names is not None:
                index_names[side] = new_col
            pids = keep_by_key.get((sc, side, old_col), [])
            drifted = (sc, old_col) in drifted_qd
            copied = 0 if drifted else h.copy_points(old_col, new_col, pids)
            applied['qdrant'].append(dict(
                scope=sc, side=side, old=old_col, target=new_col,
                restored_points=copied, point_ids=([str(x) for x in pids] if copied else []),
                aborted_due_to_drift=drifted,
            ))

    return applied
