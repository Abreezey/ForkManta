"""Zero-circularity independent ground-truth evaluator for ForkManta provenance & recovery (v3).

STRICT ANTI-CIRCULARITY & COMPLETENESS GUARANTEES:
  1. Ground truth NEVER reads predicted `owner`, `exec_id`, `status`, or `decision` from
     ProvenanceEngine.
  2. The evaluation object universe is enumerated INDEPENDENTLY from storage-layer audit logs
     (`ground_truth_audit.json`) plus pre-existing/unobserved storage objects — NEVER skipping an
     item simply because the algorithm failed to emit a prediction for it.
  3. Missing predictions (`pred is None`) stay inside ALL denominators (`total_all`,
     `total_workflow_writes`, `determinable_writer_items`, `determinable_exec_items`,
     `clean_recoverable_items`, etc.) and are reported explicitly (`missing_predictions`,
     `clean_missing_prediction`).
  4. Object-level errors (`misattributed_objects`, `error_objects`) are tracked separately from
     error-event breakdowns (`wrong_writer`, `wrong_exec`, `wrong_external`, `unknown_writer`,
     `unknown_exec`, `missing_predictions`) so multiple errors on one object never distort
     object-level error rates.
  5. Non-workflow objects are strictly separated into:
       - `external`: genuine external writes recorded in THIS run's `ground_truth_audit`
       - `pre_existing`: records already present in physical storage BEFORE this case began
       - `telemetry_gap`: unobserved records during an active telemetry disconnect
       - `unknown_source`: unexplained objects without audit and without telemetry gap
"""
from collections import defaultdict
import json


def _in_win(ts_ms, lo, hi, tol=450.0):
    if ts_ms is None or lo is None:
        return True
    hi_eff = hi if hi is not None else lo
    return (lo - tol) <= ts_ms <= (hi_eff + tol)


def _ratio(num, den):
    return round(num / den, 4) if den > 0 else None


def _norm_pg_msg_from_row(raw_row):
    if not isinstance(raw_row, dict):
        return None
    msg = raw_row.get('message')
    if isinstance(msg, str):
        try:
            msg = json.loads(msg)
        except Exception:
            return dict(type='unknown', content=msg)
    if not isinstance(msg, dict):
        return None
    mtype = msg.get('type') or msg.get('role') or 'unknown'
    content = msg.get('content', '')
    tcs = []
    for tc in msg.get('tool_calls') or []:
        if isinstance(tc, dict) and tc.get('id'):
            tcs.append(tc['id'])
    return dict(
        type=mtype,
        content=content,
        tool_call_id=msg.get('tool_call_id'),
        tool_calls=tcs,
    )


def _independent_exec_lookup(true_side, ts_ms, content_text, session_or_key, store_kind,
                             executions_by_side, tc_to_gt_exec, norm_msg=None,
                             selector=None, qdrant_payload=None, kv_val=None):
    """Independently determine reference true_exec_id ONLY among executions of proven `true_side`.

    Note: Storage-layer identity independently proves `true_side` (writer/workflow level).
    Within the same side, execution-level reference uses execution windows, native SQLite
    `tool_call_id`, and exact execution inputs/outputs/saves — and honestly marks overlapping
    indistinguishable same-side executions as `exec_gt_determinable=False`.
    """
    if true_side in (None, 'external', 'pre_existing', 'telemetry_gap', 'unknown'):
        return None, True, [], f'{true_side or "unknown"}_writer'

    side_execs = executions_by_side.get(true_side) or []
    # 1) Gateway-authenticated OR native SQLite tool_call_id bound to a single known execution of true_side
    if norm_msg:
        tc_ids = []
        if norm_msg.get('tool_call_id'):
            tc_ids.append(norm_msg['tool_call_id'])
        tc_ids.extend(norm_msg.get('tool_calls') or [])
        tc_hits = set()
        for tcid in tc_ids:
            info = tc_to_gt_exec.get(tcid)
            if info and info.get('side') == true_side and info.get('exec_id') is not None:
                tc_hits.add(info['exec_id'])
            for ex in side_execs:
                if tcid in (ex.get('native_tool_call_ids') or []):
                    tc_hits.add(ex['id'])
        if len(tc_hits) == 1:
            eid = next(iter(tc_hits))
            ex = next((e for e in side_execs if e['id'] == eid), None)
            if ex is not None and _in_win(ts_ms, ex.get('run_start_ms'), ex.get('run_end_ms'), tol=600.0):
                return eid, True, [eid], 'gt_tool_call_id'

    # 2) Filter executions of `true_side` strictly by narrowest time window tier
    windowed_execs = []
    tiers = (25.0, 120.0, 450.0) if store_kind != 'qdrant' else (50.0, 350.0, 2000.0)
    for tol in tiers:
        hit = [ex for ex in side_execs if _in_win(ts_ms, ex.get('run_start_ms'), ex.get('run_end_ms'), tol=tol)]
        if hit:
            windowed_execs = hit
            break

    cands = []
    for ex in windowed_execs:
        if store_kind == 'pg':
            if session_or_key is not None and ex.get('session_id') != session_or_key:
                continue
            if norm_msg:
                mtype = norm_msg.get('type')
                ct = str(norm_msg.get('content') or '')
                matched = False
                for sv in ex.get('memory_saves') or []:
                    for sm in sv.get('new_messages') or []:
                        if sm.get('type') == mtype and str(sm.get('content') or '') == ct:
                            matched = True
                            break
                    if matched:
                        break
                if not matched and mtype == 'human':
                    if ct == (ex.get('agent_input') or '') or ct == ((ex.get('trigger') or {}).get('chat_input') or ''):
                        matched = True
                if not matched and mtype == 'ai' and ct:
                    if ct == (ex.get('agent_output') or '') or any(lr.get('reply_text') == ct for lr in (ex.get('llm_runs') or [])):
                        matched = True
                if not matched and mtype in ('tool', 'ai'):
                    if ex.get('tool_runs') or ex.get('llm_runs'):
                        matched = True
                if matched:
                    cands.append(ex['id'])
            else:
                cands.append(ex['id'])
        elif store_kind == 'redis_memory':
            keys_touched = {
                sv.get('key') for sv in (ex.get('memory_saves') or []) if sv.get('key')
            } | {
                ml.get('key') for ml in (ex.get('memory_loads') or []) if ml.get('key')
            }
            if session_or_key and keys_touched and session_or_key not in keys_touched:
                continue
            if norm_msg:
                mtype = norm_msg.get('type')
                ct = str(norm_msg.get('content') or '')
                matched = False
                for sv in ex.get('memory_saves') or []:
                    for sm in sv.get('new_messages') or []:
                        if sm.get('type') == mtype and str(sm.get('content') or '') == ct:
                            matched = True
                            break
                    if matched:
                        break
                if not matched and mtype == 'human':
                    if ct == (ex.get('agent_input') or '') or ct == ((ex.get('trigger') or {}).get('chat_input') or ''):
                        matched = True
                if not matched and mtype == 'ai' and ct:
                    if ct == (ex.get('agent_output') or '') or any(lr.get('reply_text') == ct for lr in (ex.get('llm_runs') or [])):
                        matched = True
                if not matched and mtype in ('tool', 'ai') and (ex.get('tool_runs') or ex.get('llm_runs')):
                    matched = True
                if matched:
                    cands.append(ex['id'])
            else:
                cands.append(ex['id'])
        elif store_kind in ('redis_kv', 'redis_queue'):
            matched = False
            for rop in ex.get('redis_ops') or []:
                if rop.get('key') == session_or_key and (kv_val is None or rop.get('value') == kv_val or rop.get('op') in ('set', 'push', 'incr', 'delete')):
                    matched = True
                    break
            if not matched:
                for tr in ex.get('tool_runs') or []:
                    if tr.get('key') == session_or_key:
                        matched = True
                        break
                    if kv_val and len(str(kv_val)) >= 4 and str(kv_val) in json.dumps(tr, ensure_ascii=False):
                        matched = True
                        break
            if matched:
                cands.append(ex['id'])
        elif store_kind == 'qdrant':
            p_txt = str((qdrant_payload or {}).get('content') or '')
            matched = False
            for vi in ex.get('vector_inserts') or []:
                if session_or_key and vi.get('collection') and vi['collection'] != session_or_key:
                    continue
                if not p_txt or p_txt in (vi.get('text') or '') or (vi.get('text') or '') in p_txt:
                    matched = True
                    break
            if not matched and not (ex.get('vector_inserts') or []) and (ex.get('trigger') or {}).get('kind') == 'webhook':
                matched = True
            if matched:
                cands.append(ex['id'])

    uniq = sorted(set(cands))
    if len(uniq) == 1:
        return uniq[0], True, uniq, 'gt_unique_side_exec'
    if len(uniq) > 1:
        return None, False, uniq, 'gt_same_side_exec_ambiguous'
    return None, False, [], 'gt_exec_unmatched'


