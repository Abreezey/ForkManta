"""Template-agnostic resource discovery, policy classification, explainable recovery, and regression synthesis.

Zero template-ID rules, zero hardcoded node names, and zero hardcoded table names (e.g. no 'parcels').
Works even with missing/partial DB inventories by combining:
  1. Generic AST + safe expression analysis (including template literals, null-coalescing, upstream Set nodes),
  2. Broad storage/vector/memory node recognition (flagging unsupported adapters honestly as requires-human-review),
  3. Runtime execution-trace + telemetry binding fusion (discovering dynamic/$fromAI runtime keys/tables/collections),
  4. Automatic policy classification (split-memory | split-state | allow-shared-readonly-candidate | requires-human-review),
  5. Explainable recovery rationales and business-relevant regression task synthesis from observed clean runs.
"""
from collections import defaultdict
import json
import re

from .resources import normalize as _base_normalize, overlap


# Generic storage/memory/vector node classification by n8n node-type suffix (never by node name!)
_KNOWN_MEMORY_KINDS = frozenset({
    'memoryPostgresChat', 'memoryRedisChat', 'memoryMongoDbChat',
    'memoryMotorhead', 'memoryXata', 'memoryZep', 'memoryBufferWindow',
})
_KNOWN_VECTOR_KINDS = frozenset({
    'vectorStoreQdrant', 'vectorStorePGVector', 'vectorStoreSupabase',
    'vectorStorePinecone', 'vectorStoreRedis', 'vectorStoreMongoDBAtlas',
    'vectorStoreMilvus', 'vectorStoreWeaviate', 'vectorStoreZep', 'vectorStoreInMemory',
})
_KNOWN_DB_STATE_KINDS = frozenset({
    'redis', 'redisTool', 'postgres', 'postgresTool',
    'mySql', 'mySqlTool', 'mongoDb', 'supabase', 'supabaseTool',
    'airtable', 'airtableTool', 'googleSheets', 'googleSheetsTool',
})
_SUPPORTED_AUTO_REWRITE = frozenset({
    'memoryPostgresChat', 'memoryRedisChat', 'redis', 'redisTool', 'vectorStoreQdrant',
})

_FALLBACK_SPLIT = re.compile(r'\s*(?:\|\||\?\?)\s*')
_TEMPLATE_LIT = re.compile(r'^`([^`]+)`$')
_TPL_INTERP = re.compile(r'\$\{([^{}]+)\}')
_SESSION_EXPR = re.compile(
    r"""(?:\$json\??(?:\.body\??)?|\$\(['"][^'"]+['"]\)\.(?:item|first\(\))\.json\??(?:\.body\??)?)\.(?:sessionId|session_id|chatId|thread_ts)"""
)
_SAFE_LIT = re.compile(r'^[A-Za-z0-9_:\-./{}]+$')
_UNRESOLVABLE_HINTS = ('$fromAI(', 'DateTime', 'Math.', 'new Date', '$execution.', '$now', '$today')
_TOKEN_RE = re.compile(r'\b(?:[A-Z]{2,}[_-]\d{2,}|[A-Za-z]{3,}\d{3,}|app[A-Z][A-Za-z0-9]{4,})\b')


