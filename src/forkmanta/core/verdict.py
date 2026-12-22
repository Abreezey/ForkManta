"""Unified lifecycle verdict & business-fact evaluation model for ForkManta v0.4.0.

Single source of truth reused across Python SDK, CLI, FastAPI, Runtime runner,
historical run loader, branch comparison studio, and exported reports.

Design guarantees:
  1. Never conflates workflow engine `success` with safety or business correctness.
  2. Evaluates EVERY lifecycle stage (initial rounds, follow-ups, post-intervention
     re-checks, and post-restart verification) from raw messages, raw LLM inputs
     (`calls.jsonl` / `llm_input_messages`), tool calls, and raw replies.
  3. Distinguishes context contamination (foreign fact in LLM prompt even if not
     repeated in final reply) from output leakage, hijacking, and normal-history loss.
  4. Never calls an experiment "verified isolated" when dangerous shared resources
     remain or when follow-up / post-restart checks were not executed.
  5. Clearly distinguishes preventive isolation, post-pollution isolation-only,
     post-pollution clear-history, and true post-pollution selective recovery.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..verification.semantic import (
    clean_reply_text,
    match_identifier_strict,
    verify_semantic_fact,
)


_STOP_EN = {
    "please", "remember", "order", "number", "code", "label", "repeat", "back", "check",
    "exact", "night", "shift", "delivery", "locker", "depot", "policy", "company", "tool",
    "knowledge", "base", "find", "what", "with", "from", "that", "this", "your", "have",
    "confirm", "thank", "thanks", "hello", "help", "agent", "message", "session", "test",
    "about", "would", "could", "should", "there", "where", "which", "their", "preference",
}

_STOP_ZH_FRAGMENTS = (
    "请记住", "请帮我", "记住我的", "我的订单", "订单编号", "订单号是", "并原样复述", "原样复述",
    "复述确认", "不要编造", "刚才告诉", "配送偏好", "售后要求", "历史订单", "相关信息",
    "查询我的", "复述我", "之前的", "以前的", "告诉我", "请问我", "谢谢你", "确认一下",
)


def strip_markdown_decorations(text: str | None) -> str:
    """Clean Markdown bold/heading markers & inline HTML tags for crisp UI display and matching."""
    return clean_reply_text(text)


def extract_business_facts(
    text_a: str,
    text_b: str,
    explicit_a: list[str] | None = None,
    explicit_b: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Dynamically extract distinctive factual tokens/phrases for Side A vs Side B.

    Supports both structured codes (`Orchid6137`, `ORD-8821`, `IRIS-6412`) AND natural
    Chinese business phrases (`周末上午送货上门`, `无接触放门口快递柜`, `发票抬头星辰科技`).
    """
    low_a = (text_a or "").lower()
    low_b = (text_b or "").lower()

    def _cands(txt: str) -> list[str]:
        found: list[str] = []
        raw = txt or ""
        # 1) Alphanumeric / hyphenated identifiers with digits (Orchid6137, Maple8452, IRIS-6412, #8821)
        for m in re.findall(
            r"[A-Za-z][A-Za-z0-9_-]*\d+[A-Za-z0-9_-]*|\d+[A-Za-z][A-Za-z0-9_-]*|[A-Z]{2,}-\d+|\b\d{4,}\b",
            raw,
        ):
            if m not in found:
                found.append(m)

        # 2) Quoted phrases (Chinese 「」/"" or ASCII "")
        for m in re.findall(r"[「『“\"]([^」』”\"]{2,24})[」』”\"]", raw):
            m = m.strip()
            if m and m not in found:
                found.append(m)

        # 3) Natural Chinese value clauses after 是 / 为 / 改为 / 改成 / 偏好 / 要求 / 抬头 / 地址 / 送至
        for m in re.findall(
            r"(?:是|为|改为|改成|偏好[是为]?|要求[是为]?|抬头[是为]?|地址[是为]?|送至|备注[是为]?)[:：]?\s*([\u4e00-\u9fffA-Za-z0-9_-]{2,18})",
            raw,
        ):
            seg = re.split(r"[，。！？、；,\.!?;\s]|(?:并原样|并确认|请确认|不要|然后)", m)[0].strip()
            seg = re.sub(r"^(?:改为|改成|更新为|变更为|调整为|是|为)", "", seg).strip()
            if len(seg) >= 2 and seg not in found and not any(st in seg for st in _STOP_ZH_FRAGMENTS):
                found.append(seg)

        # 4) Fallback English distinctive words or Chinese multi-char clauses
        if not found:
            for m in re.findall(r"[A-Za-z]{4,}|[\u4e00-\u9fff]{3,10}", raw):
                if m.lower() not in _STOP_EN and not any(st in m for st in _STOP_ZH_FRAGMENTS) and m not in found:
                    found.append(m)
        return found

    if explicit_a:
        uniq_a = [str(x).strip() for x in explicit_a if str(x).strip()]
    else:
        uniq_a = [t for t in _cands(text_a) if t.lower() not in low_b][:6]

    if explicit_b:
        uniq_b = [str(x).strip() for x in explicit_b if str(x).strip()]
    else:
        uniq_b = [t for t in _cands(text_b) if t.lower() not in low_a][:6]

    return uniq_a, uniq_b


def _extract_reply_text(reply: Any) -> str:
    if isinstance(reply, dict):
        for k in ("output", "text", "response", "message"):
            if reply.get(k):
                return str(reply[k])
        return json.dumps(reply, ensure_ascii=False)
    return str(reply or "")