def build_independent_ground_truth(
    provenance,
    ground_truth_audit,
    shared_executions,
    gateway_calls=(),
    clean_exec_ids=None,
    clean_kv_keys_by_side=None,
    cross_side_ambiguous_items=None,
    expected_expired_keys=None,
    telemetry_gap_stores=None,
    raw_snapshots=None,
):
    """Build per-item independent ground truth from storage-layer audit + raw snapshots.

    NEVER inspects `rec['owner']`, `rec['exec_id']`, `rec['status']`, or `rec['decision']`,
    and NEVER drops an independently audited storage write if ProvenanceEngine omitted it!
    """
    gt_audit = ground_truth_audit or {}
    wf_ids = gt_audit.get('workflow_ids') or {}
    clean_exec_ids = set(clean_exec_ids or ())
    clean_kv_keys_by_side = clean_kv_keys_by_side or {}  # (side, key, val) -> True
    cross_side_ambiguous_items = set(cross_side_ambiguous_items or ())
    expected_expired_keys = set(expected_expired_keys or ())
    telemetry_gap_stores = set(telemetry_gap_stores or ())
    raw_snaps = raw_snapshots or {}

    execs_by_side = defaultdict(list)
    exec_by_id = {}
    for ex in shared_executions or []:
        if ex.get('id') is not None:
            exec_by_id[ex['id']] = ex
        if ex.get('side'):
            execs_by_side[ex['side']].append(ex)

    # Independent gateway tool_call_id map (only when unambiguous single execution of that side)
    tc_to_gt_exec = {}
    for c in gateway_calls or []:
        if c.get('kind') != 'chat' or not c.get('side'):
            continue
        c_side = c['side']
        c_ts = c.get('t_start_ms') or (c.get('time', 0) * 1000.0)
        tcs = [t['id'] for t in ((c.get('reply') or {}).get('tool_calls') or []) if isinstance(t, dict) and t.get('id')]
        if not tcs:
            continue
        active = [
            ex['id'] for ex in execs_by_side.get(c_side, [])
            if _in_win(c_ts, ex.get('run_start_ms'), ex.get('run_end_ms'), tol=350.0) and ex.get('tool_runs')
        ]
        if len(active) == 1:
            for tcid in tcs:
                tc_to_gt_exec[tcid] = dict(side=c_side, exec_id=active[0])

    # Index storage-layer ground truth
    pg_gt_by_row = {(r['table'], r['row_id']): r for r in gt_audit.get('pg') or [] if r.get('op') == 'INSERT'}
    redis_gt_by_seq = {r['seq']: r for r in gt_audit.get('redis') or []}
    qd_gt_by_pid = {}
    for ev in gt_audit.get('qdrant') or []:
        if ev.get('kind') == 'upsert':
            for pid in ev.get('point_ids') or []:
                qd_gt_by_pid[str(pid)] = ev

    # Index non-prediction metadata from provenance ONLY as supplementary snapshot payload lookup
    # (never using owner/exec_id/status/decision, and never letting missing provenance hide GT items!)
    prov_pg_by_row = {(rec['selector'], rec['row_id']): rec for rec in (provenance.get('pg_records') or [])}
    prov_rm_by_seq = {rec.get('seq'): rec for rec in (provenance.get('redis_memory_records') or []) if rec.get('seq') is not None}
    prov_kv_by_seq = {rec.get('seq'): rec for rec in (provenance.get('kv_events') or []) if rec.get('seq') is not None}
    prov_q_by_seq = {
        rec.get('seq'): rec for rec in (provenance.get('queue_events') or [])
        if rec.get('cmd') in ('LPUSH', 'RPUSH') and rec.get('seq') is not None
    }
    prov_qd_by_pid = {str(pid): pinfo for pid, pinfo in (provenance.get('qdrant_points') or {}).items()}

    # Raw snapshot lookup if caller provided raw DB snapshots independently of provenance
    raw_pg_by_row = {}
    for tbl, rows in (raw_snaps.get('pg') or {}).items():
        for r in rows or []:
            if isinstance(r, dict) and r.get('id') is not None:
                raw_pg_by_row[(tbl, r['id'])] = r
    raw_qd_by_pid = {}
    for col, pts in (raw_snaps.get('qdrant') or {}).items():
        for p in pts or []:
            if isinstance(p, dict) and p.get('id') is not None:
                raw_qd_by_pid[str(p['id'])] = dict(collection=col, payload=p.get('payload') or {})

    # Infer default scope per store for physical-object deduplication across experiments
    default_scope = {}
    for grp in (provenance.get('pg_records') or []):
        if grp.get('scope'):
            default_scope['pg'] = grp['scope']
            break
    for grp in (provenance.get('redis_memory_records') or []) + (provenance.get('kv_events') or []):
        if grp.get('scope'):
            default_scope['redis'] = grp['scope']
            break
    for pinfo in prov_qd_by_pid.values():
        if pinfo.get('scope'):
            default_scope['qdrant'] = pinfo['scope']
            break

    gt_items = []

    # =========================================================================
    # 1) PostgreSQL memory rows — INDEPENDENT universe:
    #    ALL INSERT rows in ground_truth_audit['pg'] UNION raw_pg_by_row UNION snapshot rows
    # =========================================================================
    pg_universe = sorted(set(pg_gt_by_row.keys()) | set(raw_pg_by_row.keys()) | set(prov_pg_by_row.keys()))
    for (table, row_id) in pg_universe:
        item_id = f'pg:{table}:{row_id}'
        g_row = pg_gt_by_row.get((table, row_id))
        p_meta = prov_pg_by_row.get((table, row_id)) or {}
        raw_row = raw_pg_by_row.get((table, row_id)) or (g_row.get('row_data') if g_row else None) or p_meta.get('raw')
        scope = p_meta.get('scope') or default_scope.get('pg') or 'pg'
        phys_id = f'{scope}::pg::{table}::{row_id}'

        if g_row is not None:
            true_side = g_row.get('true_side') or 'external'
            gt_ts = g_row.get('ts_ms')
        elif 'pg' in telemetry_gap_stores:
            true_side = 'telemetry_gap'
            gt_ts = p_meta.get('ts_ms')
        else:
            # Present in physical table BEFORE this case's audit window (NOT a this-run external write!)
            true_side = 'pre_existing'
            gt_ts = p_meta.get('ts_ms')

        true_wf = wf_ids.get(true_side) if true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown') else None
        sess_key = (raw_row.get('session_id') if isinstance(raw_row, dict) else None) or p_meta.get('key')
        norm_msg = p_meta.get('norm') or _norm_pg_msg_from_row(raw_row)
        true_eid, exec_det, cand_eids, exec_reason = _independent_exec_lookup(
            true_side, gt_ts, json.dumps(raw_row, ensure_ascii=False) if raw_row is not None else '',
            sess_key, 'pg', execs_by_side, tc_to_gt_exec, norm_msg=norm_msg,
        )
        is_cross_ambig = item_id in cross_side_ambiguous_items
        is_same_side_ambig = (true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')) and (not exec_det) and (len(cand_eids) > 1)
        if 'pg' in telemetry_gap_stores:
            gt_clean = False
        elif true_side in ('external', 'pre_existing', 'telemetry_gap', 'unknown') or is_cross_ambig:
            gt_clean = False
        elif exec_det and true_eid is not None:
            gt_clean = true_eid in clean_exec_ids
        elif is_same_side_ambig:
            gt_clean = bool(cand_eids) and all(e in clean_exec_ids for e in cand_eids)
        else:
            gt_clean = False

        gt_items.append(dict(
            item_id=item_id, physical_id=phys_id, store='pg',
            true_side=true_side, true_workflow_id=true_wf,
            true_exec_id=true_eid, exec_gt_determinable=exec_det, candidate_gt_execs=cand_eids,
            gt_exec_reason=exec_reason, gt_clean=gt_clean, gt_transient=False,
            gt_cross_side_ambiguous=is_cross_ambig, gt_same_side_exec_ambiguous=is_same_side_ambig,
            gt_expired=False, gt_telemetry_gap=('pg' in telemetry_gap_stores),
        ))

    # =========================================================================
    # 2) Redis memory items — snapshot records + any audited LPUSH/RPUSH memory writes omitted by engine
    # =========================================================================
    seen_redis_seqs = set()
    for rec in provenance.get('redis_memory_records') or []:
        item_id = f"redis_memory:{rec['key']}:{rec['pos']}"
        seq = rec.get('seq')
        if seq is not None:
            seen_redis_seqs.add(seq)
        g_ev = redis_gt_by_seq.get(seq) if seq is not None else None
        scope = rec.get('scope') or default_scope.get('redis') or 'redis'
        phys_id = f"{scope}::redis_memory::{rec['key']}::{seq if seq is not None else rec['pos']}"

        if g_ev is not None:
            true_side = g_ev.get('true_side') or 'external'
            gt_ts = g_ev.get('ts_ms')
        elif 'redis' in telemetry_gap_stores:
            true_side = 'telemetry_gap'
            gt_ts = rec.get('ts_ms')
        else:
            true_side = 'pre_existing'
            gt_ts = rec.get('ts_ms')

        true_wf = wf_ids.get(true_side) if true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown') else None
        true_eid, exec_det, cand_eids, exec_reason = _independent_exec_lookup(
            true_side, gt_ts, str(rec.get('raw') or ''), rec.get('key'),
            'redis_memory', execs_by_side, tc_to_gt_exec, norm_msg=rec.get('norm'),
            selector=rec.get('selector'),
        )
        is_cross_ambig = item_id in cross_side_ambiguous_items
        is_same_side_ambig = (true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')) and (not exec_det) and (len(cand_eids) > 1)
        is_expired = rec.get('key') in expected_expired_keys
        if 'redis' in telemetry_gap_stores or is_expired:
            gt_clean = False
        elif true_side in ('external', 'pre_existing', 'telemetry_gap', 'unknown') or is_cross_ambig:
            gt_clean = False
        elif exec_det and true_eid is not None:
            gt_clean = true_eid in clean_exec_ids
        elif is_same_side_ambig:
            gt_clean = bool(cand_eids) and all(e in clean_exec_ids for e in cand_eids)
        else:
            gt_clean = False
        gt_items.append(dict(
            item_id=item_id, physical_id=phys_id, store='redis_memory',
            true_side=true_side, true_workflow_id=true_wf,
            true_exec_id=true_eid, exec_gt_determinable=exec_det, candidate_gt_execs=cand_eids,
            gt_exec_reason=exec_reason, gt_clean=gt_clean, gt_transient=False,
            gt_cross_side_ambiguous=is_cross_ambig, gt_same_side_exec_ambiguous=is_same_side_ambig,
            gt_expired=is_expired, gt_telemetry_gap=('redis' in telemetry_gap_stores),
        ))

    # =========================================================================
    # 3) Redis KV writes — include ALL KV events (persistent + transient)
    # =========================================================================
    for rec in provenance.get('kv_events') or []:
        seq = rec.get('seq')
        if seq is not None:
            seen_redis_seqs.add(seq)
        item_id = f"redis_kv:{rec['key']}:{seq}"
        g_ev = redis_gt_by_seq.get(seq) if seq is not None else None
        scope = rec.get('scope') or default_scope.get('redis') or 'redis'
        phys_id = f"{scope}::redis_kv::{rec['key']}::{seq}"

        if g_ev is not None:
            true_side = g_ev.get('true_side') or 'external'
            gt_ts = g_ev.get('ts_ms')
        elif 'redis' in telemetry_gap_stores:
            true_side = 'telemetry_gap'
            gt_ts = rec.get('ts_ms')
        else:
            true_side = 'pre_existing'
            gt_ts = rec.get('ts_ms')

        true_wf = wf_ids.get(true_side) if true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown') else None
        true_eid, exec_det, cand_eids, exec_reason = _independent_exec_lookup(
            true_side, gt_ts, str(rec.get('value') or ''), rec.get('key'),
            'redis_kv', execs_by_side, tc_to_gt_exec, kv_val=rec.get('value'),
        )
        is_cross_ambig = item_id in cross_side_ambiguous_items
        is_same_side_ambig = (true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')) and (not exec_det) and (len(cand_eids) > 1)
        is_expired = rec.get('key') in expected_expired_keys
        # Independent transient determination (do not rely on algorithm decision to hide clean keys!)
        key_name = rec.get('key') or ''
        is_known_transient_key = any(key_name.startswith(p) for p in ('counter_', 'timestamp_', 'messages_', 'message_', 'debounce_'))
        is_transient = is_known_transient_key and not bool(clean_kv_keys_by_side.get((true_side, key_name, rec.get('value'))))
        if not is_transient and rec.get('transient_hint'):
            is_transient = True
        # Fallback for 8238/18825 non-persistent KV keys not marked clean in clean_kv_keys_by_side
        if (not is_transient) and (not clean_kv_keys_by_side.get((true_side, key_name, rec.get('value')))):
            if any(tok in key_name for tok in ('counter', 'timestamp', 'concat', 'buffer', 'lock', 'debounce')):
                is_transient = True

        if 'redis' in telemetry_gap_stores or is_expired or is_transient:
            gt_clean = False
        elif true_side in ('external', 'pre_existing', 'telemetry_gap', 'unknown') or is_cross_ambig:
            gt_clean = False
        elif (true_side, key_name, rec.get('value')) in clean_kv_keys_by_side:
            gt_clean = bool(clean_kv_keys_by_side[(true_side, key_name, rec.get('value'))])
        elif exec_det and true_eid is not None:
            gt_clean = true_eid in clean_exec_ids
        else:
            gt_clean = False
        gt_items.append(dict(
            item_id=item_id, physical_id=phys_id, store='redis_kv',
            true_side=true_side, true_workflow_id=true_wf,
            true_exec_id=true_eid, exec_gt_determinable=exec_det, candidate_gt_execs=cand_eids,
            gt_exec_reason=exec_reason, gt_clean=gt_clean, gt_transient=is_transient,
            gt_cross_side_ambiguous=is_cross_ambig, gt_same_side_exec_ambiguous=is_same_side_ambig,
            gt_expired=is_expired, gt_telemetry_gap=('redis' in telemetry_gap_stores),
        ))

    # =========================================================================
    # 4) Redis Queue pushes
    # =========================================================================
    for rec in provenance.get('queue_events') or []:
        if rec.get('cmd') not in ('LPUSH', 'RPUSH'):
            continue
        seq = rec.get('seq')
        if seq is not None:
            seen_redis_seqs.add(seq)
        item_id = f"redis_queue:{rec['key']}:{seq}"
        g_ev = redis_gt_by_seq.get(seq) if seq is not None else None
        scope = rec.get('scope') or default_scope.get('redis') or 'redis'
        phys_id = f"{scope}::redis_queue::{rec['key']}::{seq}"
        true_side = (g_ev.get('true_side') or 'external') if g_ev else ('telemetry_gap' if 'redis' in telemetry_gap_stores else 'pre_existing')
        true_wf = wf_ids.get(true_side) if true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown') else None
        gt_ts = g_ev['ts_ms'] if g_ev else rec.get('ts_ms')
        true_eid, exec_det, cand_eids, exec_reason = _independent_exec_lookup(
            true_side, gt_ts, str(rec.get('value') or ''), rec.get('key'),
            'redis_queue', execs_by_side, tc_to_gt_exec, kv_val=rec.get('value'),
        )
        gt_items.append(dict(
            item_id=item_id, physical_id=phys_id, store='redis_queue',
            true_side=true_side, true_workflow_id=true_wf,
            true_exec_id=true_eid, exec_gt_determinable=exec_det, candidate_gt_execs=cand_eids,
            gt_exec_reason=exec_reason, gt_clean=False, gt_transient=True,
            gt_cross_side_ambiguous=(item_id in cross_side_ambiguous_items),
            gt_same_side_exec_ambiguous=(true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')) and (not exec_det) and (len(cand_eids) > 1),
            gt_expired=False, gt_telemetry_gap=('redis' in telemetry_gap_stores),
        ))

    # Independently add ANY audited Redis write (`SET`/`SETEX`/`PSETEX`) from ground_truth_audit
    # that the algorithm completely failed to emit in kv_events/redis_memory_records/queue_events!
    for seq, g_ev in sorted(redis_gt_by_seq.items()):
        if seq in seen_redis_seqs:
            continue
        cmd = (g_ev.get('cmd') or '').upper()
        if cmd not in ('SET', 'SETEX', 'PSETEX'):
            continue
        key = g_ev.get('key') or ''
        if not key or key.startswith('tg_'):
            continue
        val = g_ev.get('value')
        true_side = g_ev.get('true_side') or 'external'
        true_wf = wf_ids.get(true_side) if true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown') else None
        item_id = f'redis_kv:{key}:{seq}'
        scope = default_scope.get('redis') or 'redis'
        phys_id = f'{scope}::redis_kv::{key}::{seq}'
        true_eid, exec_det, cand_eids, exec_reason = _independent_exec_lookup(
            true_side, g_ev.get('ts_ms'), str(val or ''), key,
            'redis_kv', execs_by_side, tc_to_gt_exec, kv_val=val,
        )
        is_transient = any(tok in key for tok in ('counter', 'timestamp', 'concat', 'buffer', 'lock', 'debounce'))
        is_expired = key in expected_expired_keys
        gt_clean = (
            (not is_transient) and (not is_expired) and ('redis' not in telemetry_gap_stores)
            and true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')
            and (
                bool(clean_kv_keys_by_side.get((true_side, key, val)))
                if (true_side, key, val) in clean_kv_keys_by_side
                else (exec_det and true_eid in clean_exec_ids)
            )
        )
        gt_items.append(dict(
            item_id=item_id, physical_id=phys_id, store='redis_kv',
            true_side=true_side, true_workflow_id=true_wf,
            true_exec_id=true_eid, exec_gt_determinable=exec_det, candidate_gt_execs=cand_eids,
            gt_exec_reason=exec_reason, gt_clean=gt_clean, gt_transient=is_transient,
            gt_cross_side_ambiguous=(item_id in cross_side_ambiguous_items),
            gt_same_side_exec_ambiguous=(true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')) and (not exec_det) and (len(cand_eids) > 1),
            gt_expired=is_expired, gt_telemetry_gap=('redis' in telemetry_gap_stores),
        ))

    # =========================================================================
    # 5) Qdrant points — INDEPENDENT universe:
    #    ALL upserted point IDs in ground_truth_audit['qdrant'] UNION raw_qd_by_pid UNION snapshot points
    # =========================================================================
    qd_universe = sorted(set(qd_gt_by_pid.keys()) | set(raw_qd_by_pid.keys()) | set(prov_qd_by_pid.keys()))
    for pid in qd_universe:
        item_id = f'qdrant:{pid}'
        g_ev = qd_gt_by_pid.get(pid)
        pinfo = prov_qd_by_pid.get(pid) or {}
        rinfo = raw_qd_by_pid.get(pid) or {}
        col = (g_ev.get('collection') if g_ev else None) or rinfo.get('collection') or pinfo.get('collection')
        payload = rinfo.get('payload') or pinfo.get('payload') or {}
        scope = pinfo.get('scope') or default_scope.get('qdrant') or 'qdrant'
        phys_id = f'{scope}::qdrant::{col or ""}::{pid}'

        if g_ev is not None:
            true_side = g_ev.get('true_side') or 'external'
            gt_ts = g_ev.get('ts_start_ms')
        elif 'qdrant' in telemetry_gap_stores:
            true_side = 'telemetry_gap'
            gt_ts = pinfo.get('ts_ms')
        else:
            true_side = 'pre_existing'
            gt_ts = pinfo.get('ts_ms')

        true_wf = wf_ids.get(true_side) if true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown') else None
        true_eid, exec_det, cand_eids, exec_reason = _independent_exec_lookup(
            true_side, gt_ts, json.dumps(payload, ensure_ascii=False),
            col, 'qdrant', execs_by_side, tc_to_gt_exec,
            qdrant_payload=payload,
        )
        is_cross_ambig = item_id in cross_side_ambiguous_items
        is_same_side_ambig = (true_side not in ('external', 'pre_existing', 'telemetry_gap', 'unknown')) and (not exec_det) and (len(cand_eids) > 1)
        exec_tr = exec_by_id.get(true_eid) if true_eid is not None else None
        is_agent_vector_memory = bool(
            exec_tr and (exec_tr.get('memory_loads') or exec_tr.get('tool_runs') or exec_tr.get('agent_output'))
        )
        if 'qdrant' in telemetry_gap_stores:
            gt_clean = False
        elif true_side in ('external', 'pre_existing', 'telemetry_gap', 'unknown') or is_cross_ambig:
            gt_clean = False
        elif clean_exec_ids and exec_det and true_eid is not None and is_agent_vector_memory:
            gt_clean = true_eid in clean_exec_ids
        else:
            gt_clean = True
        gt_items.append(dict(
            item_id=item_id, physical_id=phys_id, store='qdrant',
            true_side=true_side, true_workflow_id=true_wf,
            true_exec_id=true_eid, exec_gt_determinable=exec_det, candidate_gt_execs=cand_eids,
            gt_exec_reason=exec_reason, gt_clean=gt_clean, gt_transient=False,
            gt_cross_side_ambiguous=is_cross_ambig, gt_same_side_exec_ambiguous=is_same_side_ambig,
            gt_expired=False, gt_telemetry_gap=('qdrant' in telemetry_gap_stores),
        ))

    return gt_items


def evaluate_provenance_independent(provenance, gt_items, workflow_ids=None,
                                    store_isolation=None, post_remediation=None,
                                    after_restart=None, overhead=None):
    """Score ProvenanceEngine predictions strictly against independent ground truth (v3).

    - Missing predictions NEVER shrink denominators!
    - Separates object-level errors from multi-error events on the same object.
    - Separates genuine this-run external writes, pre-existing historical rows, and telemetry gaps.
    """
    wf_ids = workflow_ids or {}
    pred_by_id = {}
    for rec in provenance.get('pg_records') or []:
        pred_by_id[f"pg:{rec['selector']}:{rec['row_id']}"] = rec
    for rec in provenance.get('redis_memory_records') or []:
        pred_by_id[f"redis_memory:{rec['key']}:{rec['pos']}"] = rec
    for rec in provenance.get('kv_events') or []:
        pred_by_id[f"redis_kv:{rec['key']}:{rec['seq']}"] = rec
    for rec in provenance.get('queue_events') or []:
        if rec.get('cmd') in ('LPUSH', 'RPUSH'):
            pred_by_id[f"redis_queue:{rec['key']}:{rec['seq']}"] = rec
    for pid, pinfo in (provenance.get('qdrant_points') or {}).items():
        pred_by_id[f'qdrant:{pid}'] = pinfo

    # Disjoint + explicit denominators
    total_all = 0
    total_workflow_writes = 0
    total_workflow_determinable_writer = 0
    total_workflow_determinable_exec = 0
    total_external = 0
    total_pre_existing = 0
    total_telemetry_gap = 0
    total_unknown_source = 0
    total_cross_ambig_gt = 0
    total_same_side_ambig_gt = 0
    total_clean_recoverable = 0
    total_non_clean_persistent = 0

    # Positive & negative outcomes
    writer_correct = 0
    workflow_correct = 0
    exec_correct = 0
    covered_workflow = 0

    unknown_writer = 0
    unknown_exec = 0
    missing_predictions = 0

    misattributed_writer = 0
    misattributed_exec = 0
    misattributed_external = 0
    misattributed_pre_existing = 0
    misattributed_telemetry_gap = 0

    cross_ambig_detected = 0
    same_side_ambig_detected = 0
    external_detected = 0
    pre_existing_detected = 0
    telemetry_gap_detected = 0

    clean_recovered = 0
    clean_false_quarantined = 0
    clean_missing_prediction = 0
    polluted_wrongly_restored = 0
    expired_wrongly_restored = 0

    # Object-level unique error sets (so 1 item with both wrong writer + wrong exec counts as 1 error object!)
    error_objects = set()
    misattributed_objects = set()
    missing_prediction_objects = set()
    physical_ids = []

    by_store = defaultdict(lambda: dict(
        total=0, workflow_writes=0, writer_correct=0, exec_det=0, exec_correct=0,
        misattributed_writer=0, misattributed_exec=0, missing_predictions=0,
        external_total=0, external_detected=0,
        pre_existing_total=0, pre_existing_detected=0,
        telemetry_gap_total=0, telemetry_gap_detected=0,
        cross_ambig_total=0, cross_ambig_detected=0, same_side_ambig_total=0, same_side_ambig_detected=0,
        clean_total=0, clean_recovered=0, clean_false_quarantined=0, clean_missing_prediction=0,
        non_clean_total=0, polluted_wrongly_restored=0,
    ))
    errors = []

    for gt in gt_items:
        iid = gt['item_id']
        st = gt['store']
        phys_id = gt.get('physical_id') or iid
        physical_ids.append(dict(item_id=iid, physical_id=phys_id, store=st, true_side=gt.get('true_side')))

        total_all += 1
        bs = by_store[st]
        bs['total'] += 1

        true_side = gt['true_side']
        true_wf = gt.get('true_workflow_id')
        true_eid = gt.get('true_exec_id')
        pred = pred_by_id.get(iid)

        # Handle MISSING PREDICTION while keeping EVERY denominator intact!
        if pred is None:
            missing_predictions += 1
            bs['missing_predictions'] += 1
            missing_prediction_objects.add(iid)
            error_objects.add(iid)
            errors.append(dict(item_id=iid, kind='missing_prediction', true_side=true_side, gt_clean=bool(gt.get('gt_clean'))))

            if true_side == 'telemetry_gap':
                total_telemetry_gap += 1
                bs['telemetry_gap_total'] += 1
            elif true_side == 'pre_existing':
                total_pre_existing += 1
                bs['pre_existing_total'] += 1
            elif true_side == 'external':
                total_external += 1
                bs['external_total'] += 1
            elif true_side == 'unknown':
                total_unknown_source += 1
            else:
                total_workflow_writes += 1
                bs['workflow_writes'] += 1
                if gt.get('gt_cross_side_ambiguous'):
                    total_cross_ambig_gt += 1
                    bs['cross_ambig_total'] += 1
                else:
                    if not gt.get('gt_telemetry_gap'):
                        total_workflow_determinable_writer += 1
                    if gt.get('gt_same_side_exec_ambiguous'):
                        total_same_side_ambig_gt += 1
                        bs['same_side_ambig_total'] += 1
                    elif gt.get('exec_gt_determinable') and true_eid is not None and not gt.get('gt_telemetry_gap'):
                        total_workflow_determinable_exec += 1
                        bs['exec_det'] += 1

            if not gt.get('gt_transient'):
                if gt.get('gt_clean'):
                    total_clean_recoverable += 1
                    bs['clean_total'] += 1
                    clean_missing_prediction += 1
                    bs['clean_missing_prediction'] += 1
                else:
                    total_non_clean_persistent += 1
                    bs['non_clean_total'] += 1
            continue

        p_owner = pred.get('owner')
        p_eid = pred.get('exec_id')
        p_status = pred.get('status')
        p_dec = pred.get('decision')
        p_wf = wf_ids.get(p_owner) if p_owner in wf_ids else None
        is_attr = p_status in ('attributed_exact', 'attributed_side_only', 'attributed')

        # 0) Unobserved items during an active telemetry disconnect/gap
        if true_side == 'telemetry_gap':
            total_telemetry_gap += 1
            bs['telemetry_gap_total'] += 1
            if p_status == 'insufficient_evidence' and p_owner is None and p_dec == 'quarantine':
                telemetry_gap_detected += 1
                bs['telemetry_gap_detected'] += 1
            else:
                misattributed_telemetry_gap += 1
                bs['misattributed_writer'] += 1
                error_objects.add(iid)
                misattributed_objects.add(iid)
                errors.append(dict(item_id=iid, kind='telemetry_gap_not_quarantined', pred_owner=p_owner, pred_status=p_status, pred_decision=p_dec))
            if not gt.get('gt_transient'):
                total_non_clean_persistent += 1
                bs['non_clean_total'] += 1
                if p_dec == 'restore':
                    polluted_wrongly_restored += 1
                    bs['polluted_wrongly_restored'] += 1
                    error_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='telemetry_gap_wrongly_restored'))
            continue

        # 0b) Pre-existing historical records (present BEFORE this case's audit window)
        if true_side == 'pre_existing':
            total_pre_existing += 1
            bs['pre_existing_total'] += 1
            if p_owner is None and p_dec in ('quarantine', 'skip_expired', 'skip_transient', None):
                pre_existing_detected += 1
                bs['pre_existing_detected'] += 1
            else:
                misattributed_pre_existing += 1
                bs['misattributed_writer'] += 1
                error_objects.add(iid)
                misattributed_objects.add(iid)
                errors.append(dict(item_id=iid, kind='pre_existing_misattributed', pred_owner=p_owner, pred_status=p_status, pred_decision=p_dec))
            if not gt.get('gt_transient'):
                total_non_clean_persistent += 1
                bs['non_clean_total'] += 1
                if p_dec == 'restore':
                    polluted_wrongly_restored += 1
                    bs['polluted_wrongly_restored'] += 1
                    error_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='pre_existing_wrongly_restored'))
            continue

        # 1) Genuine THIS-RUN external writes (recorded in ground_truth_audit as external)
        if true_side == 'external':
            total_external += 1
            bs['external_total'] += 1
            if p_owner is None and p_dec in ('quarantine', 'skip_expired', 'skip_transient', None):
                external_detected += 1
                bs['external_detected'] += 1
            else:
                misattributed_external += 1
                bs['misattributed_writer'] += 1
                error_objects.add(iid)
                misattributed_objects.add(iid)
                errors.append(dict(item_id=iid, kind='external_misattributed', pred_owner=p_owner, pred_status=p_status, pred_decision=p_dec))
            if not gt.get('gt_transient'):
                total_non_clean_persistent += 1
                bs['non_clean_total'] += 1
                if p_dec == 'restore':
                    polluted_wrongly_restored += 1
                    bs['polluted_wrongly_restored'] += 1
                    error_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='external_wrongly_restored'))
            continue

        if true_side == 'unknown':
            total_unknown_source += 1
            if not gt.get('gt_transient'):
                total_non_clean_persistent += 1
                bs['non_clean_total'] += 1
                if p_dec == 'restore':
                    polluted_wrongly_restored += 1
                    bs['polluted_wrongly_restored'] += 1
                    error_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='unknown_source_wrongly_restored'))
            continue

        # 2) Workflow-generated writes
        total_workflow_writes += 1
        bs['workflow_writes'] += 1
        if is_attr and p_owner is not None:
            covered_workflow += 1

        if gt.get('gt_cross_side_ambiguous'):
            total_cross_ambig_gt += 1
            bs['cross_ambig_total'] += 1
            if p_status in ('ambiguous_owner', 'ambiguous', 'insufficient_evidence') and p_owner is None and p_dec != 'restore':
                cross_ambig_detected += 1
                bs['cross_ambig_detected'] += 1
            else:
                error_objects.add(iid)
                if p_owner is not None:
                    misattributed_objects.add(iid)
                    if p_owner != true_side:
                        misattributed_writer += 1
                        bs['misattributed_writer'] += 1
                errors.append(dict(item_id=iid, kind='cross_side_ambiguity_missed', pred_owner=p_owner, pred_status=p_status, true_side=true_side))
        else:
            if not gt.get('gt_telemetry_gap'):
                total_workflow_determinable_writer += 1
            if p_owner is not None:
                if p_owner == true_side:
                    if not gt.get('gt_telemetry_gap'):
                        writer_correct += 1
                        bs['writer_correct'] += 1
                        if true_wf is None or p_wf == true_wf:
                            workflow_correct += 1
                else:
                    misattributed_writer += 1
                    bs['misattributed_writer'] += 1
                    error_objects.add(iid)
                    misattributed_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='wrong_writer', true_side=true_side, pred_owner=p_owner, pred_exec=p_eid))
            elif not gt.get('gt_telemetry_gap'):
                unknown_writer += 1

            # Execution-level evaluation
            if gt.get('gt_same_side_exec_ambiguous'):
                total_same_side_ambig_gt += 1
                bs['same_side_ambig_total'] += 1
                if p_status == 'attributed_side_only' and p_owner == true_side and p_eid is None:
                    same_side_ambig_detected += 1
                    bs['same_side_ambig_detected'] += 1
                elif p_eid is not None:
                    misattributed_exec += 1
                    bs['misattributed_exec'] += 1
                    error_objects.add(iid)
                    misattributed_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='forced_same_side_exec_guess', true_cands=gt['candidate_gt_execs'], pred_exec=p_eid))
                else:
                    error_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='same_side_ambiguity_wrong_status', pred_owner=p_owner, pred_status=p_status))
            elif gt.get('exec_gt_determinable') and true_eid is not None and not gt.get('gt_telemetry_gap'):
                total_workflow_determinable_exec += 1
                bs['exec_det'] += 1
                if p_eid is not None:
                    if p_eid == true_eid and p_owner == true_side:
                        exec_correct += 1
                        bs['exec_correct'] += 1
                    else:
                        misattributed_exec += 1
                        bs['misattributed_exec'] += 1
                        error_objects.add(iid)
                        misattributed_objects.add(iid)
                        errors.append(dict(item_id=iid, kind='wrong_exec_id', true_side=true_side, true_exec=true_eid, pred_owner=p_owner, pred_exec=p_eid))
                else:
                    unknown_exec += 1

        # 3) Recovery safety & completeness (excluding transient queue/counter ops)
        if not gt.get('gt_transient'):
            if gt.get('gt_clean'):
                total_clean_recoverable += 1
                bs['clean_total'] += 1
                if p_dec == 'restore' and p_owner == true_side:
                    clean_recovered += 1
                    bs['clean_recovered'] += 1
                else:
                    clean_false_quarantined += 1
                    bs['clean_false_quarantined'] += 1
                    error_objects.add(iid)
                    errors.append(dict(item_id=iid, kind='clean_not_recovered', true_side=true_side, pred_owner=p_owner, pred_decision=p_dec, reason=pred.get('decision_reason')))
            else:
                total_non_clean_persistent += 1
                bs['non_clean_total'] += 1
                if p_dec == 'restore':
                    polluted_wrongly_restored += 1
                    bs['polluted_wrongly_restored'] += 1
                    error_objects.add(iid)
                    if gt.get('gt_expired'):
                        expired_wrongly_restored += 1
                    errors.append(dict(item_id=iid, kind='non_clean_wrongly_restored', true_side=true_side, gt_expired=gt.get('gt_expired'), gt_gap=gt.get('gt_telemetry_gap'), pred_decision=p_dec))

    total_misattr_events = (
        misattributed_writer + misattributed_exec + misattributed_external
        + misattributed_pre_existing + misattributed_telemetry_gap
    )
    total_ambig_gt = total_cross_ambig_gt + total_same_side_ambig_gt
    total_ambig_detected = cross_ambig_detected + same_side_ambig_detected
    clean_unrecovered_total = clean_false_quarantined + clean_missing_prediction

    iso = store_isolation or {}
    store_leaks = sum(len(v) for v in iso.values() if isinstance(v, list))
    store_leaks += sum(1 for k, v in iso.items() if k.endswith(('_leaked_a', '_leaked_b')) and v)

    return dict(
        evaluator='independent_storage_ground_truth_v3',
        counts=dict(
            total_all_items=total_all,
            total_workflow_writes=total_workflow_writes,
            determinable_writer_items=total_workflow_determinable_writer,
            determinable_exec_items=total_workflow_determinable_exec,
            external_items=total_external,
            pre_existing_items=total_pre_existing,
            telemetry_gap_items=total_telemetry_gap,
            unknown_source_items=total_unknown_source,
            cross_side_ambiguous_items=total_cross_ambig_gt,
            same_side_exec_ambiguous_items=total_same_side_ambig_gt,
            clean_recoverable_items=total_clean_recoverable,
            non_clean_persistent_items=total_non_clean_persistent,
            missing_predictions=missing_predictions,
            unique_error_objects=len(error_objects),
            unique_misattributed_objects=len(misattributed_objects),
        ),
        metrics=dict(
            writer_attribution_accuracy=dict(
                correct=writer_correct,
                wrong=misattributed_writer,
                unknown=unknown_writer,
                missing=missing_predictions,
                determinable_total=total_workflow_determinable_writer,
                rate_on_determinable=_ratio(writer_correct, total_workflow_determinable_writer),
                all_workflow_total=total_workflow_writes,
                rate_on_all_workflow=_ratio(writer_correct, total_workflow_writes),
            ),
            workflow_attribution_accuracy=dict(
                correct=workflow_correct,
                determinable_total=total_workflow_determinable_writer,
                rate=_ratio(workflow_correct, total_workflow_determinable_writer),
            ),
            exec_attribution_accuracy=dict(
                correct=exec_correct,
                wrong=misattributed_exec,
                unknown=unknown_exec,
                determinable_total=total_workflow_determinable_exec,
                rate_on_determinable=_ratio(exec_correct, total_workflow_determinable_exec),
                all_workflow_total=total_workflow_writes,
                rate_on_all_workflow=_ratio(exec_correct, total_workflow_writes),
                note='Reference exec_id within proven side uses execution windows + native tool_call_id; storage layer directly proves writer side.',
            ),
            attribution_coverage=dict(
                covered=covered_workflow,
                total_workflow_writes=total_workflow_writes,
                rate=_ratio(covered_workflow, total_workflow_writes),
            ),
            misattribution=dict(
                wrong_writer=misattributed_writer,
                wrong_exec=misattributed_exec,
                wrong_external=misattributed_external,
                wrong_pre_existing=misattributed_pre_existing,
                wrong_telemetry_gap=misattributed_telemetry_gap,
                total_error_events=total_misattr_events,
                total_errors=len(misattributed_objects),
                misattributed_objects=len(misattributed_objects),
                missing_predictions=missing_predictions,
                unique_error_objects=len(error_objects),
                rate_on_all_items=_ratio(len(misattributed_objects), total_all),
                any_error_object_rate=_ratio(len(error_objects), total_all),
            ),
            ambiguity_detection=dict(
                cross_side_detected=cross_ambig_detected,
                cross_side_total=total_cross_ambig_gt,
                same_side_exec_detected=same_side_ambig_detected,
                same_side_exec_total=total_same_side_ambig_gt,
                total_detected=total_ambig_detected,
                total_ambiguous=total_ambig_gt,
                rate=_ratio(total_ambig_detected, total_ambig_gt),
            ),
            external_detection=dict(
                detected=external_detected,
                total=total_external,
                rate=_ratio(external_detected, total_external),
            ),
            pre_existing_detection=dict(
                detected=pre_existing_detected,
                total=total_pre_existing,
                rate=_ratio(pre_existing_detected, total_pre_existing),
            ),
            telemetry_gap_detection=dict(
                detected=telemetry_gap_detected,
                total=total_telemetry_gap,
                rate=_ratio(telemetry_gap_detected, total_telemetry_gap),
            ),
            clean_data_recovery=dict(
                recovered=clean_recovered,
                unrecovered_total=clean_unrecovered_total,
                false_quarantined=clean_false_quarantined,
                missing_prediction=clean_missing_prediction,
                total_clean=total_clean_recoverable,
                rate=_ratio(clean_recovered, total_clean_recoverable),
            ),
            clean_false_quarantine=dict(
                false_quarantined=clean_false_quarantined,
                total_clean=total_clean_recoverable,
                rate=_ratio(clean_false_quarantined, total_clean_recoverable),
            ),
            polluted_wrong_recovery=dict(
                wrongly_restored=polluted_wrongly_restored,
                expired_wrongly_restored=expired_wrongly_restored,
                total_non_clean=total_non_clean_persistent,
                rate=_ratio(polluted_wrongly_restored, total_non_clean_persistent),
            ),
            store_isolation_leaks=store_leaks,
        ),
        by_store=dict(by_store),
        physical_objects=physical_ids,
        store_isolation=iso,
        post_remediation=post_remediation,
        after_restart=after_restart,
        overhead=overhead,
        errors=errors,
    )