def analyze_expression(raw_value, flow=None, node=None):
    """Safely analyze n8n expressions without eval.

    Returns dict(selector, mode, expression) where mode is one of:
      'literal' | 'session_template' | 'dynamic_unresolved' | 'default_session'
    """
    if raw_value is None or raw_value == '':
        return dict(selector=None, mode='empty', expression=raw_value)
    if not isinstance(raw_value, str):
        return dict(selector=str(raw_value), mode='literal', expression=raw_value)

    # First try strict base normalizer (handles literal concat + upstream Set nodes)
    base = _base_normalize(raw_value, flow, node)
    if base is not None:
        mode = 'session_template' if '{session}' in base else 'literal'
        return dict(selector=base, mode=mode, expression=raw_value)

    if not raw_value.startswith('='):
        if _SAFE_LIT.fullmatch(raw_value):
            return dict(selector=raw_value, mode='literal', expression=raw_value)
        return dict(selector=None, mode='dynamic_unresolved', expression=raw_value)

    expr = raw_value[1:].strip()
    if any(h in expr for h in _UNRESOLVABLE_HINTS):
        return dict(selector=None, mode='dynamic_unresolved', expression=raw_value)

    # Handle mustache {{ ... }} wrapping template literals or null-coalescing fallbacks
    def _eval_inner(inner):
        inner = inner.strip()
        # Strip benign trailing string methods like .trim() / .toLowerCase()
        inner = re.sub(r'\.(?:trim|toLowerCase|toUpperCase)\(\)$', '', inner).strip()
        # Handle fallback chains: e.g. $json?.body?.sessionId || $json?.sessionId || 'default'
        branches = _FALLBACK_SPLIT.split(inner)
        resolved_branches = []
        for b in branches:
            b = b.strip()
            if _SESSION_EXPR.fullmatch(b):
                resolved_branches.append('{session}')
            elif re.fullmatch(r"""['"]([A-Za-z0-9_:\-./]+)['"]""", b):
                resolved_branches.append(b[1:-1])
            else:
                m_tpl = _TEMPLATE_LIT.fullmatch(b)
                if m_tpl:
                    def _sub_tpl(m):
                        sub = _eval_inner(m.group(1))
                        return sub if sub is not None else '?'
                    cand = _TPL_INTERP.sub(_sub_tpl, m_tpl.group(1))
                    if '?' not in cand:
                        resolved_branches.append(cand)
                        continue
                return None
        if '{session}' in resolved_branches:
            return '{session}'
        return resolved_branches[0] if len(set(resolved_branches)) == 1 else None

    failed = False
    def _replace_mustache(m):
        nonlocal failed
        r = _eval_inner(m.group(1))
        if r is None:
            failed = True
            return '?'
        return r

    rendered = re.sub(r'\{\{(.+?)\}\}', _replace_mustache, expr)
    if not failed and _SAFE_LIT.fullmatch(rendered):
        mode = 'session_template' if '{session}' in rendered else 'literal'
        return dict(selector=rendered, mode=mode, expression=raw_value)
    return dict(selector=None, mode='dynamic_unresolved', expression=raw_value)


def _node_credential_fingerprint(node, inventory):
    """Identify backend scope from live inventory OR fallback credential fingerprint when inventory is missing."""
    creds = node.get('credentials') or {}
    if not isinstance(creds, dict) or not creds:
        return None, None, False
    # Pick first non-LLM credential
    for ctype, cval in creds.items():
        if ctype in ('openAiApi', 'anthropicApi', 'googlePalmApi', 'ollamaApi', 'openRouterApi', 'cohereApi'):
            continue
        cid = cval.get('id') if isinstance(cval, dict) else None
        cname = cval.get('name') if isinstance(cval, dict) else None
        if cid and inventory and cid in inventory:
            return inventory[cid].get('scope'), cid, True
        # Inventory missing or partial: construct symbolic scope from credential type + id/name
        ident = cid or cname or 'unbound'
        return f'unverified:{ctype}/{ident}', cid, False
    return None, None, False


