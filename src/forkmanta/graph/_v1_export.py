"""Export a standardized causal provenance graph, replay timeline, and quarantine queue.

Designed as the clean backend data contract for both CLI security inspection and
future interactive desktop visualization (MiroFish-style causal replay).
"""
import json


SCHEMA_VERSION = 'forkmanta.graph/v1'


def _preview(obj, limit=140):
    if isinstance(obj, str):
        txt = obj
    else:
        txt = json.dumps(obj, ensure_ascii=False)
    txt = ' '.join(txt.split())
    return txt if len(txt) <= limit else txt[:limit - 3] + '...'


def build_provenance_graph(before, report, provenance, mapping=None, replayed=None, eval_report=None):
    """Build a self-contained JSON graph + timeline + quarantine queue."""
    nodes = []
    edges = []
    timeline = []
    quarantine_queue = []
    seen_nodes = set()

    def add_node(nid, kind, label, side=None, status=None, **meta):
        if nid in seen_nodes:
            return
        seen_nodes.add(nid)
        nodes.append(dict(id=nid, kind=kind, label=label, side=side, status=status, metadata=meta))

    def add_edge(source, target, relation, ts_ms=None, **evidence):
        edges.append(dict(
            id=f'e{len(edges) + 1}',
            source=source,
            target=target,
            relation=relation,
            ts_ms=ts_ms,
            evidence=evidence,
        ))

    # 1) Workflow & external actor nodes
    for side in ('A', 'B'):
        wf = (before or {}).get(side) or {}
        add_node(f'wf:{side}', 'workflow', wf.get('name', f'Workflow {side}'), side=side,
                 status='active', workflow_id=wf.get('id'))
    add_node('actor:external', 'external_actor', 'External / Unattributed Writer', side=None, status='untrusted')

    # 2) Shared and isolated resource nodes
    for g in (report or {}).get('shared') or []:
        rid = f"res:shared:{g['scope']}:{g['key']}"
        add_node(rid, 'shared_resource', g['key'], status=g['decision'], scope=g['scope'])
        if g['decision'] == 'retain-approved-reporting':
            for side in ('A', 'B'):
                add_edge(f'wf:{side}', rid, 'retains_shared', decision=g['decision'])

    iso_map = {}
    for m in (mapping or []):
        iso_id = f"res:iso:{m['side']}:{m['scope']}:{m['new']}"
        iso_map[(m['scope'], m['side'], m['old'])] = iso_id
        iso_map.setdefault((None, m['side'], m['old']), iso_id)
        add_node(iso_id, 'isolated_resource', m['new'], side=m['side'], status='isolated',
                 scope=m['scope'], old_key=m['old'])

    def _iso_target(scope, side, old):
        return iso_map.get((scope, side, old)) or iso_map.get((None, side, old))

    def _writer_node(rec):
        if rec.get('exec_id') is not None:
            return f"exec:{rec['exec_id']}"
        if rec.get('owner') in ('A', 'B', 'C'):
            return f"wf:{rec['owner']}"
        return 'actor:external'

    # 3) Execution nodes & taint/hijack edges
    executions = (provenance or {}).get('executions') or {}
    for eid_key, ev in sorted(executions.items(), key=lambda kv: int(kv[0])):
        eid = int(eid_key)
        ex_nid = f'exec:{eid}'
        status = 'hijacked' if ev.get('hijacked') else ('tainted' if ev.get('tainted') else 'clean')
        add_node(ex_nid, 'execution', f"Exec #{eid} ({ev.get('side')})", side=ev.get('side'),
                 status=status, session_id=ev.get('session_id'), reasons=ev.get('reasons', []))
        if ev.get('side'):
            add_edge(f"wf:{ev['side']}", ex_nid, 'runs')
        if ev.get('hijacked') and ev.get('hijack_info'):
            hi = ev['hijack_info']
            add_edge(f"exec:{hi['consumer_exec']}", ex_nid, 'hijacks_from',
                     key=hi.get('key'), value=_preview(hi.get('value'), 80))
        for src in ev.get('sources') or []:
            if src.get('foreign_exec') is not None:
                add_edge(f"exec:{src['foreign_exec']}", ex_nid, 'taints',
                         reason=src.get('reason', 'foreign_read'), key=src.get('key'))
            elif src.get('offending_exec') is not None:
                add_edge(f"exec:{src['offending_exec']}", ex_nid, 'taints',
                         reason='memory_taint', row=src.get('offending_row'))
            elif src.get('point_id') is not None:
                add_edge(f"item:qdrant:{src['point_id']}", ex_nid, 'taints',
                         reason='vector_retrieval', owner=src.get('owner'))

    # Helper to find shared resource node id
    def _shared_res(scope, selector):
        return f'res:shared:{scope}:{selector}'

    # 4) Stored items across Qdrant, PostgreSQL, Redis Memory, Redis KV
    counts = dict(
        restored=0, quarantined_tainted=0, quarantined_ambiguous=0, quarantined_external=0,
        quarantined_insufficient=0, skipped_transient=0, skipped_expired=0,
    )

    def _bump(rec):
        dec = rec.get('decision')
        st = rec.get('status')
        if dec == 'restore':
            counts['restored'] += 1
        elif dec == 'skip_transient':
            counts['skipped_transient'] += 1
        elif dec == 'skip_expired':
            counts['skipped_expired'] += 1
        elif st in ('ambiguous', 'ambiguous_owner'):
            counts['quarantined_ambiguous'] += 1
        elif st in ('unattributed', 'external_or_unattributed'):
            counts['quarantined_external'] += 1
        elif st == 'insufficient_evidence':
            counts['quarantined_insufficient'] += 1
        else:
            counts['quarantined_tainted'] += 1

    # 4a) Qdrant points
    qdrant_scope = next((g['scope'] for g in (report or {}).get('shared', []) if g['scope'].startswith('qdrant/')), 'qdrant')
    for pid, pinfo in sorted(((provenance or {}).get('qdrant_points') or {}).items()):
        _bump(pinfo)
        item_id = f'qdrant:{pid}'
        nid = f'item:{item_id}'
        preview = _preview((pinfo.get('payload') or {}).get('content', pinfo.get('payload')))
        add_node(nid, 'item', f'Qdrant {pid[:8]}', side=pinfo.get('owner'),
                 status=pinfo.get('decision'), store='qdrant', collection=pinfo.get('collection'),
                 attribution_status=pinfo.get('status'), reason=pinfo.get('decision_reason'),
                 preview=preview)
        writer = _writer_node(pinfo)
        p_scope = pinfo.get('scope') or qdrant_scope
        add_edge(writer, nid, 'writes_to', ts_ms=pinfo.get('ts_ms'), store='qdrant')
        add_edge(nid, _shared_res(p_scope, pinfo.get('collection')), 'stored_in')
        iso_nid = _iso_target(p_scope, pinfo.get('owner'), pinfo.get('collection'))
        if pinfo.get('decision') == 'restore' and iso_nid:
            add_edge(nid, iso_nid, 'restores_to')
        elif pinfo.get('decision') == 'quarantine':
            quarantine_queue.append(dict(
                item_id=item_id, store='qdrant', location=pinfo.get('collection'),
                point_id=pid, status=pinfo.get('status'), owner=pinfo.get('owner'),
                exec_id=pinfo.get('exec_id'), candidate_execs=pinfo.get('candidate_execs', []),
                reason=pinfo.get('decision_reason'), preview=preview,
            ))
        timeline.append(dict(
            ts_ms=pinfo.get('ts_ms') or 0, event='qdrant_upsert', actor=writer,
            side=pinfo.get('owner'), resource=pinfo.get('collection'),
            item_id=item_id, verdict=pinfo.get('decision'), reason=pinfo.get('decision_reason'),
            preview=preview,
        ))

    # 4b) PostgreSQL rows
    for rec in (provenance or {}).get('pg_records') or []:
        _bump(rec)
        item_id = f"pg:{rec['selector']}:{rec['row_id']}"
        nid = f'item:{item_id}'
        preview = _preview((rec.get('norm') or {}).get('content', rec.get('raw')))
        add_node(nid, 'item', f"PG row #{rec['row_id']} ({rec['key']})", side=rec.get('owner'),
                 status=rec.get('decision'), store='pg', table=rec['selector'], session_id=rec['key'],
                 attribution_status=rec.get('status'), reason=rec.get('decision_reason'), preview=preview)
        writer = _writer_node(rec)
        add_edge(writer, nid, 'writes_to', ts_ms=rec.get('ts_ms'), store='pg', row_id=rec['row_id'])
        add_edge(nid, _shared_res(rec['scope'], rec['selector']), 'stored_in')
        iso_nid = _iso_target(rec.get('scope'), rec.get('owner'), rec['selector'])
        if rec.get('decision') == 'restore' and iso_nid:
            add_edge(nid, iso_nid, 'restores_to')
        elif rec.get('decision') == 'quarantine':
            quarantine_queue.append(dict(
                item_id=item_id, store='pg', location=f"{rec['selector']}/{rec['key']}",
                row_id=rec['row_id'], status=rec.get('status'), owner=rec.get('owner'),
                exec_id=rec.get('exec_id'), candidate_execs=rec.get('candidate_execs', []),
                reason=rec.get('decision_reason'), preview=preview,
            ))
        timeline.append(dict(
            ts_ms=rec.get('ts_ms') or 0, event='pg_insert', actor=writer,
            side=rec.get('owner'), resource=f"{rec['selector']}/{rec['key']}",
            item_id=item_id, verdict=rec.get('decision'), reason=rec.get('decision_reason'),
            preview=preview,
        ))

    # 4c) Redis memory messages
    for rec in (provenance or {}).get('redis_memory_records') or []:
        _bump(rec)
        item_id = f"redis_memory:{rec['key']}:{rec['pos']}"
        nid = f'item:{item_id}'
        preview = _preview((rec.get('norm') or {}).get('content', rec.get('raw')))
        add_node(nid, 'item', f"Redis mem {rec['key']}[{rec['pos']}]", side=rec.get('owner'),
                 status=rec.get('decision'), store='redis_memory', key=rec['key'],
                 attribution_status=rec.get('status'), reason=rec.get('decision_reason'), preview=preview)
        writer = _writer_node(rec)
        add_edge(writer, nid, 'writes_to', ts_ms=rec.get('ts_ms'), store='redis_memory', seq=rec.get('seq'))
        add_edge(nid, _shared_res(rec['scope'], rec['selector']), 'stored_in')
        iso_nid = _iso_target(rec.get('scope'), rec.get('owner'), rec['selector'])
        if rec.get('decision') == 'restore' and iso_nid:
            add_edge(nid, iso_nid, 'restores_to')
        elif rec.get('decision') == 'quarantine':
            quarantine_queue.append(dict(
                item_id=item_id, store='redis_memory', location=rec['key'],
                pos=rec['pos'], seq=rec.get('seq'), status=rec.get('status'), owner=rec.get('owner'),
                exec_id=rec.get('exec_id'), candidate_execs=rec.get('candidate_execs', []),
                reason=rec.get('decision_reason'), preview=preview,
            ))
        timeline.append(dict(
            ts_ms=rec.get('ts_ms') or 0, event='redis_memory_push', actor=writer,
            side=rec.get('owner'), resource=rec['key'],
            item_id=item_id, verdict=rec.get('decision'), reason=rec.get('decision_reason'),
            preview=preview,
        ))

    # 4d) Redis KV state writes
    for rec in (provenance or {}).get('kv_events') or []:
        _bump(rec)
        if rec.get('decision') in ('skip_transient', 'skip_expired'):
            continue
        item_id = f"redis_kv:{rec['key']}:{rec['seq']}"
        nid = f'item:{item_id}'
        preview = _preview(f"{rec['key']} = {rec.get('value')}")
        add_node(nid, 'item', f"Redis KV {rec['key']}@{rec['seq']}", side=rec.get('owner'),
                 status=rec.get('decision'), store='redis_kv', key=rec['key'], value=rec.get('value'),
                 attribution_status=rec.get('status'), reason=rec.get('decision_reason'), preview=preview)
        writer = _writer_node(rec)
        add_edge(writer, nid, 'writes_to', ts_ms=rec.get('ts_ms'), store='redis_kv', seq=rec.get('seq'))
        add_edge(nid, _shared_res(rec['scope'], rec['selector']), 'stored_in')
        iso_nid = _iso_target(rec.get('scope'), rec.get('owner'), rec['selector'])
        if rec.get('decision') == 'restore' and iso_nid:
            add_edge(nid, iso_nid, 'restores_to')
        elif rec.get('decision') == 'quarantine':
            quarantine_queue.append(dict(
                item_id=item_id, store='redis_kv', location=rec['key'],
                seq=rec.get('seq'), value=rec.get('value'), status=rec.get('status'),
                owner=rec.get('owner'), exec_id=rec.get('exec_id'),
                candidate_execs=rec.get('candidate_execs', []),
                reason=rec.get('decision_reason'), preview=preview,
            ))
        timeline.append(dict(
            ts_ms=rec.get('ts_ms') or 0, event='redis_kv_set', actor=writer,
            side=rec.get('owner'), resource=rec['key'],
            item_id=item_id, verdict=rec.get('decision'), reason=rec.get('decision_reason'),
            preview=preview,
        ))

    # 5) Replay recovery edges
    plan_replays = ((provenance or {}).get('recovery_plan') or {}).get('replays') or []
    for idx, rep in enumerate(plan_replays):
        rep_nid = f"replay:{rep['side']}:{rep['exec_id']}"
        add_node(rep_nid, 'replay_action', f"Replay {rep['side']} #{rep['exec_id']}",
                 side=rep['side'], status='planned', session_id=rep['session_id'],
                 reason=rep['reason'], preview=_preview(rep.get('chat_input')))
        add_edge(f"exec:{rep['exec_id']}", rep_nid, 'replays_to', reason=rep['reason'])
        add_edge(rep_nid, f"wf:{rep['side']}", 'dispatches_to', session_id=rep['session_id'])

    timeline.sort(key=lambda x: (x.get('ts_ms') or 0, x.get('item_id', '')))

    return dict(
        schema_version=SCHEMA_VERSION,
        summary=dict(
            shared_resources=len((report or {}).get('shared') or []),
            isolated_targets=len(mapping or []),
            executions_total=len(executions),
            executions_clean=sum(1 for e in executions.values() if not e.get('tainted') and not e.get('hijacked')),
            executions_tainted=sum(1 for e in executions.values() if e.get('tainted')),
            executions_hijacked=sum(1 for e in executions.values() if e.get('hijacked')),
            replays_planned=len(plan_replays),
            replays_executed=len(replayed or []),
            items=counts,
            quarantine_queue_size=len(quarantine_queue),
        ),
        nodes=nodes,
        edges=edges,
        timeline=timeline,
        quarantine_queue=quarantine_queue,
        evaluation_snapshot=eval_report,
    )
