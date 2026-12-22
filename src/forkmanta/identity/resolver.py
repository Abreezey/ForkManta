"""Cross-platform business identity & storage-session resolver (ForkManta v0.7.0).

Zero arbitrary JavaScript/Python evaluation (`eval`/`exec` are NEVER called) and zero
hardcoded workflow IDs. Safely evaluates n8n node expressions (e.g.
`={{ $('On Message Received').item.json.thread_ts }}`,
`={{ $json.message.from.id + '_lead_enrichment' }}`,
`={{ $json.body.customerId + ':' + $json.body.conversationId }}`,
`={{ $('Set Fields').item.json.memoryKey }}`) against actual execution `runData` (or
recorded trigger payload) to bridge:
  Platform Identity (Slack/Telegram/WhatsApp/Webhook/Chat/Form)
    -> Workflow Expression & Node Output
      -> Concrete Storage Session Key / Redis Key / PG Table
        -> Physical DB Rows / Records.
"""
from __future__ import annotations

import re
from typing import Any


_EXPR_BLOCK_RE = re.compile(r"\{\{((?:[^{}]|\$\{[^{}]*\})+)\}\}")

# Safe token patterns inside an n8n expression body
_NODE_REF_RE = re.compile(
    r"""^\s*(?:\$\(\s*(['"])(?P<n1>[^'"]+)\1\s*\)\s*(?:\.\s*(?:item|first\(\)|last\(\)|all\(\)\[\d+\]))?\s*\.\s*json"""
    r"""|\$node\s*\[\s*(['"])(?P<n2>[^'"]+)\2\s*\]\s*\.\s*json"""
    r"""|\$input\s*\.\s*(?:item|first\(\)|last\(\))\s*\.\s*json"""
    r"""|\$json)(?P<rest>.*)$"""
)

_SEG_RE = re.compile(
    r"""^\s*(?:\.\s*([A-Za-z_][A-Za-z0-9_$-]*)|\[\s*(['"])([^'"]+)\2\s*\]|\[\s*(\d+)\s*\])"""
)

_METHOD_SUFFIX_RE = re.compile(r"^\s*\.\s*(toString|trim|toLowerCase|toUpperCase)\s*\(\s*\)\s*$")


def _lookup_path(root: Any, path_str: str) -> tuple[bool, Any, list[str]]:
    """Walk dot / bracket path segments safely inside a dict/list structure."""
    cur = root
    rest = path_str or ""
    segs: list[str] = []
    while rest:
        if _METHOD_SUFFIX_RE.match(rest):
            m = _METHOD_SUFFIX_RE.match(rest)
            meth = m.group(1) if m else ""
            if cur is None:
                return False, None, segs
            s = str(cur)
            if meth == "trim":
                cur = s.strip()
            elif meth == "toLowerCase":
                cur = s.lower()
            elif meth == "toUpperCase":
                cur = s.upper()
            else:
                cur = s
            rest = ""
            break
        m = _SEG_RE.match(rest)
        if not m:
            return False, None, segs
        rest = rest[m.end():]
        if m.group(1) is not None:
            key = m.group(1)
            segs.append(key)
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return False, None, segs
        elif m.group(3) is not None:
            key = m.group(3)
            segs.append(key)
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return False, None, segs
        elif m.group(4) is not None:
            idx = int(m.group(4))
            segs.append(f"[{idx}]")
            if isinstance(cur, list) and 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return False, None, segs
    return True, cur, segs