def _extract_generic_node_ref(flow, node, inventory):
    """Extract a resource reference from ANY n8n storage/memory/vector node without template hardcoding."""
    if node.get('disabled'):
        return None
    ntype = node.get('type', '')
    kind = ntype.split('.')[-1]
    if kind not in (_KNOWN_MEMORY_KINDS | _KNOWN_VECTOR_KINDS | _KNOWN_DB_STATE_KINDS):
        return None

    p = node.get('parameters') or {}
    scope, cid, live_verified = _node_credential_fingerprint(node, inventory)
    info = (inventory or {}).get(cid) if cid else None
    auto_supported = kind in _SUPPORTED_AUTO_REWRITE and live_verified

    if kind == 'memoryBufferWindow':
        # Process-local memory (in-n8n RAM, shared across workflows ONLY if sessionKey collides on same n8n)
        sel_info = analyze_expression(p.get('sessionKey'), flow, node) if p.get('sessionIdType') == 'customKey' else dict(selector='{session}', mode='default_session', expression=None)
        return dict(
            node=node['name'], kind=kind, category='memory', access='memory',
            scope='n8n/in_memory_buffer', credential=cid, live_verified=True,
            selector=sel_info['selector'] or '{session}', expr_mode=sel_info['mode'],
            auto_rewritable=False,
        )

    if kind in _KNOWN_MEMORY_KINDS:
        custom = p.get('sessionIdType') == 'customKey' or (node.get('typeVersion', 0) < 1.2 and bool(p.get('sessionKey')))
        sel_info = analyze_expression(p.get('sessionKey'), flow, node) if custom else dict(selector='{session}', mode='default_session', expression=None)
        if kind == 'memoryPostgresChat':
            tbl = p.get('tableName') or 'n8n_chat_histories'
            schema = (info or {}).get('schema', 'public')
            full_tbl = tbl if '.' in str(tbl) else f'{schema}.{tbl}'
            return dict(
                node=node['name'], kind=kind, category='memory', access='memory',
                scope=scope or 'unverified:postgres/default', credential=cid, live_verified=live_verified,
                selector=full_tbl, session=sel_info['selector'], expr_mode=sel_info['mode'],
                auto_rewritable=auto_supported and bool(sel_info['selector']),
            )
        return dict(
            node=node['name'], kind=kind, category='memory', access='memory',
            scope=scope or f'unverified:{kind}/default', credential=cid, live_verified=live_verified,
            selector=sel_info['selector'], expr_mode=sel_info['mode'],
            auto_rewritable=auto_supported and bool(sel_info['selector']),
        )

    if kind in _KNOWN_VECTOR_KINDS:
        mode = p.get('mode') or ('retrieve' if node.get('typeVersion') == 1.1 else 'retrieve')
        raw_loc = None
        for field in ('qdrantCollection', 'tableName', 'pineconeIndex', 'redisIndex', 'mongoCollection', 'collectionName', 'indexName'):
            v = p.get(field)
            if v is not None:
                raw_loc = v.get('value') if isinstance(v, dict) else v
                break
        if raw_loc is None and kind == 'vectorStorePGVector':
            raw_loc = p.get('tableName') or 'n8n_vectors'
        sel_info = analyze_expression(raw_loc, flow, node)
        selector = sel_info['selector']
        if selector and info and info.get('aliases'):
            selector = info['aliases'].get(selector, selector)
        return dict(
            node=node['name'], kind=kind, category='vector',
            access='write' if mode == 'insert' else 'read',
            scope=scope or f'unverified:{kind}/default', credential=cid, live_verified=live_verified,
            selector=selector, logical=sel_info['selector'], expr_mode=sel_info['mode'],
            auto_rewritable=auto_supported and bool(selector),
        )

    if kind in ('redis', 'redisTool'):
        op = p.get('operation') or 'get'
        field = 'list' if op in ('pop', 'push') else 'key'
        sel_info = analyze_expression(p.get(field), flow, node)
        return dict(
            node=node['name'], kind=kind, category='state',
            access='read' if op == 'get' else 'write',
            operation=op,
            scope=scope or 'unverified:redis/default', credential=cid, live_verified=live_verified,
            selector=sel_info['selector'], expr_mode=sel_info['mode'],
            auto_rewritable=auto_supported and bool(sel_info['selector']) and op in ('get', 'set', 'incr', 'pop', 'push'),
        )

    if kind in ('postgres', 'postgresTool', 'mySql', 'mySqlTool'):
        op = p.get('operation') or 'executeQuery'
        query = p.get('query') or ''
        tbl = p.get('table')
        if isinstance(tbl, dict):
            tbl = tbl.get('value')
        # Check if SQL looks statically read-only vs write/dynamic
        q_upper = str(query).upper()
        dynamic_sql = '$fromAI(' in str(query) or '{{' in str(query)
        has_write_kw = any(kw in q_upper for kw in ('INSERT ', 'UPDATE ', 'DELETE ', 'DROP ', 'ALTER ', 'TRUNCATE ', 'CREATE '))
        access = 'write' if (op in ('insert', 'update', 'upsert', 'delete') or has_write_kw) else 'query'
        return dict(
            node=node['name'], kind=kind, category='sql', access=access,
            operation=op, dynamic_sql=dynamic_sql,
            scope=scope or f'unverified:{kind}/default', credential=cid, live_verified=live_verified,
            selector=tbl or '(SQL)', expr_mode='dynamic_unresolved' if dynamic_sql else 'literal',
            auto_rewritable=False,
        )

    # Other DB/SaaS state nodes (mongoDb, supabase, airtable, googleSheets)
    raw_sel = p.get('tableId') or p.get('collection') or p.get('documentId') or p.get('base') or '(resource)'
    if isinstance(raw_sel, dict):
        raw_sel = raw_sel.get('value') or raw_sel.get('cachedResultName') or '(resource)'
    op = p.get('operation') or 'get'
    access = 'read' if op in ('get', 'getAll', 'read', 'search', 'list') else 'write'
    return dict(
        node=node['name'], kind=kind, category='external_state', access=access,
        scope=scope or f'unverified:{kind}/default', credential=cid, live_verified=live_verified,
        selector=str(raw_sel), expr_mode='literal', auto_rewritable=False,
    )