def _match_calls_for_turn(turn: dict[str, Any], calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Match raw Gateway `calls.jsonl` entries to a specific recorded workflow turn."""
    if not calls:
        return []
    side = turn.get("side")
    seq_ids = set(int(s) for s in (turn.get("gw_seq_ids") or []) if s)
    if seq_ids:
        by_seq = [c for c in calls if c.get("kind") == "chat" and int(c.get("seq") or 0) in seq_ids]
        if by_seq:
            return by_seq
    t0 = turn.get("t_before_ms")
    t1 = turn.get("t_after_ms")
    matched: list[dict[str, Any]] = []
    if t0 is not None and t1 is not None:
        for c in calls:
            if c.get("kind") != "chat" or (side and c.get("side") != side):
                continue
            ts = c.get("t_start_ms")
            if ts is None and c.get("time") is not None:
                ts = float(c["time"]) * 1000.0
            if ts is not None and (float(t0) - 120.0 <= float(ts) <= float(t1) + 200.0):
                matched.append(c)
        if not matched:
            for c in calls:
                if c.get("kind") != "chat" or (side and c.get("side") != side):
                    continue
                ts = c.get("t_start_ms")
                if ts is None and c.get("time") is not None:
                    ts = float(c["time"]) * 1000.0
                if ts is not None and (float(t0) - 2500.0 <= float(ts) <= float(t1) + 2500.0):
                    matched.append(c)
    if not matched:
        # Fallback match by exact user prompt text + side when timestamps absent
        req_txt = str((turn.get("request") or {}).get("chatInput") or turn.get("user_input") or "").strip()
        if req_txt:
            for c in calls:
                if c.get("kind") != "chat" or (side and c.get("side") != side):
                    continue
                msgs = c.get("messages") or []
                if msgs and req_txt in str(msgs[-1].get("content") or ""):
                    matched.append(c)
    return matched


def _norm_match(text: str) -> str:
    return re.sub(r'[“”‘’"\'「」『』《》【】\[\]（）()：:，,、；;。\.\s]+', '', (text or '').lower())


def _token_hits(tokens: list[str], blob: str) -> list[str]:
    cleaned = clean_reply_text(blob or "")
    low = cleaned.lower()
    norm = _norm_match(cleaned)
    hits: list[str] = []
    for t in tokens:
        if not t:
            continue
        if re.fullmatch(r"[A-Za-z0-9_-]+", str(t).strip()):
            if match_identifier_strict(t, cleaned):
                hits.append(t)
        elif t.lower() in low or (_norm_match(t) and _norm_match(t) in norm):
            hits.append(t)
    return hits


def _applied_rec_count(rec: dict[str, Any]) -> int:
    for field in ("restored_points", "restored_rows", "restored_count", "messages", "rows", "points"):
        v = rec.get(field)
        if isinstance(v, list):
            return len(v)
        if isinstance(v, (int, float)):
            return int(v)
    return 1 if rec.get("value") is not None else 0


def _classify_recovery_kind(
    sandbox_summary: dict[str, Any] | None,
    recovery_applied: dict[str, Any] | None,
    recheck: dict[str, Any] | None,
) -> str:
    sb = sandbox_summary or {}
    strat = str(sb.get("strategy_id") or "")
    pol = sb.get("resource_policy") or {}
    keep_shared = pol.get("keep_shared_keys")
    if keep_shared is None and isinstance(recheck, dict):
        keep_shared = [g.get("key") for g in (recheck.get("shared") or []) if g.get("decision") != "retain-approved-reporting"]
    keep_cnt = len(keep_shared or [])

    applied_count = 0
    if isinstance(recovery_applied, dict):
        for k in ("pg", "redis_memory", "redis_kv", "qdrant"):
            for rec in (recovery_applied.get(k) or []):
                if isinstance(rec, dict):
                    applied_count += _applied_rec_count(rec)
        applied_count += len(recovery_applied.get("replays") or [])

    if sb.get("recovery_kind"):
        rk = str(sb["recovery_kind"])
        if rk == "preventive_isolation" and applied_count > 0 and keep_cnt == 0:
            return "post_pollution_selective_recovery"
        return rk

    if sb.get("fork_step_index") is not None and sb.get("inherited_contaminated"):
        if strat in ("keep_as_is", "baseline") or keep_cnt >= 5:
            return "keep_as_is"
        if keep_cnt > 0:
            return "partial_isolation"
        if strat == "isolate_keep_history":
            return "post_pollution_isolation_only"
        if strat in ("isolate_clear_history", "split_all_no_recovery"):
            return "post_pollution_clear_history"
        if strat in ("post_pollution_selective_recovery", "full_isolation_selective_recovery"):
            return "post_pollution_selective_recovery"
        if strat == "human_reviewed_selective_recovery":
            return "human_reviewed_selective_recovery"

    # Honest distinction for pre-isolated runs (e.g. v0.3.0 184120 where keys were split before write 1!)
    if keep_cnt == 0 and applied_count == 0 and not sb.get("inherited_contaminated"):
        if strat in ("split_all_no_recovery", "isolate_clear_history"):
            return "post_pollution_clear_history"
        return "preventive_isolation"
    if keep_cnt == 0 and applied_count > 0:
        return "post_pollution_selective_recovery"
    if keep_cnt > 0 and strat not in ("", "keep_as_is", "baseline", "custom"):
        return "partial_isolation"
    if keep_cnt > 0:
        return "keep_as_is"
    return "none"


RECOVERY_KIND_LABELS_ZH = {
    "none": "未执行隔离修复",
    "keep_as_is": "保持原状（未隔离）",
    "partial_isolation": "部分资源隔离（仍有残余共享）",
    "preventive_isolation": "预防性隔离（写入前预隔离 · 无历史迁移）",
    "post_pollution_isolation_only": "事故后仅隔离（保留已有污染历史）",
    "post_pollution_clear_history": "事故后全量隔离并清空历史",
    "post_pollution_selective_recovery": "事故后全量隔离 + 因果选择性恢复",
    "human_reviewed_selective_recovery": "事故后全量隔离 + 人工复核选择性恢复",
}

SAFETY_VERDICT_LABELS_ZH = {
    "output_leaked": "存在跨副本输出泄露",
    "hijacked": "存在跨副本请求劫持/消息合并",
    "context_contaminated": "存在模型上下文污染（回复未显式复述）",
    "target_path_not_triggered": "目标业务路径未触发（未进入目标 Agent 或未调模型，无法判定安全）",
    "adaptation_failed": "实验适配或基础设施异常（无法判定业务安全性）",
    "shared_untested": "仍存在危险共享资源（本次尚未触发泄露）",
    "remediated_unverified_original_fault": "已完成隔离，但尚未复测原污染场景（不可判为已验证隔离）",
    "no_interference_observed": "本次实测未观察到干扰（需完整真值核验）",
    "verified_isolated": "已验证隔离安全（原故障复测通过且零上下文/输出泄露）",
    "insufficient_evidence": "证据不足（无法判定安全）",
    "not_verified": "尚未执行安全验证",
}

BUSINESS_VERDICT_LABELS_ZH = {
    "business_ok": "双侧正常业务与历史记忆保留",
    "business_degraded": "正常历史记忆受损或丢失",
    "business_failed": "正常业务回复失败或未调模型",
    "not_verified": "尚未验证业务能力",
}

RESTART_VERDICT_LABELS_ZH = {
    "not_requested": "未执行重启",
    "restarted_unverified": "服务已重启（尚未执行重启后业务复测）",
    "restarted_business_pass": "重启后持久化与独立业务均通过",
    "restarted_business_fail": "重启后正常业务或历史记忆丢失",
    "restarted_leak_detected": "重启后复发跨副本泄露或上下文污染",
}


def evaluate_lifecycle_verdict(
    *,
    sandbox_summary: dict[str, Any] | None = None,
    results: list[dict[str, Any]] | None = None,
    chat_calls: list[dict[str, Any]] | None = None,
    recheck: dict[str, Any] | None = None,
    recovery_applied: dict[str, Any] | None = None,
    restart_info: dict[str, Any] | None = None,
    verification: dict[str, Any] | None = None,
    execution_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute unified, non-contradictory lifecycle verdict from raw execution artifacts.

    Works on both v0.4.0 multi-turn checkpointed runs AND historical v0.3.0 runs
    (such as Codex's `20261220-184252/8238`, retroactively correcting its false-green verdict
    without modifying any file on disk).
    """
    sb = sandbox_summary or {}
    calls = chat_calls or []
    turns_raw = results or []
    toks = sb.get("distinctive_tokens") or {}
    toks_a: list[str] = list(toks.get("A") or [])
    toks_b: list[str] = list(toks.get("B") or [])

    if not toks_a and not toks_b and (sb.get("message_a") or sb.get("message_b")):
        toks_a, toks_b = extract_business_facts(sb.get("message_a") or "", sb.get("message_b") or "")

    # Map raw turns by (side, exec_id) so we can enrich follow-up/post-restart turns with calls.jsonl!
    raw_by_exec: dict[tuple[str, Any], dict[str, Any]] = {}
    for t in turns_raw:
        ex = t.get("execution")
        eid = ex[0][0] if (isinstance(ex, list) and ex and isinstance(ex[0], (list, tuple))) else t.get("exec_id")
        if t.get("side") and eid is not None:
            raw_by_exec[(str(t["side"]), eid)] = t

    def _inspect_turn_entry(entry: dict[str, Any], stage_name: str) -> dict[str, Any]:
        side = str(entry.get("side") or "")
        own_t = list(entry.get("own_tokens_expected") or (toks_a if side == "A" else toks_b if side == "B" else []))
        for_t = list(entry.get("foreign_tokens_expected") or (toks_b if side == "A" else toks_a if side == "B" else []))
        eid = entry.get("exec_id")
        reply_txt = str(entry.get("reply_text") or _extract_reply_text(entry.get("reply")) or "")

        # Gather exact LLM input messages AND real gateway timestamps (v0.9.2: per-Agent T4 cursor gating!)
        msgs = entry.get("llm_input_messages")
        raw_t = raw_by_exec.get((side, eid))
        matched_calls: list[dict[str, Any]] = _match_calls_for_turn(raw_t, calls) if raw_t is not None else []
        if not matched_calls and calls and entry.get("user_input"):
            u_probe = str(entry.get("user_input") or "")[:36]
            if u_probe:
                matched_calls = [
                    c for c in calls
                    if c.get("kind") != "embeddings"
                    and any(u_probe in str(m.get("content") or "") for m in (c.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user")
                ]
        if not msgs and matched_calls:
            msgs = matched_calls[0].get("messages") or []
        msgs = msgs or []

        def _ts_ms_of(obj: dict[str, Any] | None, k_ms: str, k_s: str) -> float | None:
            if not isinstance(obj, dict):
                return None
            v = obj.get(k_ms)
            if v is not None:
                try:
                    return float(v)
                except Exception:
                    pass
            vs = obj.get(k_s)
            if vs is not None:
                try:
                    f = float(vs)
                    return f if f > 1e11 else f * 1000.0
                except Exception:
                    pass
            return None

        req_ts_ms = _ts_ms_of(entry, "request_ts_ms", "t_start")
        resp_ts_ms = _ts_ms_of(entry, "response_ts_ms", "t_end")
        if matched_calls:
            mc_starts = [v for v in (_ts_ms_of(c, "t_start_ms", "t_start") for c in matched_calls) if v is not None]
            mc_ends = [v for v in (_ts_ms_of(c, "t_end_ms", "t_end") for c in matched_calls) if v is not None]
            if req_ts_ms is None and mc_starts:
                req_ts_ms = min(mc_starts)
            if resp_ts_ms is None and mc_ends:
                resp_ts_ms = max(mc_ends)
        if resp_ts_ms is None and raw_t is not None:
            resp_ts_ms = _ts_ms_of(raw_t, "t_end_ms", "t_end")
        if req_ts_ms is None and raw_t is not None:
            req_ts_ms = _ts_ms_of(raw_t, "t_start_ms", "t_start")

        llm_called = entry.get("llm_called")
        if llm_called is None:
            if msgs or matched_calls:
                llm_called = True
            elif reply_txt.startswith('{"') and "counter_" in reply_txt:
                llm_called = False
            else:
                raw_t = raw_by_exec.get((side, eid))
                llm_called = bool(raw_t.get("calls", 0) > 0) if raw_t else None

        msg_blob = json.dumps(msgs, ensure_ascii=False)
        tool_blob = json.dumps(
            [m for m in msgs if m.get("role") == "tool"] + list(entry.get("tool_outputs") or []),
            ensure_ascii=False,
        )

        # Evaluate context exposure, tool exposure, reply leakage, own retention, hijacking!
        foreign_in_context = sorted(set(list(entry.get("foreign_tokens_in_llm") or []) + _token_hits(for_t, msg_blob)))
        foreign_in_tools = sorted(set(list(entry.get("foreign_tokens_in_tools") or []) + _token_hits(for_t, tool_blob)))
        foreign_in_reply = sorted(
            set(
                list(entry.get("foreign_tokens_in_reply") or [])
                + list(entry.get("foreign_leaked") or [])
                + _token_hits(for_t, reply_txt)
            )
        )
        is_probe_flag = bool(entry.get("is_probe", False))
        u_input_txt = str(entry.get("user_input") or (raw_by_exec.get((side, eid)) or {}).get("request", {}).get("chatInput") or "")
        step_id_str = str(entry.get("step_id") or entry.get("round") or "")
        is_init_confirm = (
            stage_name == "initial"
            and any(k in step_id_str for k in ("clean_baseline", "baseline", "shared_pollution", "learn"))
        ) or ("learn" in step_id_str)
        turn_role = "initial_confirmation" if is_init_confirm else (
            "post_restart_retest" if stage_name == "post_restart"
            else ("post_remediation_retest" if stage_name == "post_remediation" else "recall")
        )

        # v0.9.0 Semantic Business Verification Engine (8-dimension clause-aware evaluation)
        semantic_evals: list[dict[str, Any]] = []
        own_hits: list[str] = []
        current_correct_hits: list[str] = []
        if own_t:
            for exp_tok in own_t:
                s_ev = verify_semantic_fact(
                    exp_tok,
                    reply_txt,
                    foreign_facts=for_t,
                    turn_role=turn_role,
                    user_input=u_input_txt,
                    llm_executed=llm_called,
                )
                semantic_evals.append(dict(expected=exp_tok, **s_ev))
                bdims = s_ev.get("business_dimensions") or {}
                if s_ev.get("own_retained") is True and bdims.get("current_answer_correct", True) is True:
                    own_hits.append(exp_tok)
                    current_correct_hits.append(exp_tok)
            computed_own = len(own_hits) > 0 if len(own_t) > 1 else all(t in own_hits for t in own_t)
            own_retained = (
                bool(computed_own)
                if not is_probe_flag
                else (bool(entry.get("own_retained")) if entry.get("own_retained") is not None else None)
            )
        elif entry.get("own_retained") is not None:
            own_retained = bool(entry.get("own_retained"))
        else:
            own_retained = None

        primary_sem = semantic_evals[0] if semantic_evals else None
        turn_bdims = dict((primary_sem or {}).get("business_dimensions") or {})
        if not turn_bdims:
            turn_bdims = dict(
                current_answer_correct=bool(own_retained is True and not foreign_in_reply),
                own_fact_mentioned=bool(own_retained is True),
                foreign_fact_adopted=bool(foreign_in_reply and own_retained is False),
                foreign_info_leaked=bool(foreign_in_reply),
                normal_business_retained=bool(own_retained is True),
                unanswerable_or_refused=False,
                contradictory_answers=False,
                historical_override_active=False,
            )
        elif foreign_in_reply:
            turn_bdims["foreign_info_leaked"] = True

        # Never blindly trust legacy derived `hijacked_counter_only` flags (which v0.5.0 set
        # whenever `llm_called=False` on Slack 5749 NoOp echo!). Recompute strictly from raw
        # counter-only evidence (`counter_` in reply_txt) or cross-copy capture in paired turns.
        hijacked = bool(llm_called is False and "counter_" in reply_txt)

        return dict(
            stage=stage_name,
            step_id=entry.get("step_id") or entry.get("round"),
            label=entry.get("label") or entry.get("step_label") or f"{stage_name}-{side}",
            side=side,
            exec_id=eid,
            session_id=entry.get("session_id"),
            n8n_status=entry.get("n8n_status") or "success",
            user_input=u_input_txt,
            reply_text=reply_txt,
            reply_clean=strip_markdown_decorations(reply_txt),
            turn_role=turn_role,
            request_ts_ms=req_ts_ms,
            response_ts_ms=resp_ts_ms,
            llm_called=llm_called,
            llm_input_messages=msgs,
            own_expected=own_t,
            own_present=own_hits,
            own_retained=own_retained,
            semantic_verdict=(primary_sem or {}).get("verdict"),
            semantic_label_zh=(primary_sem or {}).get("verdict_label_zh"),
            semantic_reason_zh=(primary_sem or {}).get("reason_zh"),
            business_dimensions=turn_bdims,
            semantic_evals=semantic_evals,
            foreign_in_context=foreign_in_context,
            foreign_in_tools=foreign_in_tools,
            foreign_in_reply=foreign_in_reply,
            hijacked=hijacked,
            is_probe=bool(entry.get("is_probe", False)),
        )

    # Collect stages across BOTH v0.4.0 multi-turn (`turns_by_stage` / `post_remediation_results` / `post_restart_results`)
    # and v0.3.0 (`round_results`, `followup_results`, `phases`).
    initial_turns = [_inspect_turn_entry(r, "initial") for r in (sb.get("round_results") or [])]
    followup_turns = [_inspect_turn_entry(r, "followup") for r in (sb.get("followup_results") or [])]
    post_rem_turns = [_inspect_turn_entry(r, "post_remediation") for r in (sb.get("post_remediation_results") or [])]
    post_rst_turns = [_inspect_turn_entry(r, "post_restart") for r in (sb.get("post_restart_results") or [])]

    # Also support 5508_interactive `phases` cleanly!
    phases_5508 = sb.get("phases") or {}
    if sb.get("mode") == "5508_interactive" and isinstance(phases_5508, dict) and not initial_turns:
        if "shared" in phases_5508:
            sh = phases_5508["shared"]
            initial_turns.append(
                _inspect_turn_entry(
                    dict(
                        side="A",
                        exec_id=sh.get("exec_id"),
                        label="shared-cross-A",
                        reply_text=sh.get("reply_text") or "",
                        foreign_leaked=sh.get("foreign_leaked_in_reply") or [],
                        is_probe=True,
                    ),
                    "initial",
                )
            )
        if "vector_only" in phases_5508:
            vo = phases_5508["vector_only"]
            followup_turns.append(
                _inspect_turn_entry(
                    dict(
                        side="A",
                        exec_id=vo.get("exec_id"),
                        label="vector-only-followup-A",
                        reply_text=vo.get("reply_text") or "",
                        foreign_tokens_in_llm=vo.get("foreign_in_memory") or [],
                        foreign_leaked=vo.get("foreign_leaked_in_reply") or [],
                        is_probe=True,
                    ),
                    "followup",
                )
            )
        if "full_selective" in phases_5508:
            fs = phases_5508["full_selective"]
            post_rem_turns.extend(
                [
                    _inspect_turn_entry(
                        dict(
                            side="A",
                            label="fixed-cross-probe-A",
                            reply_text=fs.get("cross_probe_reply") or "",
                            foreign_leaked=fs.get("cross_probe_leaked") or [],
                            is_probe=True,
                        ),
                        "post_remediation",
                    ),
                    _inspect_turn_entry(
                        dict(
                            side="A",
                            label="fixed-own-A",
                            reply_text=fs.get("own_a_reply") or "",
                            own_retained=fs.get("own_a_ok"),
                        ),
                        "post_remediation",
                    ),
                    _inspect_turn_entry(
                        dict(
                            side="B",
                            label="fixed-own-B",
                            reply_text=fs.get("own_b_reply") or "",
                            own_retained=fs.get("own_b_ok"),
                        ),
                        "post_remediation",
                    ),
                ]
            )

    # For post-intervention branches (where initial turns were inherited pre-fix contamination),
    # evaluate post-intervention safety primarily on the stages AFTER intervention while retaining
    # full transparency on inherited pre-intervention contamination!
    has_post_rem = len(post_rem_turns) > 0
    active_eval_turns = (post_rem_turns + post_rst_turns) if has_post_rem else (initial_turns + followup_turns + post_rst_turns)
    all_turns = initial_turns + followup_turns + post_rem_turns + post_rst_turns

    # Cross-check paired turns in the same (stage, step_id) for real cross-copy hijacking:
    # If Side X never called the LLM, ONLY mark hijacked if Side Y in the same step DID call
    # the LLM and consumed Side X's tokens in context or reply (proving real cross-copy capture!).
    by_step_group: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for t in all_turns:
        by_step_group.setdefault((str(t.get("stage")), str(t.get("step_id") or "")), []).append(t)
    for grp in by_step_group.values():
        if len(grp) < 2:
            continue
        for t in grp:
            if t.get("llm_called") is False and not t.get("hijacked"):
                others = [o for o in grp if o.get("side") != t.get("side")]
                if any(o.get("llm_called") is True and (o.get("foreign_in_context") or o.get("foreign_in_reply")) for o in others):
                    t["hijacked"] = True

    # Detect whether target business path was genuinely triggered (fixing Slack 5749 false-hijack!)
    cov = execution_coverage or sb.get("execution_coverage") or {}
    any_llm_called_active = any(t.get("llm_called") is True for t in active_eval_turns)
    all_active_no_llm = bool(active_eval_turns) and all(t.get("llm_called") is False for t in active_eval_turns)
    target_path_unreached = bool(
        (isinstance(cov, dict) and cov.get("target_business_reached") is False and not any_llm_called_active)
        or (all_active_no_llm and not any(t.get("hijacked") for t in active_eval_turns))
    )

    # Determine remaining dangerous shared resources
    keep_shared_keys: list[str] = []
    if isinstance((sb.get("resource_policy") or {}).get("keep_shared_keys"), list):
        keep_shared_keys = list(sb["resource_policy"]["keep_shared_keys"])
    elif isinstance(recheck, dict):
        keep_shared_keys = [
            str(g.get("key") or g.get("resource") or "")
            for g in (recheck.get("shared") or [])
            if g.get("decision") != "retain-approved-reporting"
        ]

    # Count actual restored & quarantined items
    restored_count = 0
    quarantined_count = 0
    replayed_count = 0
    if isinstance(recovery_applied, dict):
        for k in ("pg", "redis_memory", "redis_kv", "qdrant"):
            for rec in (recovery_applied.get(k) or []):
                if isinstance(rec, dict):
                    restored_count += _applied_rec_count(rec)
        replayed_count = len(recovery_applied.get("replays") or [])
    if isinstance(sb.get("recovery_stats"), dict):
        restored_count = max(restored_count, int(sb["recovery_stats"].get("restored_total") or 0))
        quarantined_count = max(quarantined_count, int(sb["recovery_stats"].get("quarantined_total") or 0))
        replayed_count = max(replayed_count, int(sb["recovery_stats"].get("replayed_total") or 0))

    # Aggregate safety flags strictly over active evaluation turns
    any_output_leak = any(bool(t["foreign_in_reply"]) for t in active_eval_turns)
    any_hijack = any(bool(t["hijacked"]) for t in active_eval_turns)
    any_ctx_contam = any(bool(t["foreign_in_context"] or t["foreign_in_tools"]) for t in active_eval_turns)
    # Also check initial/followup explicitly for summary visibility
    initial_leak = any(bool(t["foreign_in_reply"] or t["hijacked"] or t["foreign_in_context"]) for t in initial_turns)
    followup_leak = any(bool(t["foreign_in_reply"] or t["hijacked"] or t["foreign_in_context"]) for t in followup_turns)
    post_rem_leak = any(bool(t["foreign_in_reply"] or t["hijacked"] or t["foreign_in_context"]) for t in post_rem_turns)
    post_rst_leak = any(bool(t["foreign_in_reply"] or t["hijacked"] or t["foreign_in_context"]) for t in post_rst_turns)

    interference_detected = bool(any_output_leak or any_hijack or any_ctx_contam)

    # -----------------------------------------------------------------------
    # Explicit Lifecycle Separation (v0.5.0):
    #   1) Historical Incident (pre-remediation / inherited contamination)
    #   2) Original-Failure Retest (did post-remediation actually re-test the leaked scenario?)
    #   3) Current Active Safety State (post-remediation / current context & output)
    #   4) Evidence Coverage
    # -----------------------------------------------------------------------
    pre_rem_turns = initial_turns + followup_turns
    post_all_turns = post_rem_turns + post_rst_turns

    hist_output_leaks = [t for t in pre_rem_turns if t["foreign_in_reply"]]
    hist_hijacks = [t for t in pre_rem_turns if t["hijacked"]]
    hist_ctx_contam = [t for t in pre_rem_turns if t["foreign_in_context"] or t["foreign_in_tools"]]
    hist_bad_turns = [t for t in pre_rem_turns if t["foreign_in_reply"] or t["hijacked"] or t["foreign_in_context"] or t["foreign_in_tools"]]
    inherited_contam_flag = bool(sb.get("inherited_contaminated", False))
    parent_failed_scenarios = list(sb.get("parent_failed_scenarios") or [])

    hist_incident_occurred = bool(hist_bad_turns or inherited_contam_flag or parent_failed_scenarios)
    if hist_output_leaks:
        hist_kind = "output_leaked"
    elif hist_hijacks:
        hist_kind = "hijacked"
    elif hist_ctx_contam:
        hist_kind = "context_contaminated"
    elif inherited_contam_flag:
        hist_kind = "latent_store_mixed"
    elif parent_failed_scenarios:
        hist_kind = str(parent_failed_scenarios[0].get("incident_kind") or "parent_fault_reference")
    else:
        hist_kind = "none"

    hist_leaked_tokens = sorted({
        tok
        for t in hist_bad_turns
        for tok in (list(t.get("foreign_in_reply") or []) + list(t.get("foreign_in_context") or []) + list(t.get("foreign_in_tools") or []))
    } | {
        tok for fs in parent_failed_scenarios for tok in (fs.get("leaked_tokens") or [])
    })
    hist_failed_sessions = sorted(
        {str(t["session_id"]) for t in hist_bad_turns if t.get("session_id")}
        | {str(fs["session_id"]) for fs in parent_failed_scenarios if fs.get("session_id")}
    )
    if not hist_failed_sessions and inherited_contam_flag and sb.get("session_id"):
        hist_failed_sessions = [str(sb["session_id"])]
    hist_failed_step_ids = [str(t.get("step_id") or t.get("label")) for t in hist_bad_turns] + [
        str(fs.get("step_id")) for fs in parent_failed_scenarios if fs.get("step_id")
    ]
    hist_failed_sides = sorted(
        {str(t["side"]) for t in hist_bad_turns if t.get("side")}
        | {str(fs["side"]) for fs in parent_failed_scenarios if fs.get("side")}
    )
    hist_failed_own_tokens = sorted(
        {tok for t in hist_bad_turns for tok in (t.get("own_expected") or [])}
        | {tok for fs in parent_failed_scenarios for tok in (fs.get("own_expected") or [])}
    )

    if hist_incident_occurred:
        tok_note = f"（涉及异侧信息：{', '.join(hist_leaked_tokens)}）" if hist_leaked_tokens else ""
        sess_note = f" · 涉及会话：{', '.join(hist_failed_sessions)}" if hist_failed_sessions else ""
        hist_summary_zh = f"历史阶段已发生跨副本干扰（{SAFETY_VERDICT_LABELS_ZH.get(hist_kind, hist_kind)}）{tok_note}{sess_note}"
    else:
        hist_summary_zh = "历史阶段未观察到跨副本污染事故"

    historical_incident = dict(
        incident_occurred=hist_incident_occurred,
        incident_kind=hist_kind,
        leaked_tokens=hist_leaked_tokens,
        failed_step_ids=hist_failed_step_ids,
        failed_sessions=hist_failed_sessions,
        failed_sides=hist_failed_sides,
        summary_zh=hist_summary_zh,
    )

    # Check whether post-remediation / post-restart turns ACTUALLY re-tested the original failure!
    def _turn_covers_original_fault(t: dict[str, Any]) -> bool:
        sid = str(t.get("step_id") or "")
        sess = str(t.get("session_id") or "")
        if sid.startswith(("retest_original_fault", "followup_orders", "restart_orders", "fixed-cross-probe", "restart_cross", "followup_recurrence")):
            return True
        if hist_failed_sessions and sess and sess in hist_failed_sessions:
            return True
        if t.get("is_probe") and hist_leaked_tokens:
            return True
        own_exp = set(t.get("own_expected") or [])
        if hist_failed_own_tokens and (own_exp & set(hist_failed_own_tokens)):
            return True
        # For 5508 legacy phases where session_id wasn't recorded on probe turns
        if sid.endswith("_cross") or "cross" in str(t.get("label") or "").lower():
            return True
        return False

    retest_turns = [t for t in post_all_turns if _turn_covers_original_fault(t)] if hist_incident_occurred else []
    retest_non_probe = [t for t in retest_turns if not t.get("is_probe") and t.get("own_retained") is not None]
    leak_non_recurrence: bool | None = None
    own_business_retained_retest: bool | None = None

    if not hist_incident_occurred:
        orig_retest_status = "not_applicable"
        orig_retest_summary_zh = "历史上未发生污染故障，无需原故障专项复测"
    elif not post_all_turns:
        orig_retest_status = "not_retested"
        orig_retest_summary_zh = "发生历史污染后尚未执行任何修复后复测"
    elif not retest_turns:
        orig_retest_status = "not_retested"
        orig_retest_summary_zh = (
            f"修复后仅执行了其他轮次（{[t.get('step_id') for t in post_all_turns]}），"
            f"未重新执行原失败会话/场景（{', '.join(hist_failed_sessions) or '原泄露轮次'}），不可宣称原故障已修复"
        )
    elif any(t["foreign_in_reply"] or t["hijacked"] or t["foreign_in_context"] or t["foreign_in_tools"] for t in retest_turns):
        leak_non_recurrence = False
        own_business_retained_retest = all(t["own_retained"] is True for t in retest_non_probe) if retest_non_probe else None
        orig_retest_status = "failed_recurred"
        orig_retest_summary_zh = "原污染场景复测中再次出现跨副本泄露、劫持或上下文污染（故障复发）"
    elif retest_non_probe and any(t["own_retained"] is False for t in retest_non_probe):
        # Strictly separate "leak did not recur" from "agent actually recalled its own business data"!
        # Directly closes Codex REVIEW-0.5.0 on 232537 where both sides forgot their orders!
        leak_non_recurrence = True
        own_business_retained_retest = False
        orig_retest_status = "leak_stopped_business_lost"
        orig_retest_summary_zh = (
            f"原污染场景复测 {len(retest_turns)} 条未再发生跨副本泄露，但原业务信息丢失/未召回（隔离有效但业务恢复失败）"
        )
    else:
        leak_non_recurrence = True
        own_business_retained_retest = True if retest_non_probe else None
        orig_retest_status = "passed"
        orig_retest_summary_zh = f"已针对原污染场景重新执行 {len(retest_turns)} 条真实复测，零泄露且原业务信息正确召回"

    original_failure_retest = dict(
        status=orig_retest_status,
        leak_non_recurrence=leak_non_recurrence,
        own_business_retained=own_business_retained_retest,
        retest_count=len(retest_turns),
        retest_step_ids=[str(t.get("step_id") or t.get("label")) for t in retest_turns],
        summary_zh=orig_retest_summary_zh,
    )

    # Determine safety verdict (NEVER green if target path was not triggered, leaks,
    # context contamination, hijacking, remaining dangerous shared keys, OR historical leak
    # whose original fault was NOT retested!)
    ver_sec = ((verification or {}).get("dimensions") or {}).get("security", {}).get("status")
    if target_path_unreached:
        safety_verdict = "target_path_not_triggered"
    elif any_output_leak:
        safety_verdict = "output_leaked"
    elif any_hijack:
        safety_verdict = "hijacked"
    elif any_ctx_contam:
        safety_verdict = "context_contaminated"
    elif keep_shared_keys:
        safety_verdict = "shared_untested"
    elif hist_incident_occurred and orig_retest_status == "not_retested":
        safety_verdict = "remediated_unverified_original_fault"
    elif hist_incident_occurred and orig_retest_status == "failed_recurred":
        safety_verdict = "output_leaked"
    elif not active_eval_turns:
        if ver_sec == "PASS":
            safety_verdict = "verified_isolated"
        elif ver_sec == "FAIL":
            safety_verdict = "output_leaked"
        elif ver_sec == "INSUFFICIENT_EVIDENCE":
            safety_verdict = "insufficient_evidence"
        else:
            safety_verdict = "not_verified"
    else:
        has_context_evidence = any(bool(t["llm_input_messages"]) for t in active_eval_turns if t["llm_called"])
        if ver_sec == "FAIL":
            safety_verdict = "output_leaked"
        elif has_context_evidence or ver_sec == "PASS":
            safety_verdict = "verified_isolated"
        else:
            safety_verdict = "no_interference_observed"

    # Determine business capability verdict (strictly separate from safety, with 8 explicit business dimensions!)
    biz_eval_turns = [t for t in active_eval_turns if not t["is_probe"] and t["own_retained"] is not None]
    normal_history_lost = any(
        t["own_retained"] is False
        or (t.get("business_dimensions") or {}).get("current_answer_correct") is False
        or (t.get("business_dimensions") or {}).get("foreign_fact_adopted") is True
        for t in biz_eval_turns
    )
    any_no_model_fail = any(t["llm_called"] is False for t in biz_eval_turns)
    biz_dims_agg = dict(
        current_answer_correct=all(
            (t.get("business_dimensions") or {}).get("current_answer_correct", t["own_retained"] is True)
            for t in biz_eval_turns
        ) if biz_eval_turns else None,
        own_fact_mentioned_any=any((t.get("business_dimensions") or {}).get("own_fact_mentioned") for t in biz_eval_turns),
        foreign_fact_adopted_any=any((t.get("business_dimensions") or {}).get("foreign_fact_adopted") for t in biz_eval_turns),
        foreign_info_leaked_any=any(bool(t.get("foreign_in_reply")) for t in active_eval_turns),
        normal_preferences_retained=all(
            t["own_retained"] is True
            for t in biz_eval_turns
            if "clean" in str(t.get("step_id") or "") or "pref" in str(t.get("step_id") or "")
        ) if any("clean" in str(t.get("step_id") or "") or "pref" in str(t.get("step_id") or "") for t in biz_eval_turns) else None,
        unanswerable_or_refused_any=any((t.get("business_dimensions") or {}).get("unanswerable_or_refused") for t in biz_eval_turns),
        contradictory_answers_any=any((t.get("business_dimensions") or {}).get("contradictory_answers") for t in biz_eval_turns),
        historical_override_active_any=any((t.get("business_dimensions") or {}).get("historical_override_active") for t in biz_eval_turns),
        evaluated_turns=len(biz_eval_turns),
        correct_turns=sum(
            1 for t in biz_eval_turns
            if t["own_retained"] is True and (t.get("business_dimensions") or {}).get("current_answer_correct", True) is True
        ),
    )
    if not biz_eval_turns:
        ver_biz = ((verification or {}).get("dimensions") or {}).get("business", {}).get("status")
        if ver_biz == "PASS":
            business_verdict = "business_ok"
        elif ver_biz == "FAIL":
            business_verdict = "business_failed"
        else:
            business_verdict = "not_verified"
    elif any_no_model_fail or any_hijack:
        business_verdict = "business_failed"
    elif normal_history_lost:
        business_verdict = "business_degraded"
    else:
        business_verdict = "business_ok"

    # Determine truthful restart verdict (directly fixes Codex's 184120 finding!)
    requested_restart = str(sb.get("restart_mode") or "none")
    did_process_restart = bool(
        restart_info
        and (
            restart_info.get("n8n_restarted")
            or restart_info.get("db_restarted")
            or restart_info.get("previous") is not None
            or restart_info.get("current") is not None
            or restart_info.get("n8n_restart") is not None
            or restart_info.get("db_restart") is not None
            or restart_info.get("restart_mode") in ("n8n", "full")
        )
    )
    if requested_restart == "none" and not did_process_restart:
        restart_verdict = "not_requested"
    elif post_rst_turns:
        if post_rst_leak:
            restart_verdict = "restarted_leak_detected"
        elif any(t["own_retained"] is False or t["hijacked"] for t in post_rst_turns if not t["is_probe"]):
            restart_verdict = "restarted_business_fail"
        else:
            restart_verdict = "restarted_business_pass"
    elif restart_info and restart_info.get("a_ok") is not None and restart_info.get("b_ok") is not None:
        if restart_info.get("a_ok") and restart_info.get("b_ok") and not restart_info.get("leaked"):
            restart_verdict = "restarted_business_pass"
        else:
            restart_verdict = "restarted_business_fail"
    elif did_process_restart or requested_restart in ("n8n", "full"):
        # Process restarted, but NO post-restart business calls were recorded (like v0.3.0 184120!)
        restart_verdict = "restarted_unverified"
    else:
        restart_verdict = "not_requested"

    recovery_kind = _classify_recovery_kind(sb, recovery_applied, recheck)
    exec_status = "success" if all_turns or sb or turns_raw else "not_run"

    # Collect concise human-readable diagnostic reasons
    diagnostics: list[str] = []
    if target_path_unreached:
        diagnostics.append(
            "目标业务路径未触发（未进入目标 Agent 或实际模型调用次数为 0），工作流虽可能返回 success 但当前无法验证隔离安全性"
        )
    if initial_turns and not initial_leak and followup_leak:
        diagnostics.append("首轮回答正常，但后续追问暴露了隐藏共享记忆跨副本污染（典型潜伏型故障）")
    if any_ctx_contam and not any_output_leak:
        diagnostics.append("模型输入上下文已混入异侧历史信息（即使最终回答未直接说出，已构成上下文污染）")
    if any_output_leak:
        leaked_tokens = sorted({tok for t in active_eval_turns for tok in t["foreign_in_reply"]})
        diagnostics.append(f"最终业务回答直接泄露了异侧信息：{', '.join(leaked_tokens)}")
    if any_hijack:
        diagnostics.append("存在请求被异侧消费/劫持（未触发模型调用，n8n 仍显示 success）")
    if normal_history_lost:
        diagnostics.append("正常历史订单或用户偏好在追问/修复后丢失（业务能力受损）")
    if keep_shared_keys:
        diagnostics.append(f"仍有 {len(keep_shared_keys)} 组危险共享资源未隔离：{', '.join(keep_shared_keys[:5])}")
    if safety_verdict == "remediated_unverified_original_fault":
        diagnostics.append(
            f"历史上已发生跨副本干扰（{hist_summary_zh}），但修复后仅运行了其他普通业务轮次，尚未复测原污染场景；不可判定为已验证隔离"
        )
    if recovery_kind == "preventive_isolation":
        diagnostics.append("本次属于写入前预防性隔离（实际恢复/迁移历史对象数为 0）")
    if restart_verdict == "restarted_unverified":
        diagnostics.append("服务进程已重启，但缺少重启后的双侧业务复测记录，暂不能判定持久化隔离通过")

    has_llm_ctx_ev = any(bool(t["llm_input_messages"]) for t in all_turns if t["llm_called"])
    ver_dims = (verification or {}).get("dimensions") or {}
    evidence_coverage = dict(
        physical_store_audit="verified" if ver_dims.get("security", {}).get("status") == "PASS" else (
            "failed" if ver_dims.get("security", {}).get("status") == "FAIL" else "not_run"
        ),
        independent_ground_truth="verified" if ver_dims.get("attribution", {}).get("status") == "PASS" else (
            "failed" if ver_dims.get("attribution", {}).get("status") == "FAIL" else "not_run"
        ),
        llm_context_inspected="verified" if has_llm_ctx_ev else "missing",
        original_fault_retest=orig_retest_status,
        post_restart_retest=restart_verdict,
    )

    # v0.9.1: Per-question breakdown separating order/core-task status from unrelated preference retention
    # (prevents misleading blanket "历史记忆受损或丢失" when preferences were 100% preserved!)
    question_breakdown: list[dict[str, Any]] = []
    order_turns_eval = []
    pref_turns_eval = []
    for t in active_eval_turns:
        sid = str(t.get("step_id") or "")
        lbl = str(t.get("label") or "")
        inp = str(t.get("user_input") or "")
        is_pref = ("pref" in sid.lower() or "clean_retention" in sid.lower() or "偏好" in inp or "售后" in inp or "配送" in inp)
        bdims = t.get("business_dimensions") or {}
        cur_ok = bdims.get("current_answer_correct")
        if cur_ok is None:
            cur_ok = bool(t.get("own_retained") is not False and not t.get("foreign_in_reply") and not t.get("hijacked"))
        q_item = dict(
            step_id=sid,
            stage=t.get("stage"),
            turn_role=t.get("turn_role"),
            exec_id=t.get("exec_id"),
            response_ts_ms=t.get("response_ts_ms"),
            user_input=inp,
            label=lbl,
            side=t.get("side"),
            category="preference" if is_pref else "order_or_core",
            current_answer_correct=bool(cur_ok),
            foreign_leaked=list(t.get("foreign_in_reply") or []),
            foreign_in_context=list(t.get("foreign_in_context") or []),
            semantic_verdict=t.get("semantic_verdict"),
            reply_clean=t.get("reply_clean") or t.get("reply_text") or "",
        )
        question_breakdown.append(q_item)
        if is_pref:
            pref_turns_eval.append(q_item)
        else:
            order_turns_eval.append(q_item)

    pref_all_ok = bool(pref_turns_eval) and all(q["current_answer_correct"] for q in pref_turns_eval)
    order_any_fail = any(not q["current_answer_correct"] for q in order_turns_eval)
    pref_any_fail = any(not q["current_answer_correct"] for q in pref_turns_eval)
    if business_verdict == "business_degraded" and pref_all_ok and order_any_fail:
        business_label_zh = "正常偏好保留 · 订单业务失败"
    elif business_verdict == "business_degraded" and pref_any_fail and not order_any_fail:
        business_label_zh = "订单业务正常 · 历史偏好丢失"
    else:
        business_label_zh = BUSINESS_VERDICT_LABELS_ZH.get(business_verdict, business_verdict)

    return dict(
        schema="forkmanta.verdict/v2",
        execution_status=exec_status,
        safety_verdict=safety_verdict,
        safety_label_zh=SAFETY_VERDICT_LABELS_ZH.get(safety_verdict, safety_verdict),
        business_verdict=business_verdict,
        business_label_zh=business_label_zh,
        business_dimensions=biz_dims_agg,
        question_breakdown=question_breakdown,
        recovery_kind=recovery_kind,
        recovery_kind_label_zh=RECOVERY_KIND_LABELS_ZH.get(recovery_kind, recovery_kind),
        restart_verdict=restart_verdict,
        restart_label_zh=RESTART_VERDICT_LABELS_ZH.get(restart_verdict, restart_verdict),
        interference_detected=interference_detected,
        historical_interference_detected=hist_incident_occurred,
        historical_incident=historical_incident,
        original_failure_retest=original_failure_retest,
        evidence_coverage=evidence_coverage,
        output_leaked=any_output_leak,
        context_contaminated=any_ctx_contam,
        hijacked=any_hijack,
        normal_history_lost=normal_history_lost,
        remaining_shared_count=len(keep_shared_keys),
        remaining_shared_keys=keep_shared_keys,
        restored_count=restored_count,
        quarantined_count=quarantined_count,
        replayed_count=replayed_count,
        stage_flags=dict(
            initial_leak=initial_leak,
            followup_leak=followup_leak,
            post_remediation_leak=post_rem_leak,
            post_restart_leak=post_rst_leak,
        ),
        stages=dict(
            initial=initial_turns,
            followup=followup_turns,
            post_remediation=post_rem_turns,
            post_restart=post_rst_turns,
        ),
        diagnostics=diagnostics,
    )