def _split_top_level(expr: str, operators: tuple[str, ...]) -> list[tuple[str, str]]:
    """Split expression on top-level operators outside quotes/brackets/parens.

    Returns list of `(op_before, segment_text)`.
    """
    parts: list[tuple[str, str]] = []
    buf: list[str] = []
    quote: str | None = None
    depth_p = 0
    depth_b = 0
    prev_op = ""
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(expr[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth_p += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth_p = max(0, depth_p - 1)
            buf.append(ch)
            i += 1
            continue
        if ch == "[":
            depth_b += 1
            buf.append(ch)
            i += 1
            continue
        if ch == "]":
            depth_b = max(0, depth_b - 1)
            buf.append(ch)
            i += 1
            continue
        if depth_p == 0 and depth_b == 0:
            matched_op = None
            for op in operators:
                if expr.startswith(op, i):
                    matched_op = op
                    break
            if matched_op is not None:
                parts.append((prev_op, "".join(buf).strip()))
                buf = []
                prev_op = matched_op
                i += len(matched_op)
                continue
        buf.append(ch)
        i += 1
    parts.append((prev_op, "".join(buf).strip()))
    return parts


def _eval_atom(
    atom: str,
    node_outputs: dict[str, dict[str, Any]],
    current_json: dict[str, Any],
    trigger_body: dict[str, Any] | None,
    refs_used: list[dict[str, Any]],
) -> tuple[bool, Any]:
    s = atom.strip()
    if not s:
        return False, None
    # Parenthesized sub-expression
    if s.startswith("(") and s.endswith(")"):
        return _eval_expr_body(s[1:-1], node_outputs, current_json, trigger_body, refs_used)
    # Quoted string literal
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return True, s[1:-1]
    # Template literal `...${...}...`
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        inner = s[1:-1]
        ok_all = True

        def _rep(m: re.Match[str]) -> str:
            nonlocal ok_all
            ok, val = _eval_expr_body(m.group(1), node_outputs, current_json, trigger_body, refs_used)
            if not ok or val is None:
                ok_all = False
                return ""
            return str(val)

        rendered = re.sub(r"\$\{([^{}]+)\}", _rep, inner)
        return (True, rendered) if ok_all else (False, None)
    # Numeric literal
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return True, int(s) if "." not in s else float(s)
    # Node / $json reference
    m = _NODE_REF_RE.match(s)
    if not m:
        return False, None
    ref_node = m.group("n1") or m.group("n2")
    rest = m.group("rest") or ""

    candidates: list[tuple[str, Any]] = []
    if ref_node:
        if ref_node in node_outputs and isinstance(node_outputs[ref_node], dict):
            candidates.append((ref_node, node_outputs[ref_node]))
        # Fallback for recorded checkpoints without full runData: try trigger_body / {"body": trigger_body}
        if isinstance(trigger_body, dict):
            candidates.append((f"{ref_node}(trigger_body)", trigger_body))
            candidates.append((f"{ref_node}(webhook_envelope)", {"body": trigger_body}))
    else:
        if isinstance(current_json, dict):
            candidates.append(("$json", current_json))
            if "body" in current_json and isinstance(current_json["body"], dict):
                candidates.append(("$json.body", current_json["body"]))
        if isinstance(trigger_body, dict):
            candidates.append(("trigger_body", trigger_body))
            candidates.append(("webhook_envelope", {"body": trigger_body}))

    for src_label, root_obj in candidates:
        ok, val, segs = _lookup_path(root_obj, rest)
        if ok and val is not None:
            refs_used.append(
                dict(
                    source_node=ref_node or src_label,
                    field_path=".".join(segs),
                    value=val,
                )
            )
            return True, val
    return False, None


def _eval_expr_body(
    body: str,
    node_outputs: dict[str, dict[str, Any]],
    current_json: dict[str, Any],
    trigger_body: dict[str, Any] | None,
    refs_used: list[dict[str, Any]],
) -> tuple[bool, Any]:
    # 1) Fallback operators: `??` or `||`
    fb_parts = _split_top_level(body, ("??", "||"))
    if len(fb_parts) > 1:
        for _, seg in fb_parts:
            ok, val = _eval_expr_body(seg, node_outputs, current_json, trigger_body, refs_used)
            if ok and val is not None and val != "":
                return True, val
        return False, None

    # 2) Concatenation / addition operator: `+`
    add_parts = _split_top_level(body, ("+",))
    if len(add_parts) > 1:
        vals: list[Any] = []
        for _, seg in add_parts:
            ok, val = _eval_atom(seg, node_outputs, current_json, trigger_body, refs_used)
            if not ok or val is None:
                return False, None
            vals.append(val)
        if all(isinstance(v, (int, float)) for v in vals):
            return True, sum(vals)
        return True, "".join(str(v) for v in vals)

    return _eval_atom(body, node_outputs, current_json, trigger_body, refs_used)


def evaluate_n8n_expression(
    raw_expr: Any,
    *,
    node_outputs: dict[str, dict[str, Any]] | None = None,
    current_json: dict[str, Any] | None = None,
    trigger_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Safely evaluate a literal or `=...{{ expr }}...` n8n parameter value without `eval`."""
    if raw_expr is None:
        return dict(ok=False, value=None, refs=[], reason="empty_expression")
    if not isinstance(raw_expr, str):
        return dict(ok=True, value=str(raw_expr), refs=[], reason="literal_non_string")
    text = raw_expr.strip()
    if not text:
        return dict(ok=False, value=None, refs=[], reason="empty_expression")
    if not text.startswith("="):
        return dict(ok=True, value=text, refs=[], reason="static_literal")

    template = text[1:]
    n_out = node_outputs or {}
    c_json = current_json or {}
    refs: list[dict[str, Any]] = []

    blocks = list(_EXPR_BLOCK_RE.finditer(template))
    if not blocks:
        return dict(ok=True, value=template, refs=[], reason="static_equals_literal")

    out_parts: list[str] = []
    cursor = 0
    for m in blocks:
        out_parts.append(template[cursor:m.start()])
        ok, val = _eval_expr_body(m.group(1), n_out, c_json, trigger_body, refs)
        if not ok or val is None:
            return dict(
                ok=False,
                value=None,
                refs=refs,
                reason=f"unresolved_expression_block:{m.group(1).strip()[:80]}",
            )
        out_parts.append(str(val))
        cursor = m.end()
    out_parts.append(template[cursor:])
    rendered = "".join(out_parts)
    if not rendered:
        return dict(ok=False, value=None, refs=refs, reason="evaluated_empty_string")
    return dict(ok=True, value=rendered, refs=refs, reason="evaluated_ok")


def extract_platform_identity(
    trigger_kind: str | None,
    trigger_body: Any,
    flow: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized multi-layer platform identity (user, channel, thread, message, logical session)."""
    body = trigger_body if isinstance(trigger_body, dict) else {}
    # Unwrap webhook `{body: {...}}` if nested
    inner = body.get("body") if (isinstance(body.get("body"), dict) and "headers" in body) else body
    if not isinstance(inner, dict):
        inner = {}

    # Detect platform from workflow trigger node types first, then payload shape
    platform = "custom"
    orig_trigger_node = None
    orig_trigger_type = None
    if isinstance(flow, dict):
        for n in flow.get("nodes") or []:
            nt = str(n.get("type") or "")
            st = nt.split(".")[-1]
            if st in ("slackTrigger", "telegramTrigger", "whatsAppTrigger", "chatTrigger", "webhook", "formTrigger"):
                orig_trigger_node = str(n.get("name") or "")
                orig_trigger_type = nt
                if st == "slackTrigger":
                    platform = "slack"
                elif st == "telegramTrigger":
                    platform = "telegram"
                elif st == "whatsAppTrigger":
                    platform = "whatsapp"
                elif st == "chatTrigger":
                    platform = "chat"
                elif st == "formTrigger":
                    platform = "form"
                elif st == "webhook":
                    platform = "webhook"
                if st != "webhook" or orig_trigger_node != "__tg_event_ingress":
                    break

    # Refine platform from actual runtime payload envelope (critical when trigger was adapted in sandbox!)
    if "thread_ts" in inner or ("channel" in inner and "user" in inner and "ts" in inner):
        platform = "slack"
    elif isinstance(inner.get("message"), dict) and ("chat" in inner["message"] or "from" in inner["message"]):
        platform = "telegram"
    elif isinstance(inner.get("payload"), dict) and ("from" in inner["payload"] or "_data" in inner["payload"]):
        platform = "whatsapp"
    elif isinstance(inner.get("entry"), list) or "whatsapp" in str(orig_trigger_type or "").lower():
        platform = "whatsapp"
    elif "chatInput" in inner and "sessionId" in inner:
        platform = "chat"
    elif trigger_kind == "chatTrigger":
        platform = "chat"

    user_id = None
    channel_id = None
    thread_id = None
    message_id = None
    logical_session = inner.get("sessionId") or inner.get("session_id") or inner.get("conversationId")
    business_message = None

    if platform == "slack":
        user_id = inner.get("user")
        channel_id = inner.get("channel")
        thread_id = inner.get("thread_ts") or inner.get("ts")
        message_id = inner.get("ts") or inner.get("client_msg_id")
        business_message = inner.get("text")
    elif platform == "telegram":
        msg = inner.get("message") if isinstance(inner.get("message"), dict) else {}
        frm = msg.get("from") if isinstance(msg.get("from"), dict) else {}
        cht = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        user_id = frm.get("id")
        channel_id = cht.get("id")
        thread_id = msg.get("message_thread_id") or cht.get("id")
        message_id = msg.get("message_id")
        business_message = msg.get("text") or msg.get("caption")
    elif platform == "whatsapp":
        pl = inner.get("payload") if isinstance(inner.get("payload"), dict) else inner
        user_id = pl.get("from") or pl.get("sender")
        channel_id = pl.get("chatId") or pl.get("from")
        thread_id = pl.get("conversation") or pl.get("from")
        message_id = pl.get("id") or pl.get("messageId")
        business_message = pl.get("body") or pl.get("text")
    elif platform == "chat":
        user_id = inner.get("userId") or inner.get("user")
        logical_session = inner.get("sessionId") or logical_session
        business_message = inner.get("chatInput") or inner.get("text") or inner.get("message")
    else:
        user_id = inner.get("userId") or inner.get("user_id") or inner.get("customerId") or inner.get("from") or inner.get("user")
        channel_id = inner.get("channelId") or inner.get("channel")
        thread_id = inner.get("threadId") or inner.get("thread_ts") or inner.get("conversationId")
        message_id = inner.get("messageId") or inner.get("message_id") or inner.get("id")
        business_message = inner.get("message") or inner.get("text") or inner.get("chatInput") or inner.get("query") or inner.get("prompt")

    def _s(v: Any) -> str | None:
        return str(v) if v is not None and str(v) != "" else None

    return dict(
        platform=platform,
        trigger_node=orig_trigger_node,
        trigger_type=orig_trigger_type,
        user_id=_s(user_id),
        channel_id=_s(channel_id),
        thread_id=_s(thread_id),
        message_id=_s(message_id),
        logical_session=_s(logical_session),
        business_message=_s(business_message),
    )


def _build_node_outputs_from_rundata(run_data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Extract first main JSON output per node from native n8n SQLite `runData`."""
    outputs: dict[str, dict[str, Any]] = {}
    if not isinstance(run_data, dict):
        return outputs
    for nname, runs in run_data.items():
        if not isinstance(runs, list) or not runs:
            continue
        for r in runs:
            if not isinstance(r, dict):
                continue
            data = r.get("data") or {}
            branches = data.get("main") if isinstance(data, dict) else None
            if isinstance(branches, list):
                found = None
                for br in branches:
                    if isinstance(br, list) and br and isinstance(br[0], dict) and isinstance(br[0].get("json"), dict):
                        found = br[0]["json"]
                        break
                if found is not None:
                    outputs[str(nname)] = found
                    break
    return outputs


def _upstream_input_for_node(
    node_name: str,
    flow: dict[str, Any] | None,
    node_outputs: dict[str, dict[str, Any]],
    fallback_json: dict[str, Any],
) -> dict[str, Any]:
    """Find the concrete `$json` input visible to a node (or parent Agent for AI sub-nodes)."""
    if not isinstance(flow, dict):
        return fallback_json
    conns = flow.get("connections") or {}
    # If `node_name` is an AI sub-node (ai_memory / ai_tool), its `$json` comes from the Agent's main upstream!
    target = node_name
    for src, by_type in conns.items():
        if not isinstance(by_type, dict):
            continue
        if src == node_name:
            for ctype, branches in by_type.items():
                if ctype != "main" and isinstance(branches, list):
                    for br in branches:
                        for edge in (br or []):
                            if isinstance(edge, dict) and edge.get("node"):
                                target = str(edge["node"])
                                break
    # Find main predecessor of `target`
    for src, by_type in conns.items():
        if not isinstance(by_type, dict):
            continue
        for br in (by_type.get("main") or []):
            for edge in (br or []):
                if isinstance(edge, dict) and str(edge.get("node") or "") == target:
                    if src in node_outputs:
                        return node_outputs[src]
    # Fallback: prefer first non-ingress trigger/set output if present
    for k, v in node_outputs.items():
        if k != "__tg_event_ingress" and isinstance(v, dict):
            return v
    return fallback_json


def resolve_execution_identities(
    *,
    flow: dict[str, Any] | None,
    run_data: dict[str, Any] | None,
    trigger: dict[str, Any] | None,
    side: str | None = None,
    workflow_id: str | None = None,
    exec_id: int | None = None,
) -> dict[str, Any]:
    """Resolve full multi-layer identity bundle & concrete storage session keys for one n8n execution."""
    trig = trigger if isinstance(trigger, dict) else {}
    trig_body = trig.get("body") if isinstance(trig.get("body"), dict) else {}
    node_outputs = _build_node_outputs_from_rundata(run_data)
    plat_id = extract_platform_identity(trig.get("kind"), trig_body, flow)

    # Best flat JSON representation of incoming business event
    fallback_json: dict[str, Any] = {}
    if isinstance(trig_body, dict):
        fallback_json = dict(trig_body)
        if isinstance(trig_body.get("body"), dict) and "headers" in trig_body:
            fallback_json = dict(trig_body["body"])

    storage_bindings: list[dict[str, Any]] = []
    resolved_sessions: list[str] = []
    session_by_table: dict[str, str] = {}
    session_by_node: dict[str, str] = {}

    for node in (flow or {}).get("nodes") or []:
        if node.get("disabled"):
            continue
        nname = str(node.get("name") or "")
        ntype = str(node.get("type") or "")
        kind = ntype.split(".")[-1]
        p = node.get("parameters") or {}

        if kind in ("memoryPostgresChat", "memoryRedisChat", "memoryBufferWindow"):
            store = "postgres" if kind == "memoryPostgresChat" else ("redis" if kind == "memoryRedisChat" else "memory")
            custom = p.get("sessionIdType") == "customKey" or (node.get("typeVersion", 0) < 1.2 and bool(p.get("sessionKey")))
            raw_expr = p.get("sessionKey") if custom else "={{ $json.sessionId }}"
            cur_in = _upstream_input_for_node(nname, flow, node_outputs, fallback_json)
            ev = evaluate_n8n_expression(
                raw_expr,
                node_outputs=node_outputs,
                current_json=cur_in,
                trigger_body=trig_body,
            )
            res_key = ev["value"] if ev["ok"] else None
            method = "expression_evaluated_against_rundata" if (ev["ok"] and node_outputs) else (
                "expression_evaluated_against_trigger_payload" if ev["ok"] else "unresolved"
            )
            tier = "direct_runtime_evidence" if (ev["ok"] and node_outputs) else (
                "deterministic_field_mapping" if ev["ok"] else "unverified"
            )
            # If default `sessionId` failed because it's a chatTrigger, check trigger.session_id
            if not res_key and not custom and trig.get("session_id"):
                res_key = str(trig["session_id"])
                method = "direct_trigger_session_id"
                tier = "direct_runtime_evidence"

            table_or_prefix = None
            if kind == "memoryPostgresChat":
                tbl = str(p.get("tableName") or "n8n_chat_histories").lower()
                table_or_prefix = tbl if "." in tbl else f"public.{tbl}"
            elif kind == "memoryRedisChat":
                table_or_prefix = str(raw_expr or "{session}")

            binding = dict(
                node=nname,
                kind=kind,
                store=store,
                table_or_prefix=table_or_prefix,
                expression=str(raw_expr or ""),
                resolved_session_key=res_key,
                resolution_method=method,
                evidence_tier=tier,
                refs=ev.get("refs") or [],
                unresolved_reason=None if res_key else ev.get("reason"),
            )
            storage_bindings.append(binding)
            if res_key:
                session_by_node[nname] = res_key
                if table_or_prefix:
                    session_by_table[table_or_prefix] = res_key
                if res_key not in resolved_sessions:
                    resolved_sessions.append(res_key)

    # Primary session key: prefer concrete resolved memory storage key, else trigger session_id
    primary_session = (
        resolved_sessions[0]
        if resolved_sessions
        else (str(trig["session_id"]) if trig.get("session_id") is not None else plat_id.get("logical_session"))
    )

    return dict(
        schema="forkmanta.identity/v1",
        workflow_id=workflow_id,
        side=side,
        exec_id=exec_id,
        platform=plat_id["platform"],
        platform_identity=plat_id,
        primary_session_key=primary_session,
        resolved_storage_sessions=resolved_sessions,
        session_by_table=session_by_table,
        session_by_node=session_by_node,
        storage_bindings=storage_bindings,
    )


def resolve_identity_from_trace_and_flow(
    trace: dict[str, Any],
    flow: dict[str, Any] | None,
) -> dict[str, Any]:
    """Resolve (or backfill) multi-layer identity bundle for an already-extracted ExecutionTrace.

    Works seamlessly on BOTH new v0.7.0 traces (which already contain `identity`) AND
    previously recorded v0.6.0 checkpoints (e.g. Codex `v06-9438/20261221-114305/slack9438`)
    without modifying any historical file on disk!
    """
    existing = trace.get("identity")
    if isinstance(existing, dict) and existing.get("resolved_storage_sessions"):
        return existing
    return resolve_execution_identities(
        flow=flow,
        run_data=None,
        trigger=trace.get("trigger"),
        side=trace.get("side"),
        workflow_id=trace.get("workflow_id"),
        exec_id=trace.get("id"),
    )