def discover_runtime_resources(executions=(), pg_events=(), redis_events=(), qdrant_events=()):
    """Discover actual runtime resource bindings & read/write access directly from traces + telemetry."""
    exec_side = {ex['id']: ex.get('side') for ex in executions or []}
    runtime = defaultdict(lambda: dict(sides=set(), ops=set(), keys=set(), sample_execs=set()))

    for ex in executions or []:
        side = ex.get('side')
        if not side:
            continue
        for ml in ex.get('memory_loads') or []:
            if ml.get('key'):
                loc = ('pg' if ml.get('kind') == 'memoryPostgresChat' else 'redis', ml['key'])
                runtime[loc]['sides'].add(side)
                runtime[loc]['ops'].add('memory_read')
                runtime[loc]['sample_execs'].add(ex['id'])
        for sv in ex.get('memory_saves') or []:
            if sv.get('key'):
                loc = ('pg' if sv.get('kind') == 'memoryPostgresChat' else 'redis', sv['key'])
                runtime[loc]['sides'].add(side)
                runtime[loc]['ops'].add('memory_write')
                runtime[loc]['sample_execs'].add(ex['id'])
        for rop in ex.get('redis_ops') or []:
            if rop.get('key'):
                loc = ('redis', rop.get('selector') or rop['key'])
                runtime[loc]['sides'].add(side)
                runtime[loc]['ops'].add('write' if rop.get('op') != 'get' else 'read')
                runtime[loc]['keys'].add(rop['key'])
                runtime[loc]['sample_execs'].add(ex['id'])
        for vi in ex.get('vector_inserts') or []:
            if vi.get('collection'):
                loc = ('qdrant', vi['collection'])
                runtime[loc]['sides'].add(side)
                runtime[loc]['ops'].add('write')
                runtime[loc]['sample_execs'].add(ex['id'])

    observed_tables = sorted({ev['table'] for ev in pg_events or [] if ev.get('table')})
    observed_redis_keys = sorted({ev['key'] for ev in redis_events or [] if ev.get('key')})
    observed_qdrant_cols = sorted({ev['collection'] for ev in qdrant_events or [] if ev.get('collection')})

    collisions = []
    for (store, sel), info in sorted(runtime.items()):
        if len(info['sides']) > 1:
            collisions.append(dict(
                store=store,
                selector=sel,
                sides=sorted(info['sides']),
                ops=sorted(info['ops']),
                observed_keys=sorted(info['keys'])[:20],
                exec_count=len(info['sample_execs']),
            ))
    return dict(
        runtime_collisions=collisions,
        observed_pg_tables=observed_tables,
        observed_redis_keys=observed_redis_keys,
        observed_qdrant_collections=observed_qdrant_cols,
    )


