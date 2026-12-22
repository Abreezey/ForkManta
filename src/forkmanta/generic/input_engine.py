"""Generic n8n Business Input Schema Inference & Structured Event Generator (ForkManta v0.6.0).

Zero hardcoded workflow IDs and zero arbitrary code execution (`eval`/`exec` never used).
Safely parses n8n expressions (`$json.*`, `$('Node').item.json.*`, `$node['Node'].json.*`,
`$input.*`), `Set` / `Edit Fields` static assignments, and `IF` / `Switch` / `Filter` routing
conditions to:
  1. Identify the interactive business trigger and native envelope (`chat`, `webhook`, `event_flat`),
  2. Extract every downstream input field dependency + bidirectional `field_to_nodes` graph,
  3. Solve safe routing constraints along paths leading to the target AI Agent / stateful store,
  4. Synthesize compliant structured payloads for Original A & Copy B without modifying or
     bypassing original business conditions,
  5. Accept optional user sample JSON payloads and explicit parameter overrides cleanly.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any

# Safe regexes for n8n expression field extraction (NEVER eval!)
_MUSTACHE_RE = re.compile(r"\{\{([^{}]+)\}\}")

# Matches:
#   $json.a.b.c | $json?.a?.b | $json['a']['b']
#   $('Node').item.json.a.b | $('Node').first().json.a.b
#   $node["Node"].json["a"]["b"] | $item("0").$node["Node"].json["a"]["b"]
#   $input.item.json.a.b | $input.first().json.a.b
_NODE_REF_RE = re.compile(
    r"""(?:\$item\([^)]*\)\.)?"""
    r"""(?:\$\(\s*['"]([^'"]+)['"]\s*\)\.(?:item|first\(\)|last\(\))\.json"""
    r"""|\$node\[\s*['"]([^'"]+)['"]\s*\]\.json"""
    r"""|\$input\.(?:item|first\(\)|last\(\))\.json"""
    r"""|\$json)"""
    r"""((?:\??\.[A-Za-z_]\w*|\??\[\s*['"][^'"]+['"]\s*\]|\??\[\s*\d+\s*\])+)"""
)

_SEG_RE = re.compile(r"""\??\.([A-Za-z_]\w*)|\??\[\s*['"]([^'"]+)['"]\s*\]|\??\[\s*(\d+)\s*\]""")

_EVENT_FLAT_TRIGGERS = {
    "telegramTrigger",
    "slackTrigger",
    "whatsAppTrigger",
    "discordTrigger",
    "lineTrigger",
    "formTrigger",
    "gmailTrigger",
}

_MESSAGE_FIELD_HINTS = ("text", "chatinput", "body", "message", "prompt", "query", "content", "input")
_SESSION_FIELD_HINTS = ("sessionid", "session_id", "thread_ts", "chatid", "chat_id", "conversation_id", "from")
_USER_FIELD_HINTS = ("from", "user", "sender", "notifyname", "first_name", "username", "author")

_TRIGGER_PLATFORM_MAP = {
    "chatTrigger": ("chat", "chat", "n8n 内置聊天入口（Chat Trigger）"),
    "webhook": ("webhook", "webhook", "HTTP Webhook 业务入口"),
    "telegramTrigger": ("event_flat", "telegram", "Telegram Bot 消息事件入口"),
    "slackTrigger": ("event_flat", "slack", "Slack 消息与线程事件入口"),
    "whatsAppTrigger": ("event_flat", "whatsapp", "WhatsApp 消息事件入口"),
    "formTrigger": ("event_flat", "form", "Web 表单提交事件入口"),
    "discordTrigger": ("event_flat", "discord", "Discord 消息事件入口"),
    "manualTrigger": ("event_flat", "manual", "手动触发测试入口"),
}


def _short_type(node_type: str) -> str:
    return str(node_type or "").split(".")[-1]


def _parse_path_segments(tail: str) -> list[str]:
    segs: list[str] = []
    for m in _SEG_RE.finditer(tail):
        seg = m.group(1) or m.group(2) or m.group(3)
        if seg is not None:
            segs.append(seg)
    return segs


def _iter_strings(obj: Any, prefix: str = ""):
    if isinstance(obj, str):
        yield prefix, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            yield from _iter_strings(v, sub)
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            yield from _iter_strings(v, f"{prefix}[{idx}]")


def _build_main_graph(wf: dict[str, Any]) -> tuple[dict[str, list[tuple[str, int]]], dict[str, list[str]]]:
    """Return (fwd_with_branch_idx, rev_main_and_ai)."""
    fwd: dict[str, list[tuple[str, int]]] = {}
    rev: dict[str, list[str]] = {}
    conns = wf.get("connections") or {}
    for src, channels in conns.items():
        if not isinstance(channels, dict):
            continue
        for ch_name, groups in channels.items():
            if not isinstance(groups, list):
                continue
            for b_idx, grp in enumerate(groups):
                if not isinstance(grp, list):
                    continue
                for edge in grp:
                    if isinstance(edge, dict) and edge.get("node"):
                        dst = str(edge["node"])
                        if ch_name == "main":
                            fwd.setdefault(src, []).append((dst, b_idx))
                            rev.setdefault(dst, []).append(src)
                        else:
                            # Sub-node (memory/model/tool) -> agent
                            rev.setdefault(src, []).append(dst)
    return fwd, rev


def _reachable_main(start: str, fwd: dict[str, list[tuple[str, int]]]) -> set[str]:
    seen: set[str] = set()
    stack = [start]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for nxt, _ in fwd.get(cur, []):
            if nxt not in seen:
                stack.append(nxt)
    return seen


def _extract_set_constants(wf: dict[str, Any]) -> dict[tuple[str, str], Any]:
    """Read static string/number/bool assignments from Set / Edit Fields nodes (no eval)."""
    consts: dict[tuple[str, str], Any] = {}
    for n in (wf.get("nodes") or []):
        if n.get("disabled") or _short_type(n.get("type", "")) != "set":
            continue
        nm = str(n.get("name") or "")
        p = n.get("parameters") or {}
        # n8n v3 Set (`assignments.assignments`)
        for a in ((p.get("assignments") or {}).get("assignments") or []):
            if not isinstance(a, dict):
                continue
            fname = str(a.get("name") or "").strip()
            val = a.get("value")
            if fname and not (isinstance(val, str) and val.startswith("=")):
                consts[(nm, fname)] = val
        # Legacy n8n Set (`values.string` / `values.number` / `values.boolean`)
        vals = p.get("values") or {}
        if isinstance(vals, dict):
            for bucket in ("string", "number", "boolean"):
                for a in (vals.get(bucket) or []):
                    if isinstance(a, dict) and a.get("name"):
                        v = a.get("value")
                        if not (isinstance(v, str) and v.startswith("=")):
                            consts[(nm, str(a["name"]))] = v
    return consts


def _resolve_constant_expr(expr_val: Any, set_constants: dict[tuple[str, str], Any]) -> tuple[bool, Any]:
    """Resolve a literal or `$('SetNode').item.json.field` reference to a concrete value safely."""
    if not isinstance(expr_val, str):
        return True, expr_val
    s = expr_val.strip()
    if not s.startswith("="):
        return True, s
    inner = s[1:].strip()
    m = _MUSTACHE_RE.fullmatch(inner)
    if not m:
        # Plain string with embedded expression? Check if single literal
        if "{{" not in inner:
            return True, inner
        return False, None
    body = m.group(1).strip()
    # Direct quoted literal
    if (body.startswith("'") and body.endswith("'")) or (body.startswith('"') and body.endswith('"')):
        return True, body[1:-1]
    # Direct node reference to a Set constant
    rm = _NODE_REF_RE.fullmatch(body)
    if rm:
        ref_node = rm.group(1) or rm.group(2)
        segs = _parse_path_segments(rm.group(3))
        if ref_node and len(segs) == 1 and (ref_node, segs[0]) in set_constants:
            return True, set_constants[(ref_node, segs[0])]
        # Unqualified `$json.field` matching a unique Set constant name
        if not ref_node and len(segs) == 1:
            hits = [v for (_, fn), v in set_constants.items() if fn == segs[0]]
            if len(hits) == 1:
                return True, hits[0]
    return False, None


def _extract_input_path_from_expr(
    expr_val: Any,
    entry_name: str,
    set_constants: dict[tuple[str, str], Any],
) -> str | None:
    """If `expr_val` references an upstream event input field (not a Set constant), return its dot-path."""
    if not isinstance(expr_val, str):
        return None
    s = expr_val.strip()
    if not s.startswith("="):
        return None
    m = _MUSTACHE_RE.search(s)
    if not m:
        return None
    body = m.group(1).strip()
    rm = _NODE_REF_RE.search(body)
    if not rm:
        return None
    ref_node = rm.group(1) or rm.group(2)
    segs = _parse_path_segments(rm.group(3))
    if not segs:
        return None
    if ref_node and ref_node != entry_name:
        if len(segs) == 1 and (ref_node, segs[0]) in set_constants:
            return None
        # Could be an intermediate Set/passthrough node; ignore if referencing downstream output
        if segs[0] in ("output", "response", "text_reply"):
            return None
    if not ref_node and len(segs) == 1:
        if any(fn == segs[0] for (_, fn) in set_constants):
            return None
    return ".".join(segs)


def _set_nested(target: dict[str, Any], path: str, value: Any) -> None:
    parts = [p for p in path.split(".") if p]
    if not parts:
        return
    cur: Any = target
    for i, part in enumerate(parts[:-1]):
        nxt = parts[i + 1]
        if nxt.isdigit():
            if not isinstance(cur.get(part), list):
                cur[part] = []
            idx = int(nxt)
            while len(cur[part]) <= idx:
                cur[part].append({})
            cur = cur[part]
        elif part.isdigit():
            idx = int(part)
            while len(cur) <= idx:
                cur.append({})
            if not isinstance(cur[idx], dict):
                cur[idx] = {}
            cur = cur[idx]
        else:
            if not isinstance(cur.get(part), dict):
                cur[part] = {}
            cur = cur[part]
    last = parts[-1]
    if last.isdigit() and isinstance(cur, list):
        idx = int(last)
        while len(cur) <= idx:
            cur.append(None)
        cur[idx] = value
    elif isinstance(cur, dict):
        cur[last] = value


def _del_nested(target: dict[str, Any], path: str) -> None:
    parts = [p for p in path.split(".") if p]
    if not parts:
        return
    cur: Any = target
    for part in parts[:-1]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return
    if isinstance(cur, dict):
        cur.pop(parts[-1], None)


def _get_nested(target: dict[str, Any], path: str) -> Any:
    cur: Any = target
    for part in [p for p in path.split(".") if p]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _strip_envelope_prefix(path: str, envelope: str) -> str:
    """For native Webhook nodes, POST payload sits under `$json.body`, so strip leading `body.`."""
    if envelope == "webhook" and path.startswith("body."):
        return path[5:]
    return path


def _classify_field_role(
    path: str,
    node_usages: list[dict[str, Any]],
) -> str:
    pl = path.lower()
    last = pl.split(".")[-1]
    # Priority 1: explicit memory sessionKey beats everything else
    for u in node_usages:
        st = u.get("short_type") or ""
        pp = str(u.get("param_path") or "").lower()
        if st in ("memoryPostgresChat", "memoryRedisChat", "memoryBufferWindow") and "session" in pp:
            return "session"
    # Priority 2: explicit AI Agent / LLM prompt input beats routing checks
    for u in node_usages:
        st = u.get("short_type") or ""
        pp = str(u.get("param_path") or "").lower()
        if st in ("agent", "chainLlm") and (pp == "text" or pp.endswith(".text") or "prompt" in pp):
            if any(h in last for h in ("text", "body", "message", "chatinput", "prompt", "query", "input")):
                if "replyto" not in pl:
                    return "message"
    # Priority 3: routing condition fields
    for u in node_usages:
        if (u.get("short_type") or "") in ("if", "switch", "filter"):
            return "routing"
    # Priority 4: semantic naming conventions
    if last in ("chatinput", "text", "prompt", "query") or pl.endswith(("message.text", "payload.body", "payload.text")):
        if "replyto" not in pl:
            return "message"
    if any(h == last for h in ("sessionid", "session_id", "thread_ts", "chat_id", "chatid")) or pl.endswith(("from.id", "chat.id", "payload.from")):
        return "session"
    if any(h in pl for h in _USER_FIELD_HINTS):
        return "user"
    return "business"


def infer_workflow_input_schema(
    wf: dict[str, Any],
    *,
    primary_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze a workflow's trigger, expression dependencies, Set constants, and IF/Switch routing
    constraints to produce a complete, explainable input schema & field-to-node dependency graph."""
    nodes = wf.get("nodes") or []
    by_name = {str(n.get("name") or ""): n for n in nodes}
    fwd_main, _ = _build_main_graph(wf)

    if primary_entry is None:
        active = [n for n in nodes if not n.get("disabled") and _short_type(n.get("type", "")) != "stickyNote"]
        for ptype in ("chatTrigger", "webhook", "telegramTrigger", "slackTrigger", "whatsAppTrigger", "formTrigger", "manualTrigger"):
            hits = [n for n in active if _short_type(n.get("type", "")) == ptype]
            if hits:
                primary_entry = hits[0]
                break

    entry_name = str(primary_entry.get("name") or "") if primary_entry else ""
    entry_short = _short_type(primary_entry.get("type", "")) if primary_entry else "chatTrigger"
    envelope, platform, entry_label_zh = _TRIGGER_PLATFORM_MAP.get(
        entry_short,
        ("event_flat" if entry_short in _EVENT_FLAT_TRIGGERS else "webhook", entry_short, f"外部事件触发器 ({entry_short})"),
    )

    # Identify target business nodes (AI Agents / Chains / Stateful Memory / DB)
    target_business_nodes = {
        str(n.get("name"))
        for n in nodes
        if not n.get("disabled")
        and _short_type(n.get("type", "")) in ("agent", "chainLlm", "chainRetrievalQa", "memoryPostgresChat", "memoryRedisChat", "vectorStoreQdrant")
    }
    # Include sub-nodes attached to reachable agents
    reachable_main = _reachable_main(entry_name, fwd_main) if entry_name else {str(n.get("name")) for n in nodes}
    reachable_all = set(reachable_main)
    conns = wf.get("connections") or {}
    for src, channels in conns.items():
        if not isinstance(channels, dict):
            continue
        for ch_name, groups in channels.items():
            if ch_name == "main" or not isinstance(groups, list):
                continue
            for grp in groups:
                for edge in (grp or []):
                    if isinstance(edge, dict) and str(edge.get("node") or "") in reachable_main:
                        reachable_all.add(src)

    set_constants = _extract_set_constants(wf)

    # 1) Extract all field dependencies across reachable nodes
    field_usages: dict[str, list[dict[str, Any]]] = {}
    node_to_fields: dict[str, list[str]] = {}
    unresolved_expressions: list[dict[str, Any]] = []

    for n in nodes:
        nm = str(n.get("name") or "")
        st = _short_type(n.get("type", ""))
        if st == "stickyNote" or nm not in reachable_all:
            continue
        params = n.get("parameters") or {}
        for ppath, sval in _iter_strings(params):
            if "{{" not in sval:
                continue
            for m in _MUSTACHE_RE.finditer(sval):
                expr_body = m.group(1).strip()
                found_any = False
                for rm in _NODE_REF_RE.finditer(expr_body):
                    ref_node = rm.group(1) or rm.group(2)
                    segs = _parse_path_segments(rm.group(3))
                    if not segs:
                        continue
                    # Ignore downstream agent output refs (e.g., `$json.output`) and static Set constants
                    if segs[0] in ("output", "response") and st not in ("if", "switch", "filter"):
                        continue
                    if ref_node and ref_node != entry_name and len(segs) == 1 and (ref_node, segs[0]) in set_constants:
                        continue
                    if not ref_node and len(segs) == 1 and any(fn == segs[0] for (_, fn) in set_constants):
                        continue
                    # Ignore references to non-entry downstream HTTP/tool/agent nodes
                    if ref_node and ref_node != entry_name:
                        ref_n = by_name.get(ref_node)
                        if ref_n and _short_type(ref_n.get("type", "")) not in ("set", "webhook", "chatTrigger", "telegramTrigger", "slackTrigger", "whatsAppTrigger", "formTrigger"):
                            continue
                    found_any = True
                    raw_path = ".".join(segs)
                    # Skip headers/query metadata unless explicitly used in routing
                    if raw_path.startswith(("headers.", "params.", "query.")) and st not in ("if", "switch", "filter"):
                        continue
                    eff_path = _strip_envelope_prefix(raw_path, envelope)
                    if not eff_path or eff_path in ("headers", "params", "query", "body"):
                        continue
                    usage = dict(
                        node=nm,
                        short_type=st,
                        param_path=ppath,
                        raw_path=raw_path,
                        expression=sval[:180],
                    )
                    field_usages.setdefault(eff_path, []).append(usage)
                    if eff_path not in node_to_fields.setdefault(nm, []):
                        node_to_fields[nm].append(eff_path)
                if not found_any and any(tok in expr_body for tok in ("$json", "$node", "$(")):
                    if not any(benign in expr_body for benign in ("$now", "$today", "$fromAI", "$json.output", "$json.response")):
                        unresolved_expressions.append(
                            dict(node=nm, param_path=ppath, expression=sval[:160], reason="复杂表达式未能静态解析出具体输入字段路径")
                        )

    # 2) Extract safe routing constraints from IF / Filter / Switch nodes leading toward target business nodes
    routing_constraints: list[dict[str, Any]] = []
    unresolved_constraints: list[dict[str, Any]] = []
    pinned_values: dict[str, Any] = {}
    forbidden_fields: set[str] = set()
    required_fields: set[str] = set()

    for n in nodes:
        nm = str(n.get("name") or "")
        st = _short_type(n.get("type", ""))
        if nm not in reachable_main or st not in ("if", "filter", "switch"):
            continue
        branches = fwd_main.get(nm) or []
        true_targets = [dst for dst, bi in branches if bi == 0]
        false_targets = [dst for dst, bi in branches if bi == 1]
        true_reaches = any(bool(_reachable_main(t, fwd_main) & target_business_nodes) for t in true_targets)
        false_reaches = any(bool(_reachable_main(t, fwd_main) & target_business_nodes) for t in false_targets)
        if not true_reaches and not false_reaches:
            continue
        # Prefer TRUE branch if it reaches an Agent/DB (e.g., `Check If User` in 5749, `From the supervisor?` in 19100!)
        want_true = true_reaches
        p = n.get("parameters") or {}
        cond_block = p.get("conditions") or {}
        cond_list = cond_block.get("conditions") if isinstance(cond_block, dict) else []
        if not isinstance(cond_list, list):
            cond_list = []

        # Also check legacy v1 string/boolean conditions
        if not cond_list and isinstance(cond_block, dict):
            for legacy_t in ("string", "boolean", "number"):
                for lc in (cond_block.get(legacy_t) or []):
                    if isinstance(lc, dict):
                        cond_list.append(
                            dict(
                                leftValue=lc.get("value1"),
                                rightValue=lc.get("value2"),
                                operator=dict(operation=lc.get("operation") or "equals"),
                            )
                        )

        combinator = str(cond_block.get("combinator") or "and").lower() if isinstance(cond_block, dict) else "and"
        satisfied_or_branch = False
        for cond in cond_list:
            if not isinstance(cond, dict):
                continue
            if want_true and combinator == "or" and satisfied_or_branch:
                # For OR conditions (e.g. supervisor_1 OR supervisor_2), satisfying the first clause is sufficient!
                break
            op_obj = cond.get("operator") or {}
            op = str(op_obj.get("operation") or op_obj.get("name") or "equals").split(".")[-1]
            left_raw = cond.get("leftValue")
            right_raw = cond.get("rightValue")
            raw_field = _extract_input_path_from_expr(left_raw, entry_name, set_constants)
            if not raw_field:
                unresolved_constraints.append(
                    dict(node=nm, operation=op, left=str(left_raw)[:100], right=str(right_raw)[:100], reason="条件左侧无法映射至入口输入字段")
                )
                continue
            eff_field = _strip_envelope_prefix(raw_field, envelope)
            if not eff_field:
                continue
            r_ok, r_val = _resolve_constant_expr(right_raw, set_constants)

            if want_true:
                if op in ("notExists", "empty", "isEmpty"):
                    forbidden_fields.add(eff_field)
                    routing_constraints.append(
                        dict(node=nm, branch="true", field=eff_field, op=op, value=None, satisfied_by="omit_field", summary=f"字段 `{eff_field}` 必须不存在/为空（命中 {nm} 真分支）")
                    )
                    satisfied_or_branch = True
                elif op in ("exists", "notEmpty", "isNotEmpty"):
                    required_fields.add(eff_field)
                    routing_constraints.append(
                        dict(node=nm, branch="true", field=eff_field, op=op, value=None, satisfied_by="non_empty", summary=f"字段 `{eff_field}` 必须存在且非空（命中 {nm} 真分支）")
                    )
                    satisfied_or_branch = True
                elif op in ("equals", "equal"):
                    if r_ok and r_val is not None and r_val != "":
                        pinned_values.setdefault(eff_field, r_val)
                        required_fields.add(eff_field)
                        routing_constraints.append(
                            dict(node=nm, branch="true", field=eff_field, op=op, value=r_val, satisfied_by="exact_value", summary=f"字段 `{eff_field}` 需等于 `{r_val}`（命中 {nm} 真分支）")
                        )
                        satisfied_or_branch = True
                    else:
                        unresolved_constraints.append(
                            dict(node=nm, operation=op, field=eff_field, right=str(right_raw)[:100], reason=f"无法静态确定 `{eff_field}` 的期望等值")
                        )
                elif op in ("notEquals", "notEqual"):
                    routing_constraints.append(
                        dict(node=nm, branch="true", field=eff_field, op=op, value=r_val if r_ok else None, satisfied_by="avoid_value", summary=f"字段 `{eff_field}` 不可等于 `{r_val}`")
                    )
                elif op == "contains" and r_ok and r_val:
                    required_fields.add(eff_field)
                    routing_constraints.append(
                        dict(node=nm, branch="true", field=eff_field, op=op, value=r_val, satisfied_by="contains_value", summary=f"字段 `{eff_field}` 需包含 `{r_val}`")
                    )
            else:
                # Need FALSE branch to reach target
                if op in ("equals", "equal") and r_ok:
                    routing_constraints.append(
                        dict(node=nm, branch="false", field=eff_field, op=f"not_{op}", value=r_val, satisfied_by="avoid_value", summary=f"字段 `{eff_field}` 需避开 `{r_val}`（走 {nm} 假分支）")
                    )

    # 3) Build normalized field catalog with roles & defaults
    fields: list[dict[str, Any]] = []
    message_fields: list[str] = []
    session_fields: list[str] = []
    user_fields: list[str] = []

    all_paths = sorted(set(field_usages.keys()) | set(pinned_values.keys()) | required_fields)
    for path in all_paths:
        if path in forbidden_fields:
            # Record as explicitly omitted routing guard, not a populated field
            fields.append(
                dict(
                    path=path,
                    role="routing_forbidden",
                    required=False,
                    omitted=True,
                    pinned_value=None,
                    dependent_nodes=sorted({u["node"] for u in field_usages.get(path, [])}),
                    usages=field_usages.get(path, []),
                    label_zh=f"禁止出现字段 `{path}`（过滤机器人/噪声消息）",
                )
            )
            continue
        usages = field_usages.get(path, [])
        role = _classify_field_role(path, usages)
        if role == "message":
            message_fields.append(path)
        elif role == "session":
            session_fields.append(path)
        elif role == "user":
            user_fields.append(path)
        fields.append(
            dict(
                path=path,
                role=role,
                required=(path in required_fields or role in ("message", "session")),
                omitted=False,
                pinned_value=pinned_values.get(path),
                dependent_nodes=sorted({u["node"] for u in usages}),
                usages=usages,
                label_zh=_describe_field_zh(path, role, pinned_values.get(path)),
            )
        )

    # Ensure sensible fallback message/session fields if trigger is standard chat/telegram/slack/whatsapp
    if envelope == "chat":
        if "chatInput" not in message_fields:
            message_fields.insert(0, "chatInput")
        if "sessionId" not in session_fields:
            session_fields.insert(0, "sessionId")
    elif not message_fields:
        fallback_msg = (
            "message.text" if platform == "telegram"
            else "text" if platform == "slack"
            else "payload.body" if platform == "whatsapp"
            else "chatInput"
        )
        message_fields.append(fallback_msg)
    if not session_fields:
        fallback_sess = (
            "message.from.id" if platform == "telegram"
            else "thread_ts" if platform == "slack"
            else "payload.from" if platform == "whatsapp"
            else "sessionId"
        )
        session_fields.append(fallback_sess)

    primary_message_field = message_fields[0]
    primary_session_field = session_fields[0]
    session_pinned = primary_session_field in pinned_values

    schema = dict(
        schema="forkmanta.input_schema/v1",
        entry_node=entry_name,
        entry_type=str(primary_entry.get("type") or "") if primary_entry else "",
        entry_short_type=entry_short,
        entry_label_zh=entry_label_zh,
        envelope=envelope,
        platform=platform,
        primary_message_field=primary_message_field,
        primary_session_field=primary_session_field,
        session_pinned_by_routing=session_pinned,
        message_fields=message_fields,
        session_fields=session_fields,
        user_fields=user_fields,
        pinned_values=pinned_values,
        forbidden_fields=sorted(forbidden_fields),
        required_fields=sorted(required_fields),
        fields=fields,
        field_to_nodes={f["path"]: f["dependent_nodes"] for f in fields},
        node_to_fields=node_to_fields,
        routing_constraints=routing_constraints,
        unresolved_constraints=unresolved_constraints,
        unresolved_expressions=unresolved_expressions[:20],
        set_constants={f"{k[0]}.{k[1]}": v for k, v in set_constants.items()},
    )
    # Attach ready-to-preview sample payloads for Side A & Side B
    schema["sample_payload_a"] = build_structured_event_payload(
        schema,
        message="请记住我的订单编号是 Orchid6137，并原样复述确认。",
        session_id="tg_sess_1",
        side="A",
    )
    schema["sample_payload_b"] = build_structured_event_payload(
        schema,
        message="请记住我的订单编号是 Maple8452，并原样复述确认。",
        session_id="tg_sess_1",
        side="B",
    )
    return schema


