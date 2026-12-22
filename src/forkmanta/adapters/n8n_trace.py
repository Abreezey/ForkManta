"""Extract structured execution traces from n8n's native SQLite execution store.

Works offline on recorded runs and live under concurrent executions without
modifying workflow business logic or inspecting scenario expected labels.
"""
from datetime import datetime, timezone
import json
import re
import sqlite3
from pathlib import Path

def point_ids(value):
    if isinstance(value, str) and value.lstrip()[:1] in ('[', '{'):
        try:
            yield from point_ids(json.loads(value))
        except ValueError:
            pass
    elif isinstance(value, list):
        for element in value:
            yield from point_ids(element)
    elif isinstance(value, dict):
        if 'id' in value and 'pageContent' in value:
            yield str(value['id'])
        if value.get('type') == 'text':
            yield from point_ids(value.get('text'))
        if 'response' in value:
            yield from point_ids(value['response'])

from ..discovery.resources import normalize
from ..identity.resolver import resolve_execution_identities


def unflatted(raw):
    """Decode n8n's flatted JSON payload safely with cycle protection."""
    arr = json.loads(raw)
    cache = {}

    def get(idx):
        if idx in cache:
            return cache[idx]
        item = arr[idx]
        if isinstance(item, dict):
            out = {}
            cache[idx] = out
            for k, v in item.items():
                out[k] = resolve(v)
            return out
        if isinstance(item, list):
            out = []
            cache[idx] = out
            for v in item:
                out.append(resolve(v))
            return out
        cache[idx] = item
        return item

    def resolve(val):
        if isinstance(val, str) and val.isdigit():
            idx = int(val)
            if 0 <= idx < len(arr):
                return get(idx)
        return val

    return get(0) if arr else {}