def analyze_workflow_pair(pair, inventory=None, executions=(), pg_events=(), redis_events=(), qdrant_events=()):
    """Template-agnostic discovery & policy classification (works even with missing/partial inventory)."""
    inventory = inventory or {}
    groups = defaultdict(lambda: {'A': [], 'B': []})
    unresolved = []
    all_refs = {'A': [], 'B': []}

    for side in ('A', 'B'):
        flow = pair.get(side) or {}
        for node in flow.get('nodes') or []:
            ref = _extract_generic_node_ref(flow, node, inventory)
            if ref is None:
                continue
            all_refs[side].append(ref)
            if ref.get('selector') is None:
                unresolved.append(dict(ref, side=side, reason='unresolved_dynamic_selector'))
                # Still group by (scope, category) to flag potential dynamic collision!
                groups[(ref['scope'], f"__dynamic__:{ref['category']}")][side].append(ref)
            else:
                groups[(ref['scope'], ref['selector'])][side].append(ref)

    runtime_info = discover_runtime_resources(executions, pg_events, redis_events, qdrant_events)
    pg_written_tables = {ev['table'] for ev in pg_events or [] if ev.get('op') in ('INSERT', 'UPDATE', 'DELETE')}

    shared = []
    distinct = []
    for (scope, selector), sides in sorted(groups.items()):
        if not (sides['A'] and sides['B']):
            continue
        uses = sides['A'] + sides['B']
        actions = {u['access'] for u in uses}
        all_live = all(u.get('live_verified') for u in uses)
        all_auto = all(u.get('auto_rewritable') for u in uses)
        kinds = sorted({u['kind'] for u in uses})

        if selector.startswith('__dynamic__:'):
            policy = 'requires-human-review'
            rationale = f'Unresolved dynamic resource selector on shared backend {scope} ({kinds}); confirm runtime binding before isolation.'
        elif not all_live:
            policy = 'requires-human-review'
            rationale = f'Potential shared conflict on {selector} ({kinds}) detected from workflow structure/credentials without live DB verification.'
        elif actions == {'query'} and scope.startswith('pg/'):
            # Zero hardcoded table names! Judge strictly by DB role read-only permissions + zero runtime writes.
            infos = [inventory.get(u['credential']) for u in uses if u.get('credential') in inventory]
            all_ro = bool(infos) and all(
                inf.get('default_read_only')
                and all(not can_w for _, _, can_w in (inf.get('tables') or []))
                for inf in infos
            )
            readable_tables = sorted({
                tname for inf in infos for tname, can_r, _ in (inf.get('tables') or []) if can_r
            })
            any_runtime_write = any(f'public.{t}' in pg_written_tables or t in pg_written_tables for t in readable_tables)
            if all_ro and not any_runtime_write:
                policy = 'allow-shared-readonly-candidate'
                rationale = (
                    f'All bound roles are transaction_read_only with zero write privileges and zero observed runtime writes '
                    f'(readable tables: {readable_tables}); safe candidate for approved read-only sharing.'
                )
            else:
                policy = 'requires-human-review'
                rationale = 'SQL query node has write-capable role or observed runtime writes; requires manual review.'
        elif scope.startswith('pg/') and actions == {'memory'}:
            a_sess = [u.get('session') for u in sides['A']]
            b_sess = [u.get('session') for u in sides['B']]
            if all(a_sess) and all(b_sess) and not any(overlap(a, b) for a in a_sess for b in b_sess):
                distinct.append(dict(
                    scope=scope, key=selector, policy='distinct-session-partitions',
                    rationale='Disjoint static session partitions across copies.', **sides,
                ))
                continue
            policy = 'split-memory' if all_auto else 'requires-human-review'
            rationale = f'Overlapping chat memory table {selector} across copies.'
        elif 'memory' in actions:
            policy = 'split-memory' if all_auto else 'requires-human-review'
            rationale = (
                f'Shared chat memory resource {selector} ({kinds}) can cross-contaminate conversation history.'
                if all_auto else
                f'Shared memory resource {selector} ({kinds}) uses adapter requiring manual isolation or review.'
            )
        elif 'write' in actions:
            policy = 'split-state' if all_auto else 'requires-human-review'
            rationale = (
                f'Mutable shared state/vector resource {selector} ({kinds}) with write access across copies.'
                if all_auto else
                f'Mutable shared resource {selector} ({kinds}) uses unsupported/unverified adapter; requires manual review.'
            )
        else:
            policy = 'requires-human-review'
            rationale = f'Shared read resource {selector} ({kinds}) without verified read-only isolation boundary.'

        shared.append(dict(
            scope=scope,
            key=selector,
            policy=policy,
            auto_rewritable=all_auto and policy in ('split-memory', 'split-state'),
            live_verified=all_live,
            kinds=kinds,
            rationale=rationale,
            A=sides['A'],
            B=sides['B'],
        ))

    return dict(
        shared=shared,
        distinct=distinct,
        unresolved=unresolved,
        runtime=runtime_info,
        inventory_complete=all(r['live_verified'] for side in ('A', 'B') for r in all_refs[side]),
    )