def _describe_field_zh(path: str, role: str, pinned: Any) -> str:
    if pinned is not None:
        return f"路由限定字段 `{path}`（固定满足 `{pinned}`）"
    return {
        "message": f"业务消息内容 `{path}`",
        "session": f"会话/记忆归属键 `{path}`",
        "user": f"发送方用户身份 `{path}`",
        "routing": f"条件路由字段 `{path}`",
        "business": f"业务上下文字段 `{path}`",
    }.get(role, f"输入字段 `{path}`")


def _session_value_for_field(path: str, session_id: str, platform: str) -> Any:
    """Format `session_id` cleanly to match platform conventions (e.g. numeric Telegram ID, Slack ts)."""
    pl = path.lower()
    if platform == "telegram" or pl.endswith((".from.id", ".chat.id")):
        # Keep deterministic string/int ID that works safely with `+ '_lead_enrichment'`!
        if str(session_id).isdigit():
            return int(session_id)
        # Map symbolic session string deterministically to an integer ID so numeric Telegram expressions work
        h = sum((i + 1) * ord(ch) for i, ch in enumerate(str(session_id)))
        return 310000 + (h % 89000)
    if platform == "slack" or pl.endswith(("thread_ts", ".ts")) or pl == "ts":
        h = sum((i + 1) * ord(ch) for i, ch in enumerate(str(session_id)))
        return f"17100{10000 + (h % 89999)}.001"
    return str(session_id)


