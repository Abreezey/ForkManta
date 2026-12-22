"""Typed resource discovery and rewrite for n8n. Never evaluate arbitrary n8n expressions."""
from collections import defaultdict
from copy import deepcopy
import json
import re
from urllib import request

try:
    import psycopg
except ImportError:
    psycopg = None
try:
    import redis
except ImportError:
    redis = None

LOCAL = request.build_opener(request.ProxyHandler({}))


def discover(kind, cfg):
    """Called with the transient connection settings at credential binding time."""
    if kind=='postgres':
        with psycopg.connect(host=cfg['host'],port=cfg['port'],dbname=cfg['database'],
                             user=cfg['user'],password=cfg['password'],connect_timeout=4) as con:
            db,schema=con.execute('SELECT current_database(),current_schema()').fetchone()
            ro=con.execute('SHOW transaction_read_only').fetchone()[0]
            tables=con.execute("""SELECT relname,has_table_privilege(oid,'SELECT'),
                         has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE')
                         FROM pg_class WHERE relnamespace='public'::regnamespace
                         AND relkind IN ('r','p','v') ORDER BY relname""").fetchall()
            try:
                cluster=str(con.execute('SELECT system_identifier FROM pg_control_system()').fetchone()[0])
                source='pg_control_system'
            except psycopg.errors.InsufficientPrivilege:
                cluster=f"{con.info.hostaddr}:{con.info.port}"
                source='address'
            return dict(scope='pg/'+cluster+'/'+db,source=source,schema=schema,
                        default_read_only=ro=='on',tables=tables)
    if kind=='redis':
        with redis.Redis(host=cfg['host'],port=cfg['port'],db=cfg['database'],
                         password=cfg['password'],socket_timeout=5,decode_responses=True) as r:
            server=r.info('server')
            db=r.client_info()['db']
            return dict(scope=f"redis/{server['run_id']}/{db}",source='INFO + CLIENT INFO')
    if kind=='qdrantApi':
        def get(path):
            url=cfg['qdrantUrl'].rstrip('/')+path
            with LOCAL.open(request.Request(url,headers={'api-key':cfg['apiKey']}),timeout=5) as r:
                return json.load(r)['result']
        aliases={a['alias_name']:a['collection_name'] for a in get('/aliases')['aliases']}
        instance=get('/telemetry?details_level=0')['id']
        return dict(scope=f'qdrant/{instance}',source='telemetry + aliases',aliases=aliases)
    raise ValueError('No adapter for '+kind)


SESSION = re.compile(r"""\{\{\s*(?:\$json|\$\(['"][^'"]+['"]\)\.(?:item|first\(\))\.json)\.sessionId\s*\}\}""")
LITERAL = re.compile(r'[A-Za-z0-9_:\-./]+')


FIELD = re.compile(r"""(?:\$json|\$\(['"]([^'"]+)['"]\)\.(?:item|first\(\))\.json)\.([A-Za-z_]\w*)""")
STRING = re.compile(r"""['"]([a-zA-Z0-9_:\-./]*)['"]""")


def normalized_expression(expression, flow, node, visited):
    """Follow only literal concatenation and direct assignments. No dynamic code execution."""
    parts=[]
    for term in expression.split('+'):
        term=term.strip()
        literal=STRING.fullmatch(term)
        if literal:
            parts.append(literal.group(1))
            continue
        ref=FIELD.fullmatch(term)
        if not ref:
            return None
        origin,field=ref.groups()
        if not origin:
            upstream=[name for name,links in flow['connections'].items()
                      if any(edge['node']==node['name'] for branch in links.get('main',[])
                             for edge in branch or [])]
            if len(upstream)!=1:
                return None
            origin=upstream[0]
        if (origin,field) in visited:
            return None
        parent=next((n for n in flow['nodes'] if n['name']==origin),None)
        if not parent:
            return None
        if parent['type'].endswith('.chatTrigger') and field=='sessionId':
            parts.append('{session}')
            continue
        if parent['type']=='n8n-nodes-base.redis' and parent['parameters'].get('operation')=='push':
            # Redis push passes its original input through unchanged.
            resolved=normalized_expression('$json.'+field,flow,parent,visited|{(origin,field)})
            if not resolved:
                return None
            parts.append(resolved)
            continue
        if not parent['type'].endswith('.set'):
            return None
        config=parent['parameters'].get('assignments',{}).get('assignments',[])
        values=[a['value'] for a in config if a['name']==field]
        if len(values)!=1:
            return None
        resolved=normalize(values[0],flow,parent,visited|{(origin,field)})
        if not resolved:
            return None
        parts.append(resolved)
    return ''.join(parts)