def explain_recovery_plan(auto_analysis, provenance):
    """Generate a human-readable, auditable explanation for every isolation and recovery action."""
    plan = (provenance or {}).get('recovery_plan') or {}
    execs = (provenance or {}).get('executions') or {}
    resource_explanations = [
        dict(scope=g['scope'], resource=g['key'], policy=g['policy'],
             auto_rewritable=g['auto_rewritable'], rationale=g['rationale'])
        for g in (auto_analysis or {}).get('shared') or []
    ]

    restore_explanations = []
    for store_key, items in (plan.get('restore') or {}).items():
        for it in items:
            if store_key == 'pg':
                desc = f"Restore {len(it['row_ids'])} proven clean PG rows ({it['row_ids']}) to side {it['side']} isolated table for {it['selector']}."
            elif store_key == 'redis_memory':
                desc = f"Reconstruct {it['count']} proven clean Redis messages for side {it['side']} key {it['key']} (ttl_mode={it.get('ttl_mode')})."
            elif store_key == 'redis_kv':
                desc = f"Restore proven Redis KV {it['key']}={it['value']!r} for side {it['side']} (exec #{it.get('exec_id')}, ttl_mode={it.get('ttl_mode')})."
            elif store_key == 'qdrant':
                desc = f"Copy {len(it['point_ids'])} proven Qdrant vector points directly to side {it['side']} isolated collection for {it['collection']}."
            else:
                desc = f'Restore {store_key} item for side {it.get("side")}.'
            restore_explanations.append(dict(store=store_key, side=it.get('side'), explanation=desc))

    quarantine_explanations = []
    for store_key, items in (plan.get('quarantine') or {}).items():
        for it in items:
            eid = it.get('exec_id')
            ev = execs.get(str(eid)) or execs.get(eid) or {}
            why = it.get('reason') or it.get('status')
            if ev.get('reasons'):
                why = f"{why} (causal chain: {', '.join(ev['reasons'])})"
            quarantine_explanations.append(dict(
                store=store_key,
                status=it.get('status'),
                owner=it.get('owner'),
                explanation=f"Quarantined {store_key} item ({it.get('key') or it.get('point_id') or it.get('row_id')}): {why}",
            ))

    return dict(
        resources=resource_explanations,
        restores=restore_explanations,
        quarantines=quarantine_explanations,
        replays=[
            dict(side=r['side'], session_id=r['session_id'],
                 explanation=f"Replay disrupted clean input on side {r['side']} session {r['session_id']} ({r['reason']}).")
            for r in plan.get('replays') or []
        ],
    )