def build_structured_event_payload(
    input_schema: dict[str, Any],
    *,
    message: str,
    session_id: str,
    side: str = "A",
    user_payload_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a compliant HTTP POST JSON payload satisfying the inferred input schema & routing constraints.

    - Never bypasses original IF conditions; instead satisfies them truthfully.
    - Respects optional `user_payload_override` (e.g. sanitized real Webhook/Telegram/Slack sample)
      while injecting the current turn's `message` and `session_id` into the inferred target paths!
    """
    envelope = str(input_schema.get("envelope") or "chat")
    platform = str(input_schema.get("platform") or "chat")
    pinned = dict(input_schema.get("pinned_values") or {})
    forbidden = set(input_schema.get("forbidden_fields") or [])
    primary_msg = str(input_schema.get("primary_message_field") or "chatInput")
    primary_sess = str(input_schema.get("primary_session_field") or "sessionId")
    fields = list(input_schema.get("fields") or [])

    payload: dict[str, Any] = deepcopy(user_payload_override) if isinstance(user_payload_override, dict) else {}

    # 1) Platform structural baseline (only fills missing standard fields, never overwrites user sample!)
    if envelope == "chat":
        payload.setdefault("action", "sendMessage")
        payload["chatInput"] = message
        payload["sessionId"] = str(session_id)
    elif platform == "telegram":
        uid = _session_value_for_field("message.from.id", session_id, "telegram")
        payload.setdefault("update_id", 900001 if side == "A" else 900002)
        msg_obj = payload.setdefault("message", {})
        if isinstance(msg_obj, dict):
            msg_obj.setdefault("message_id", 1001 if side == "A" else 2001)
            msg_obj.setdefault("from", {})
            if isinstance(msg_obj["from"], dict):
                msg_obj["from"]["id"] = uid
                msg_obj["from"].setdefault("is_bot", False)
                msg_obj["from"].setdefault("first_name", f"User_{side}")
                msg_obj["from"].setdefault("username", f"tg_user_{side.lower()}")
            msg_obj.setdefault("chat", {})
            if isinstance(msg_obj["chat"], dict):
                msg_obj["chat"]["id"] = uid
                msg_obj["chat"].setdefault("type", "private")
                msg_obj["chat"].setdefault("first_name", f"User_{side}")
            msg_obj["text"] = message
    elif platform == "slack":
        ts_val = _session_value_for_field("thread_ts", session_id, "slack")
        payload.setdefault("type", "message")
        payload.setdefault("user", f"U_TEST_{side}")
        payload.setdefault("channel", "C_TG_SANDBOX")
        payload["ts"] = ts_val
        payload["thread_ts"] = ts_val
        payload["text"] = message
    elif platform == "whatsapp":
        # Support both WAHA webhook (`payload.*`) and Meta WhatsApp Cloud API structures
        if any(f.get("path", "").startswith("payload.") for f in fields):
            pl_obj = payload.setdefault("payload", {})
            if isinstance(pl_obj, dict):
                pl_obj["body"] = message
                pl_obj.setdefault("from", str(session_id))
                pl_obj.setdefault("fromMe", False)
                pl_obj.setdefault("id", f"wamid_{side}_{session_id}")
                pl_obj.setdefault("_data", {"notifyName": f"User {side}"})
                pl_obj.setdefault("replyTo", {"body": ""})
        else:
            payload.setdefault("from", str(session_id))
            payload["text"] = {"body": message}
    else:
        # Generic webhook / form
        payload.setdefault("sessionId", str(session_id))
        payload.setdefault("chatInput", message)
        payload.setdefault("text", message)

    # 2) Populate every inferred field cleanly (ensuring downstream expressions resolve!)
    for f in fields:
        path = str(f.get("path") or "")
        if not path or path in forbidden:
            continue
        role = str(f.get("role") or "business")
        if path in pinned:
            _set_nested(payload, path, pinned[path])
            continue
        if role == "message" or path == primary_msg:
            _set_nested(payload, path, message)
        elif role == "session" or path == primary_sess:
            _set_nested(payload, path, _session_value_for_field(path, session_id, platform))
        elif _get_nested(payload, path) is None:
            pl = path.lower()
            if pl.endswith(("notifyname", "first_name", "username", "name")):
                _set_nested(payload, path, f"User_{side}")
            elif pl.endswith(("channel", "channel_id")):
                _set_nested(payload, path, "C_TG_SANDBOX")
            elif pl.endswith(("ts", "thread_ts")):
                _set_nested(payload, path, _session_value_for_field(path, session_id, platform))
            elif pl.endswith(("chat.id", "from.id", "user.id", "userid")):
                _set_nested(payload, path, _session_value_for_field(path, session_id, platform))
            elif pl.endswith("replyto.body"):
                _set_nested(payload, path, "")
            elif f.get("required"):
                _set_nested(payload, path, f"tg_{side.lower()}_val")

    # 3) Always enforce pinned routing equality values LAST (so IF nodes always evaluate faithfully!)
    for path, val in pinned.items():
        if path not in forbidden:
            _set_nested(payload, path, val)

    # 4) Enforce explicitly forbidden fields (e.g., `bot_id` notExists in Slack 5749!)
    for fpath in forbidden:
        _del_nested(payload, fpath)

    return payload