def parse_n8n_timestamp_ms(value):
    """Parse n8n SQLite UTC timestamps like '2026-12-19 17:22:32.908' into epoch ms."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp() * 1000.0


def normalize_lc_message(msg):
    """Normalize a LangChain serialized message (both SQL/Redis and runData forms)."""
    if not isinstance(msg, dict):
        return dict(type='unknown', content=str(msg), tool_call_id=None, tool_calls=[])
    # Form 1: runData constructor form: {"lc":1,"type":"constructor","id":[...,"HumanMessage"],"kwargs":{...}}
    if msg.get('type') == 'constructor' and isinstance(msg.get('kwargs'), dict):
        cls_name = (msg.get('id') or [''])[-1].lower()
        if 'human' in cls_name:
            mtype = 'human'
        elif 'ai' in cls_name:
            mtype = 'ai'
        elif 'tool' in cls_name:
            mtype = 'tool'
        elif 'system' in cls_name:
            mtype = 'system'
        else:
            mtype = cls_name or 'unknown'
        kw = msg['kwargs']
        tcs = kw.get('tool_calls') or []
        return dict(
            type=mtype,
            content=kw.get('content', ''),
            tool_call_id=kw.get('tool_call_id'),
            tool_calls=[tc.get('id') for tc in tcs if isinstance(tc, dict) and tc.get('id')],
            name=kw.get('name'),
        )
    # Form 2: Redis stored form: {"type":"human","data":{"content":...}}
    if isinstance(msg.get('data'), dict) and msg.get('type') in ('human', 'ai', 'tool', 'system'):
        d = msg['data']
        tcs = d.get('tool_calls') or []
        return dict(
            type=msg['type'],
            content=d.get('content', ''),
            tool_call_id=d.get('tool_call_id'),
            tool_calls=[tc.get('id') for tc in tcs if isinstance(tc, dict) and tc.get('id')],
            name=d.get('name'),
        )
    # Form 3: PostgreSQL stored form: {"type":"human","content":...}
    tcs = msg.get('tool_calls') or []
    return dict(
        type=msg.get('type', 'unknown'),
        content=msg.get('content', ''),
        tool_call_id=msg.get('tool_call_id'),
        tool_calls=[tc.get('id') for tc in tcs if isinstance(tc, dict) and tc.get('id')],
        name=msg.get('name'),
    )


def message_signature(norm):
    """Canonical comparable key for a normalized LangChain message."""
    content = norm.get('content', '')
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False, sort_keys=True)
    return (
        norm.get('type', 'unknown'),
        content,
        norm.get('tool_call_id') or '',
        tuple(sorted(norm.get('tool_calls') or [])),
    )


def _first_json(run_entry, preferred_channels=('main', 'ai_memory', 'ai_tool', 'ai_vectorStore', 'ai_languageModel')):
    data = run_entry.get('data') or {}
    for ch in preferred_channels:
        branches = data.get(ch)
        if branches:
            for branch in branches:
                if branch:
                    return ch, [item.get('json', {}) for item in branch if isinstance(item, dict)]
    for ch, branches in data.items():
        if branches:
            for branch in branches:
                if branch:
                    return ch, [item.get('json', {}) for item in branch if isinstance(item, dict)]
    return None, []


def _input_override_json(run_entry):
    io = run_entry.get('inputOverride') or {}
    for ch, branches in io.items():
        if branches:
            for branch in branches:
                if branch:
                    return ch, [item.get('json', {}) for item in branch if isinstance(item, dict)]
    return None, []


def _resolve_selector(template, session_id):
    if not template:
        return None
    if '{session}' in template:
        return template.replace('{session}', session_id) if session_id is not None else None
    return template


def extract_execution_trace(exec_row, raw_data, workflow_sides, workflow_specs=None):
    """Build a structured ExecutionTrace dict from one n8n execution_entity + execution_data row."""
    eid, wid, status, started_at, stopped_at = exec_row
    side = workflow_sides.get(wid)
    obj = unflatted(raw_data) if raw_data else {}
    run_data = (obj.get('resultData') or {}).get('runData') or {}

    flow = (workflow_specs or {}).get(side) if side else None
    nodes_by_name = {n['name']: n for n in (flow or {}).get('nodes', [])}

    # Build selector templates for workflow nodes if spec is available
    node_selectors = {}
    if flow:
        for node in flow.get('nodes', []):
            kind = node['type'].split('.')[-1]
            p = node.get('parameters') or {}
            if kind in ('redis', 'redisTool'):
                op = p.get('operation')
                field = 'list' if op in ('pop', 'push') else 'key'
                node_selectors[node['name']] = (kind, op, normalize(p.get(field), flow, node))
            elif kind in ('memoryRedisChat', 'memoryPostgresChat'):
                custom = p.get('sessionIdType') == 'customKey' or node.get('typeVersion', 0) < 1.2
                sel = normalize(p.get('sessionKey'), flow, node) if custom else '{session}'
                table = p.get('tableName') or 'n8n_chat_histories'
                node_selectors[node['name']] = (kind, 'memory', sel if kind == 'memoryRedisChat' else table)
            elif kind == 'vectorStoreQdrant':
                loc = p.get('qdrantCollection') or {}
                col = loc.get('value') if isinstance(loc, dict) else loc
                mode = p.get('mode', 'retrieve' if node.get('typeVersion') == 1.1 else None)
                node_selectors[node['name']] = (kind, mode, col)

    started_ms = parse_n8n_timestamp_ms(started_at)
    stopped_ms = parse_n8n_timestamp_ms(stopped_at)

    # Also compute min/max node run timestamps (n8n runData startTime is exact epoch ms!)
    node_times = []
    for runs in run_data.values():
        for r in runs:
            st = r.get('startTime')
            et = r.get('executionTime') or 0
            if isinstance(st, (int, float)):
                node_times.append((float(st), float(st) + float(et)))
    if node_times:
        run_start_ms = min(a for a, _ in node_times)
        run_end_ms = max(b for _, b in node_times)
    else:
        run_start_ms = started_ms
        run_end_ms = stopped_ms

    # 1) Identify trigger & session_id / chat_input / webhook body
    trigger = dict(node=None, kind=None, session_id=None, chat_input=None, body=None)
    for nname, runs in run_data.items():
        if not runs:
            continue
        node = nodes_by_name.get(nname)
        kind = node['type'].split('.')[-1] if node else None
        _, items = _first_json(runs[0], ('main',))
        first = items[0] if items else {}
        if kind == 'chatTrigger' or ('action' in first and 'sessionId' in first and 'chatInput' in first):
            trigger = dict(
                node=nname,
                kind='chatTrigger',
                session_id=first.get('sessionId'),
                chat_input=first.get('chatInput'),
                body=first,
            )
            break
        if kind == 'webhook' or ('body' in first and 'headers' in first):
            trigger = dict(
                node=nname,
                kind='webhook',
                session_id=(first.get('body') or {}).get('sessionId') if isinstance(first.get('body'), dict) else None,
                chat_input=(first.get('body') or {}).get('chatInput') if isinstance(first.get('body'), dict) else None,
                body=first.get('body'),
            )
            break

    # 1b) Resolve multi-layer cross-platform business identity & concrete storage session keys!
    raw_trigger_sid = trigger.get('session_id')
    identity_bundle = resolve_execution_identities(
        flow=flow,
        run_data=run_data,
        trigger=trigger,
        side=side,
        workflow_id=wid,
        exec_id=eid,
    )
    session_id = identity_bundle.get('primary_session_key') or trigger.get('session_id')
    if not trigger.get('chat_input') and (identity_bundle.get('platform_identity') or {}).get('business_message'):
        trigger['chat_input'] = identity_bundle['platform_identity']['business_message']
    if trigger.get('session_id') is None and session_id is not None:
        trigger['session_id'] = session_id
    memory_loads = []
    memory_saves = []
    llm_runs = []
    tool_runs = []
    redis_ops = []
    vector_inserts = []
    agent_input = None
    agent_output = None

    for nname, runs in run_data.items():
        node = nodes_by_name.get(nname)
        kind = node['type'].split('.')[-1] if node else None
        p = (node or {}).get('parameters') or {}
        sel_info = node_selectors.get(nname)

        for idx, r in enumerate(runs):
            st = float(r.get('startTime') or run_start_ms or 0)
            et = float(r.get('executionTime') or 0)
            en = st + et
            out_ch, out_items = _first_json(r)
            in_ch, in_items = _input_override_json(r)
            first_out = out_items[0] if out_items else {}
            first_in = in_items[0] if in_items else {}

            # Memory subnodes (loadMemoryVariables / saveContext)
            if out_ch == 'ai_memory' or in_ch == 'ai_memory' or kind in (
                'memoryRedisChat', 'memoryPostgresChat', 'memoryBufferWindow'
            ):
                action = first_out.get('action') or first_in.get('action')
                raw_hist = first_out.get('chatHistory') or []
                norm_hist = [normalize_lc_message(m) for m in raw_hist]
                mem_key = None
                if sel_info:
                    if sel_info[0] == 'memoryRedisChat':
                        mem_key = (
                            (identity_bundle.get('session_by_node') or {}).get(nname)
                            or _resolve_selector(sel_info[2], session_id)
                        )
                    else:
                        mem_key = sel_info[2]
                if action == 'loadMemoryVariables':
                    val_in = first_in.get('values') if isinstance(first_in.get('values'), dict) else {}
                    if val_in.get('input') and agent_input is None:
                        agent_input = val_in.get('input')
                    memory_loads.append(dict(
                        node=nname, kind=kind, key=mem_key, run_index=idx,
                        start_ms=st, end_ms=en, messages=norm_hist,
                    ))
                elif action == 'saveContext':
                    inp = first_in.get('input') if isinstance(first_in.get('input'), dict) else {}
                    outp = first_in.get('output') if isinstance(first_in.get('output'), dict) else {}
                    if inp.get('input') and agent_input is None:
                        agent_input = inp.get('input')
                    memory_saves.append(dict(
                        node=nname, kind=kind, key=mem_key, run_index=idx,
                        start_ms=st, end_ms=en,
                        input_text=inp.get('input'),
                        output_text=outp.get('output'),
                        messages=norm_hist,
                    ))
                continue

            # LLM runs
            if out_ch == 'ai_languageModel' or kind in ('lmChatOpenAi', 'lmChatOllama'):
                gens = (first_out.get('response') or {}).get('generations') or []
                reply_text = ''
                if gens and gens[0] and isinstance(gens[0][0], dict):
                    reply_text = gens[0][0].get('text', '')
                llm_runs.append(dict(
                    node=nname, run_index=idx, start_ms=st, end_ms=en,
                    prompt_messages=first_in.get('messages') or [],
                    reply_text=reply_text,
                    token_usage=first_out.get('tokenUsage') or {},
                ))
                continue

            # Agent node
            if kind == 'agent' or (out_ch == 'main' and 'output' in first_out and 'agent' in nname.lower()):
                if isinstance(first_out.get('output'), str):
                    agent_output = first_out['output']

            # Vector store insert
            if kind == 'vectorStoreQdrant' and (sel_info and sel_info[1] == 'insert'):
                chunks = []
                for it in out_items:
                    if 'pageContent' in it:
                        chunks.append(dict(
                            pageContent=it['pageContent'],
                            metadata=it.get('metadata') or {},
                        ))
                vector_inserts.append(dict(
                    node=nname, collection=sel_info[2], run_index=idx,
                    start_ms=st, end_ms=en, chunks=chunks,
                ))
                continue

            # Tool / VectorStore retrieval runs (including inner ai_vectorStore behind toolVectorStore!)
            if out_ch in ('ai_tool', 'ai_vectorStore') or in_ch in ('ai_tool', 'ai_vectorStore'):
                pids = sorted(set(point_ids(first_out)))
                tool_runs.append(dict(
                    node=nname, kind=kind, channel=out_ch or in_ch, run_index=idx,
                    start_ms=st, end_ms=en, input=first_in, output=first_out,
                    point_ids=pids,
                ))
                # Also record redisTool ops!
                if kind == 'redisTool' and sel_info:
                    op = sel_info[1]
                    rkey = _resolve_selector(sel_info[2], raw_trigger_sid or session_id)
                    set_val = None
                    get_val = None
                    if op == 'set':
                        # Extract tool value argument (e.g., {"Value": "appIris206"})
                        if isinstance(first_in, dict) and len(first_in) == 1:
                            set_val = next(iter(first_in.values()))
                        elif isinstance(first_in, dict):
                            set_val = first_in.get('Value') or first_in.get('value')
                    elif op == 'get':
                        resp = first_out.get('response')
                        if isinstance(resp, list) and resp and isinstance(resp[0], dict):
                            get_val = next(iter(resp[0].values()))
                        elif isinstance(resp, str):
                            get_val = resp
                    redis_ops.append(dict(
                        node=nname, kind=kind, op=op, selector=sel_info[2], key=rkey,
                        run_index=idx, start_ms=st, end_ms=en,
                        input=first_in, output=first_out,
                        set_value=set_val, get_value=get_val,
                    ))
                continue

            # Regular n8n-nodes-base.redis nodes
            if kind == 'redis' and sel_info:
                op = sel_info[1]
                rkey = _resolve_selector(sel_info[2], raw_trigger_sid or session_id)
                prop = p.get('propertyName') or 'propertyName'
                rec = dict(
                    node=nname, kind=kind, op=op, selector=sel_info[2], key=rkey,
                    run_index=idx, start_ms=st, end_ms=en,
                )
                if op == 'push':
                    # Redis push passes its input JSON through; extract chatInput or messageData literal
                    mdata = p.get('messageData')
                    if isinstance(mdata, str) and 'chatInput' in mdata:
                        rec['push_value'] = first_out.get('chatInput')
                    elif isinstance(mdata, str) and not mdata.startswith('='):
                        rec['push_value'] = mdata
                    else:
                        rec['push_value'] = first_out.get('chatInput')
                elif op == 'pop':
                    rec['pop_value'] = first_out.get(prop)
                elif op == 'get':
                    rec['get_value'] = first_out.get(prop)
                elif op == 'set':
                    val = p.get('value')
                    if isinstance(val, str) and not val.startswith('='):
                        rec['set_value'] = val
                    rec['output'] = first_out
                elif op == 'incr':
                    rec['incr_value'] = first_out.get(rkey) if rkey in first_out else (
                        next(iter(first_out.values())) if len(first_out) == 1 else None
                    )
                redis_ops.append(rec)

    # Also capture agent input from buffer workflows (e.g. 8238's check_queue_is_empty -> message)
    if agent_input is None:
        for nname in ('check_queue_is_empty', 'Configure Agent Input'):
            if nname in run_data and run_data[nname]:
                _, items = _first_json(run_data[nname][-1], ('main',))
                if items:
                    cand = items[0].get('message') or items[0].get('userMessage')
                    if isinstance(cand, str) and cand:
                        agent_input = cand
                        break
    if agent_input is None:
        agent_input = trigger.get('chat_input')

    # Sort sub-events chronologically
    memory_loads.sort(key=lambda x: (x['start_ms'], x['run_index']))
    memory_saves.sort(key=lambda x: (x['start_ms'], x['run_index']))
    # Compute new_messages written by each saveContext (excluding prior loaded or concurrently interleaved history!)
    for sv in memory_saves:
        inp_txt = sv.get('input_text')
        out_txt = sv.get('output_text')
        if isinstance(inp_txt, str) and isinstance(out_txt, str):
            sv['new_messages'] = [
                dict(type='human', content=inp_txt, tool_call_id=None, tool_calls=[], name=None),
                dict(type='ai', content=out_txt, tool_call_id=None, tool_calls=[], name=None),
            ]
            continue
        prior_loads = [
            ml for ml in memory_loads
            if ml['node'] == sv['node'] and ml['start_ms'] <= sv['start_ms']
        ]
        prev_msgs = prior_loads[-1]['messages'] if prior_loads else []
        all_msgs = sv.get('messages') or []
        if prev_msgs and len(all_msgs) >= len(prev_msgs):
            # Strip the matching prefix of previously loaded messages
            prev_sigs = [message_signature(m) for m in prev_msgs]
            all_sigs = [message_signature(m) for m in all_msgs]
            if all_sigs[:len(prev_sigs)] == prev_sigs:
                sv['new_messages'] = all_msgs[len(prev_sigs):]
            else:
                # Sliding window evicted some oldest messages: find longest suffix of prev matching prefix of all
                cut = 0
                for k in range(min(len(prev_sigs), len(all_sigs)), 0, -1):
                    if prev_sigs[-k:] == all_sigs[:k]:
                        cut = k
                        break
                sv['new_messages'] = all_msgs[cut:]
        else:
            sv['new_messages'] = list(all_msgs)
    llm_runs.sort(key=lambda x: (x['start_ms'], x['run_index']))
    tool_runs.sort(key=lambda x: (x['start_ms'], x['run_index']))
    redis_ops.sort(key=lambda x: (x['start_ms'], x['run_index']))
    vector_inserts.sort(key=lambda x: (x['start_ms'], x['run_index']))

    # Extract NEW tool_call IDs generated inside this execution directly from native n8n LLM traces
    # (difference between later llm_runs and initial prompt/memory_loads — zero LLM proxy needed!).
    def _extract_prompt_tc_ids(prompt_msgs):
        found = set()
        for pm in prompt_msgs or []:
            if not isinstance(pm, str):
                continue
            for line in pm.splitlines():
                if line.startswith('AI: ['):
                    try:
                        arr = json.loads(line[4:])
                    except ValueError:
                        continue
                    if isinstance(arr, list):
                        for item in arr:
                            if isinstance(item, dict) and item.get('type') == 'tool_call' and item.get('id'):
                                found.add(str(item['id']))
        return found

    initial_tc_ids = set()
    for ml in memory_loads[:1]:
        for m in ml.get('messages') or []:
            if m.get('tool_call_id'):
                initial_tc_ids.add(m['tool_call_id'])
            for tcid in m.get('tool_calls') or []:
                initial_tc_ids.add(tcid)
    if llm_runs:
        initial_tc_ids.update(_extract_prompt_tc_ids(llm_runs[0].get('prompt_messages')))
    later_tc_ids = set()
    for lr in llm_runs[1:]:
        later_tc_ids.update(_extract_prompt_tc_ids(lr.get('prompt_messages')))
    native_tool_call_ids = sorted(later_tc_ids - initial_tc_ids)

    return dict(
        id=eid,
        workflow_id=wid,
        side=side,
        status=status,
        started_ms=started_ms,
        stopped_ms=stopped_ms,
        run_start_ms=run_start_ms,
        run_end_ms=run_end_ms,
        trigger=trigger,
        session_id=session_id,
        identity=identity_bundle,
        resolved_storage_sessions=identity_bundle.get('resolved_storage_sessions') or [],
        agent_input=agent_input,
        agent_output=agent_output,
        memory_loads=memory_loads,
        memory_saves=memory_saves,
        llm_runs=llm_runs,
        tool_runs=tool_runs,
        redis_ops=redis_ops,
        vector_inserts=vector_inserts,
        native_tool_call_ids=native_tool_call_ids,
    )


def read_executions(sqlite_path, workflow_sides, workflow_specs=None, min_id=0, max_id=None, exec_ids=None):
    """Load structured ExecutionTrace records directly from n8n's SQLite database."""
    path = Path(sqlite_path).resolve()
    traces = []
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as con:
        clauses = ['e.id > ?']
        params = [min_id]
        if max_id is not None:
            clauses.append('e.id <= ?')
            params.append(max_id)
        if exec_ids is not None:
            ids = list(exec_ids)
            if not ids:
                return []
            clauses.append(f"e.id IN ({','.join('?' for _ in ids)})")
            params.extend(ids)
        if workflow_sides:
            wids = list(workflow_sides.keys())
            clauses.append(f"e.workflowId IN ({','.join('?' for _ in wids)})")
            params.extend(wids)
        query = (
            'SELECT e.id, e.workflowId, e.status, e.startedAt, e.stoppedAt, d.data '
            'FROM execution_entity e LEFT JOIN execution_data d ON e.id = d.executionId '
            f"WHERE {' AND '.join(clauses)} ORDER BY e.id"
        )
        for row in con.execute(query, params).fetchall():
            traces.append(extract_execution_trace(row[:5], row[5], workflow_sides, workflow_specs))
    return traces