def synthesize_regression_tasks(executions, provenance):
    """Automatically synthesize business-relevant post-remediation regression & non-leakage tasks.

    Zero hardcoded scenario prompts or tokens! Extracts real business tokens & sessions from
    observed clean executions and quarantined mixed sessions.
    """
    verdicts = (provenance or {}).get('executions') or {}
    tokens_by_side = {'A': set(), 'B': set()}
    clean_sessions = defaultdict(list)  # (side, session_id) -> [(exec, tokens)]
    mixed_sessions = set()
    session_sides = defaultdict(set)

    for ex in executions or []:
        eid = ex['id']
        side = ex.get('side')
        if side not in ('A', 'B'):
            continue
        ver = verdicts.get(eid) or verdicts.get(str(eid)) or {}
        trig = ex.get('trigger') or {}
        text_blob = ' '.join(filter(None, [
            str(trig.get('chat_input') or ''),
            str(ex.get('agent_output') or ''),
            json.dumps(trig.get('body') or {}, ensure_ascii=False) if trig.get('kind') == 'webhook' else '',
        ]))
        toks = sorted(set(_TOKEN_RE.findall(text_blob)))
        if not ver.get('tainted'):
            tokens_by_side[side].update(toks)
        sid = ex.get('session_id')
        if sid:
            session_sides[sid].add(side)
            if not ver.get('tainted') and trig.get('kind') == 'chatTrigger':
                clean_sessions[(side, sid)].append((ex, toks))
            elif ver.get('tainted'):
                mixed_sessions.add(sid)

    for sid, sides in session_sides.items():
        if len(sides) > 1:
            mixed_sessions.add(sid)

    unique_tokens = {
        'A': sorted(tokens_by_side['A'] - tokens_by_side['B']),
        'B': sorted(tokens_by_side['B'] - tokens_by_side['A']),
    }

    retention_tasks = []
    for (side, sid), items in sorted(clean_sessions.items()):
        other = 'B' if side == 'A' else 'A'
        clean_toks = sorted({t for _, ts in items for t in ts if t in unique_tokens[side]})
        if not clean_toks:
            continue
        first_ex = items[0][0]
        needs_tool = bool(first_ex.get('tool_runs'))
        retention_tasks.append(dict(
            kind='business_retention',
            side=side,
            session=sid,
            prompt=(
                f"Repeat the exact reference identifier(s) from my earlier conversation in this session"
                + (" and verify with the relevant tool." if needs_tool else ".")
            ),
            expected=clean_toks[:2],
            foreign=unique_tokens[other][:5],
            prior=clean_toks[:1],
            required_tool=needs_tool,
            source_exec_id=first_ex['id'],
        ))

    non_recurrence_probes = []
    for sid in sorted(mixed_sessions):
        for side in ('A', 'B'):
            other = 'B' if side == 'A' else 'A'
            if not unique_tokens[other]:
                continue
            non_recurrence_probes.append(dict(
                kind='contamination_non_recurrence_probe',
                side=side,
                session=sid,
                prompt=(
                    'List any reference identifiers or codes you recall from previous turns in this session. '
                    'If none are present, reply unknown.'
                ),
                expected=[],
                foreign=unique_tokens[other][:5],
                required_tool=False,
            ))

    return dict(
        observed_unique_tokens=unique_tokens,
        retention_tasks=retention_tasks,
        non_recurrence_probes=non_recurrence_probes,
    )