def normalize(value, flow=None, node=None, visited=frozenset()):
    if not isinstance(value,str) or not value:
        return None
    if value.startswith('='):
        value=value[1:]
        if flow is not None:
            def replace(match):
                part=normalized_expression(match[1],flow,node,visited)
                return part if part is not None else '?'
            value=re.sub(r'\{\{([^{}]+)\}\}',replace,value)
        else:
            value=SESSION.sub('{session}',value)
    if LITERAL.fullmatch(value.replace('{session}','s')):
        return value
    return None


def refs(flow, inventory):
    for node in flow['nodes']:
        if node.get('disabled'):
            continue
        p=node['parameters']
        kind=node['type'].split('.')[-1]
        if kind not in ('memoryRedisChat','redis','redisTool','memoryPostgresChat',
                        'vectorStoreQdrant','postgres','postgresTool'):
            continue
        adapter=('redis' if kind in ('memoryRedisChat','redis','redisTool') else
                 'qdrantApi' if kind=='vectorStoreQdrant' else 'postgres')
        cred=node.get('credentials',{}).get(adapter,{})
        cid=cred.get('id') if isinstance(cred,dict) else None
        info=inventory.get(cid)
        row=dict(node=node['name'],kind=kind,credential=cid)
        if not info:
            yield dict(row,unknown='Missing live binding')
            continue
        row['scope']=info['scope']
        op=p.get('operation')
        if kind in ('memoryPostgresChat','memoryRedisChat'):
            custom=p.get('sessionIdType')=='customKey' or (node['typeVersion']<1.2 and bool(p.get('sessionKey')))
            raw_sk=p.get('sessionKey')
            selector=normalize(raw_sk,flow,node) if custom else '{session}'
            if not custom and node['typeVersion']>=(1.4 if adapter=='postgres' else 1.6):
                # A name suffix is not a workflow-specific namespace. Avoid guessing escaping.
                selector=selector+'__'+node['name'] if re.fullmatch(r'[a-zA-Z0-9_]+',node['name']) else None
            if adapter=='postgres':
                table=p.get('tableName') or 'n8n_chat_histories'
                if not re.fullmatch(r'(?:[A-Za-z_]\w*\.)?[A-Za-z_]\w*',table):
                    yield dict(row,unknown='Unresolved table')
                    continue
                table=table.lower()
                table=table if '.' in table else info['schema']+'.'+table
                # Even when sessionKey is a dynamic expression (e.g. Telegram from.id, Slack thread_ts,
                # WhatsApp payload.from), Original & Copy STILL share the physical PostgreSQL table!
                if not selector:
                    raw_canon=re.sub(r'\s+','',str(raw_sk or ''))
                    yield dict(row,selector=table,session=f'{{expr:{raw_canon}}}',
                               session_dynamic=True,raw_session_expression=str(raw_sk or ''),
                               access='memory',field='tableName')
                else:
                    yield dict(row,selector=table,session=selector,access='memory',field='tableName')
            else:
                if not selector:
                    raw_s=str(raw_sk or '').strip()
                    if raw_s.startswith('='):
                        raw_canon=re.sub(r'\s+','',raw_s)
                        yield dict(row,selector=f'expr:{raw_canon}',session_dynamic=True,
                                   raw_session_expression=raw_s,access='memory',field='sessionKey')
                    else:
                        yield dict(row,unknown='Unresolved session expression')
                    continue
                yield dict(row,selector=selector,access='memory',field='sessionKey')
        elif kind in ('redis','redisTool'):
            field='list' if op in ('pop','push') else 'key'
            selector=normalize(p.get(field),flow,node)
            if not selector or op not in ('get','set','incr','pop','push'):
                yield dict(row,unknown='Unsupported Redis operation or key')
            else:
                yield dict(row,selector=selector,access='read' if op=='get' else 'write',field=field)
        elif kind=='vectorStoreQdrant':
            location=p.get('qdrantCollection',{})
            raw=location.get('value') if isinstance(location,dict) else location
            mode=p.get('mode') or 'retrieve'
            if not isinstance(raw,str) or not re.fullmatch('[a-zA-Z0-9_.-]+',raw) or mode not in (
                    'insert','retrieve-as-tool','load','retrieve'):
                yield dict(row,unknown='Unresolved collection or mode')
                continue
            yield dict(row,selector=info['aliases'].get(raw,raw),logical=raw,
                       access='write' if mode=='insert' else 'read',field='qdrantCollection')
        else:
            # Dynamic statements are not parsed or silently rewritten.
            yield dict(row,access='query',selector='(SQL)',field=None)


def inspect(pair, inventory, public_tables=()):
    groups=defaultdict(lambda:{'A':[],'B':[]})
    unknown=[]
    for side,flow in pair.items():
        for r in refs(flow,inventory):
            if 'unknown' in r:
                unknown.append(dict(r,side=side))
            else:
                groups[(r['scope'],r['selector'])][side].append(r)
    shared=[]
    distinct=[]
    for (scope,key),sides in groups.items():
        if not all(sides.values()):
            continue
        uses=sides['A']+sides['B']
        actions={r['access'] for r in uses}
        if actions=={'query'}:
            def allowed(info):
                return (info['default_read_only'] and all(not w and (not read or name in public_tables)
                        for name,read,w in info['tables']))
            decision='retain-approved-reporting' if all(allowed(inventory[u['credential']]) for u in uses) else 'review'
        elif scope.startswith('pg/') and actions=={'memory'} and not any(
                overlap(a['session'],b['session']) for a in sides['A'] for b in sides['B']):
            distinct.append(dict(scope=scope,key=key,decision='distinct-session-partitions',**sides))
            continue
        elif 'memory' in actions:
            decision='split-memory'
        elif 'write' in actions:
            decision='split-state'
        else:
            decision='review'
        shared.append(dict(scope=scope,key=key,decision=decision,**sides))
    return dict(shared=shared,unknown=unknown,distinct=distinct)


def overlap(a,b):
    """Only rule out collisions for provably distinct literals, prefixes or suffixes."""
    if not a or not b:
        return True
    if a.startswith('{expr:') or b.startswith('{expr:') or a.startswith('expr:') or b.startswith('expr:'):
        # Dynamic expressions cannot be proven disjoint statically; stay conservative.
        return True
    if '{session}' not in a:
        return re.fullmatch(re.escape(b).replace(r'\{session\}', '.+'),a) is not None
    if '{session}' not in b:
        return overlap(b,a)
    first,last=a.split('{session}')[0],a.split('{session}')[-1]
    other,end=b.split('{session}')[0],b.split('{session}')[-1]
    return (first.startswith(other) or other.startswith(first)) and (last.endswith(end) or end.endswith(last))


def rewrite(pair, report, suffix, sides=('B',)):
    """Build fresh destinations. Leave historical rows and keys untouched for reconciliation."""
    if not re.fullmatch('[a-z0-9_]{1,24}',suffix):
        raise ValueError('Invalid experiment namespace')
    if report['unknown'] or any(x['decision']=='review' for x in report['shared']):
        raise ValueError('Unresolved resource, inspect manually')
    fixed=deepcopy(pair)
    mappings=[]
    for side in sides:
        prefix='tg_'+suffix+'_'+side.lower()+'_'
        by_name={n['name']:n for n in fixed[side]['nodes']}
        for group in report['shared']:
            if not group['decision'].startswith('split-'):
                continue
            key=group['key']
            target=prefix+key
            if group['scope'].startswith('pg/'):
                schema,name=key.split('.')
                if len((prefix+name).encode())>63:
                    raise ValueError('Postgres identifier too long')
                target=schema+'.'+prefix+name
            for ref in group[side]:
                p=by_name[ref['node']]['parameters']
                field=ref['field']
                if field=='qdrantCollection':
                    p[field]=dict(__rl=True,mode='id',value=target)
                elif field=='tableName':
                    p[field]=target
                else:
                    old=p.get(field,'')
                    if field=='sessionKey':
                        if p.get('sessionIdType')!='customKey':
                            old='={{ $json.sessionId }}'
                        p['sessionIdType']='customKey'
                    p[field]='='+prefix+old[1:] if old.startswith('=') else prefix+old
            mappings.append(dict(side=side,scope=group['scope'],old=key,new=target))
    return fixed,mappings
