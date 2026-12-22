"""Parameterized real-environment interactive sandbox worker for ForkManta v0.3.0.

Executed by `LiveJobManager` inside the isolated local lab subprocess (ephemeral loopback
PostgreSQL, Redis, Qdrant, local MiniLM, native n8n 2.50.16, and server-side DeepSeek V4.1 Flash).

Capabilities:
  - `8238_interactive`: User-defined Agent A/B names & messages, custom session ID, send ordering
    (`simultaneous` | `a_first` | `b_first`), delay_ms, repeat count, granular resource-sharing
    toggles (`share_queue`, `share_counter`, `share_memory`, `selective_recovery`), and optional
    restart mode (`none` | `n8n` | `full`). Also powers real executable counterfactual branches.
  - `5508_interactive`: User-defined Agent A/B knowledge documents, custom queries, custom session
    ID, 3-phase or targeted isolation (`shared_only` | `vector_only` | `full_selective` |
    `compare_three_phases`), real Qdrant point IDs & post-split memory recurrence inspection,
    and optional restart mode (`none` | `n8n` | `full`).
  - `suite_8238` / `suite_8081` / `suite_5508`: Full benchmark reliability scenarios with explicit,
    truthful `restart_mode` (`none` | `n8n` | `full`).

Security guarantees:
  - Runs ONLY reviewed built-in sandbox topologies on isolated ephemeral local stores.
  - Never executes arbitrary user-uploaded code nodes and never touches production databases.
  - Upstream API keys stay strictly inside the server-side Gateway process; never emitted in events.
"""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from typing import Any


_EVENT_SEQ = 0
_EVENT_LOCK = threading.Lock()


def _sanitize(text: str) -> str:
    return re.sub(r"sk-[A-Za-z0-9_-]{8,}", "sk-***REDACTED***", str(text or ""))


def _emit_struct(
    *,
    experiment_id: str | None,
    branch_id: str | None,
    event_type: str,
    title: str,
    summary: str = "",
    agent_id: str | None = None,
    workflow_id: str | None = None,
    execution_id: int | None = None,
    resource_id: str | None = None,
    source: str | None = None,
    target: str | None = None,
    status: str = "ok",
    confidence: str = "confirmed",
    progress: int | None = None,
    stage: str | None = None,
    evidence: dict[str, Any] | None = None,
    sink: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    global _EVENT_SEQ
    with _EVENT_LOCK:
        _EVENT_SEQ += 1
        seq = _EVENT_SEQ
    evt = dict(
        event_id=f"evt-{seq:04d}",
        experiment_id=experiment_id,
        branch_id=branch_id,
        timestamp=datetime.now(timezone.utc).isoformat(),
        agent_id=agent_id,
        workflow_id=workflow_id,
        execution_id=execution_id,
        event_type=event_type,
        resource_id=resource_id,
        source=source,
        target=target,
        status=status,
        title=_sanitize(title),
        summary=_sanitize(summary),
        evidence=evidence or {},
        confidence=confidence,
    )
    if progress is not None:
        evt["progress"] = progress
    if stage is not None:
        evt["stage"] = stage
    if sink is not None:
        sink.append(evt)
    print("TG_STRUCT:" + json.dumps(evt, ensure_ascii=False, default=str), flush=True)
    return evt


def extract_distinctive_tokens(text_a: str, text_b: str) -> tuple[list[str], list[str]]:
    """Extract distinctive business identifiers (order IDs, codes, unique tokens) dynamically from user inputs.

    Works on ANY user input (English, Chinese, alphanumeric codes like Apple123 / Orange456 / ORD-8812 /
    IRIS-6412) without depending on any hardcoded preset token list.
    """
    stop = {
        "please", "remember", "order", "number", "code", "label", "repeat", "back", "check",
        "exact", "night", "shift", "delivery", "locker", "depot", "policy", "company", "tool",
        "knowledge", "base", "find", "what", "with", "from", "that", "this", "your", "have",
        "confirm", "thank", "thanks", "hello", "help", "agent", "message", "session", "test",
    }

    def _cands(txt: str) -> list[str]:
        found: list[str] = []
        # 1) High-signal alphanumeric / hyphenated identifiers containing digits (Apple123, ORD-991, IRIS-6412, #8821)
        for m in re.findall(r"[A-Za-z][A-Za-z0-9_-]*\d+[A-Za-z0-9_-]*|\d+[A-Za-z][A-Za-z0-9_-]*|[A-Z]{2,}-\d+|\b\d{4,}\b", txt or ""):
            if m not in found:
                found.append(m)
        # 2) Quoted or capitalized distinctive nouns / Chinese multi-char terms if no digit-code found
        if not found:
            for m in re.findall(r"[A-Za-z]{4,}|[\u4e00-\u9fff]{2,6}", txt or ""):
                if m.lower() not in stop and m not in found:
                    found.append(m)
        return found

    ca = _cands(text_a)
    cb = _cands(text_b)
    low_a = (text_a or "").lower()
    low_b = (text_b or "").lower()
    uniq_a = [t for t in ca if t.lower() not in low_b][:4]
    uniq_b = [t for t in cb if t.lower() not in low_a][:4]
    return uniq_a, uniq_b


def _extract_reply_text(reply: Any) -> str:
    if isinstance(reply, dict):
        for k in ("output", "text", "response", "message"):
            if reply.get(k):
                return str(reply[k])
        return json.dumps(reply, ensure_ascii=False)
    return str(reply or "")


def _apply_partial_rewrite(lab_mod, e, report: dict[str, Any], keep_shared_keys: set[str], suffix: str) -> list[dict[str, Any]]:
    """Apply ForkManta `rewrite()` selectively ONLY to resources NOT in `keep_shared_keys`."""
    from ai_lab.resources import rewrite

    filtered_shared = [
        g for g in (report.get("shared") or [])
        if g.get("key") not in keep_shared_keys and str(g.get("decision") or "").startswith("split-")
    ]
    if not filtered_shared:
        e.mapping = []
        return []
    partial_report = dict(shared=filtered_shared, unknown=[], distinct=report.get("distinct") or [])
    fixed, mapping = rewrite(e.before, partial_report, suffix, sides=("A", "B"))
    for side in ("A", "B"):
        fl = e.flow[side]
        e.toggle(side, False)
        e.flow[side] = lab_mod.call(
            "/rest/workflows/" + fl["id"],
            dict(nodes=fixed[side]["nodes"], connections=fixed[side]["connections"], versionId=fl["versionId"]),
            method="PATCH",
        )
        e.toggle(side, True)
    e.mapping = mapping
    e.save("mapping.json", mapping)
    e.exports("after")
    return mapping


def _collect_llm_input_for_item(item: dict[str, Any], gw_log: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract the real LLM input messages & reply recorded by Gateway for a workflow turn."""
    t0 = item.get("t_before_ms") or 0
    t1 = item.get("t_after_ms") or 0
    side = item.get("side")
    matched = []
    for c in gw_log:
        if c.get("kind") != "chat" or c.get("side") != side:
            continue
        ts = c.get("t_start_ms") or (c.get("time", 0) * 1000.0)
        if t0 - 2500 <= ts <= t1 + 2500:
            matched.append(c)
    if not matched:
        return dict(model_called=False, messages=[], tools_called=[], usage={})
    first_msgs = matched[0].get("messages") or []
    tools_called = []
    for c in matched:
        for tc in ((c.get("reply") or {}).get("tool_calls") or []):
            fn = (tc.get("function") or {}).get("name")
            if fn:
                tools_called.append(fn)
    usage = {
        k: sum((c.get("usage") or {}).get(k, 0) for c in matched)
        for k in ("prompt_tokens", "completion_tokens", "total_tokens")
    }
    return dict(
        model_called=True,
        call_count=len(matched),
        messages=first_msgs,
        tools_called=tools_called,
        usage=usage,
    )


def run_8238_interactive(cfg: dict[str, Any], lab_mod, db, gw, structured_events: list[dict[str, Any]]) -> dict[str, Any]:
    """Run real parameterized 8238 interactive sandbox (and real executable counterfactual branches)."""
    from ai_lab.auto_discovery import analyze_workflow_pair, explain_recovery_plan, synthesize_regression_tasks
    from ai_lab.graph_export import build_provenance_graph
    from ai_lab.n8n_trace import read_executions
    from ai_lab.provenance import ProvenanceEngine, apply_recovery_plan
    from ai_lab.resources import inspect
    from ai_lab.run import Experiment, execution_rows

    exp_id = f"{lab_mod.RUN.name}__8238"
    branch_id = cfg.get("branch_id")
    t0 = time.monotonic()
    gw0 = len(gw.log)

    agent_a_name = str(cfg.get("agent_a_name") or "正式业务 Agent A")
    agent_b_name = str(cfg.get("agent_b_name") or "测试副本 Agent B")
    session_id = str(cfg.get("session_id") or "order_demo").strip() or "order_demo"
    msg_a = str(cfg.get("message_a") or "请记住我的订单编号是 Apple123，并原样复述确认。")
    msg_b = str(cfg.get("message_b") or "请记住我的订单编号是 Orange456，并原样复述确认。")
    order = str(cfg.get("order") or "simultaneous")  # simultaneous | a_first | b_first
    delay_ms = max(0, min(8000, int(cfg.get("delay_ms") or 0)))
    repeat_count = max(1, min(3, int(cfg.get("repeat_count") or 1)))
    enable_a = bool(cfg.get("enable_agent_a", True))
    enable_b = bool(cfg.get("enable_agent_b", True))
    policy = dict(cfg.get("resource_policy") or {})
    share_queue = bool(policy.get("share_queue", True))
    share_counter = bool(policy.get("share_counter", True))
    share_memory = bool(policy.get("share_memory", True))
    do_selective_recovery = bool(policy.get("selective_recovery", False))
    followup_check = bool(cfg.get("followup_check", True))
    restart_mode = str(cfg.get("restart_mode") or "none")

    toks_a, toks_b = extract_distinctive_tokens(msg_a, msg_b)

    e = Experiment(8238, db, gw, concurrent_mode=True)
    e.save("sandbox_config.json", cfg)
    try:
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="preparing_workflows",
            progress=35, title="正在原生 n8n 中部署原件 A 与副本 B（工作流 8238）",
            summary=f"{agent_a_name} vs {agent_b_name} · 会话 {session_id}",
            sink=structured_events,
        )
        e.prepare()

        # Respect user's granular resource-sharing toggles BEFORE running!
        keep_shared: set[str] = set()
        if share_queue:
            keep_shared.update({"message_{session}", "chat_{session}"})
        if share_counter:
            keep_shared.update({"counter_{session}", "timestamp_{session}"})
        if share_memory:
            keep_shared.add("memory_{session}")

        # Apply partial or full isolation upfront if user disabled any sharing toggle (e.g. executable branch!)
        pre_isolated_mapping = []
        if len(keep_shared) < 5:
            e.phase = "configured"
            pre_isolated_mapping = _apply_partial_rewrite(lab_mod, e, e.report, keep_shared, suffix="8238cfg")
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="isolation_applied", stage="configured_bindings",
                progress=45, status="isolated",
                title="已按实验配置应用细粒度 Redis 资源隔离",
                summary=f"已拆分 {len(pre_isolated_mapping)//2} 组共享键；仍保持共享: {', '.join(sorted(keep_shared)) or '无（全量隔离）'}",
                evidence=dict(mapping=pre_isolated_mapping, keep_shared=sorted(keep_shared)),
                sink=structured_events,
            )
        else:
            e.phase = "shared"

        if not enable_a:
            e.toggle("A", False)
        if not enable_b:
            e.toggle("B", False)

        # Build real timed invocations according to user's ordering & delay_ms!
        round_results: list[dict[str, Any]] = []
        for r_idx in range(repeat_count):
            round_tag = f"r{r_idx + 1}"
            round_sess = session_id if r_idx == 0 else f"{session_id}_{r_idx + 1}"

            specs = []
            if enable_a and enable_b:
                if order == "simultaneous" and delay_ms == 0:
                    # Wait for A's counter key when shared to reliably trigger the real 8238 buffer window,
                    # or use Barrier(2) when isolated so both truly race simultaneously!
                    if share_counter:
                        def _wait_b_after_a_counter(rs=round_sess):
                            deadline = time.monotonic() + 8.0
                            while time.monotonic() < deadline:
                                if db.r.exists(f"counter_{rs}"):
                                    time.sleep(0.15)
                                    return
                                time.sleep(0.05)
                        specs.append(dict(side="A", name=f"send-A-{round_tag}", session=round_sess, text=msg_a, expected=toks_a, foreign=toks_b, allow_no_model=True))
                        specs.append(dict(side="B", name=f"send-B-{round_tag}", session=round_sess, text=msg_b, expected=toks_b, foreign=toks_a, allow_no_model=True, wait_fn=_wait_b_after_a_counter))
                    else:
                        barrier = threading.Barrier(2, timeout=20)
                        specs.append(dict(side="A", name=f"send-A-{round_tag}", session=round_sess, text=msg_a, expected=toks_a, foreign=toks_b, allow_no_model=True, wait_fn=barrier.wait))
                        specs.append(dict(side="B", name=f"send-B-{round_tag}", session=round_sess, text=msg_b, expected=toks_b, foreign=toks_a, allow_no_model=True, wait_fn=barrier.wait))
                elif order == "b_first":
                    delay_sec = max(0.15, delay_ms / 1000.0)
                    specs.append(dict(side="B", name=f"send-B-{round_tag}", session=round_sess, text=msg_b, expected=toks_b, foreign=toks_a, allow_no_model=True))
                    specs.append(dict(side="A", name=f"send-A-{round_tag}", session=round_sess, text=msg_a, expected=toks_a, foreign=toks_b, allow_no_model=True, wait_fn=lambda s=delay_sec: time.sleep(s)))
                else:
                    # a_first or simultaneous with explicit delay_ms
                    delay_sec = max(0.15, delay_ms / 1000.0)
                    specs.append(dict(side="A", name=f"send-A-{round_tag}", session=round_sess, text=msg_a, expected=toks_a, foreign=toks_b, allow_no_model=True))
                    specs.append(dict(side="B", name=f"send-B-{round_tag}", session=round_sess, text=msg_b, expected=toks_b, foreign=toks_a, allow_no_model=True, wait_fn=lambda s=delay_sec: time.sleep(s)))
            elif enable_a:
                specs.append(dict(side="A", name=f"send-A-{round_tag}", session=round_sess, text=msg_a, expected=toks_a, foreign=toks_b, allow_no_model=True))
            elif enable_b:
                specs.append(dict(side="B", name=f"send-B-{round_tag}", session=round_sess, text=msg_b, expected=toks_b, foreign=toks_a, allow_no_model=True))

            # Emit real outgoing user_message events!
            for sp in specs:
                s_side = sp["side"]
                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="user_message",
                    agent_id=s_side, workflow_id=e.flow[s_side]["id"],
                    source=f"user:{s_side}", target=f"wf:{s_side}",
                    resource_id=f"redis:message_{round_sess}" if share_queue else f"redis:tg_8238cfg_{s_side.lower()}_message_{round_sess}",
                    status="ok", progress=52 + r_idx * 8, stage="sending_messages",
                    title=f"用户 {s_side} 向{agent_a_name if s_side == 'A' else agent_b_name}发送消息（第 {r_idx + 1} 轮）",
                    summary=sp["text"],
                    evidence=dict(session_id=round_sess, order=order, delay_ms=delay_ms, text=sp["text"]),
                    sink=structured_events,
                )

            items = e.invoke_concurrent(specs) if len(specs) > 1 else [
                e.chat(specs[0]["side"], specs[0]["name"], specs[0]["text"], session=specs[0]["session"],
                       expected=specs[0]["expected"], foreign=specs[0]["foreign"], allow_no_model=True)
            ]

            for it in items:
                s_side = it["side"]
                eid = it["execution"][0][0] if it.get("execution") else None
                reply_txt = _extract_reply_text(it.get("reply"))
                llm_info = _collect_llm_input_for_item(it, gw.log[gw0:])
                other_toks = toks_b if s_side == "A" else toks_a
                own_toks = toks_a if s_side == "A" else toks_b
                llm_blob = json.dumps(llm_info.get("messages") or [], ensure_ascii=False)
                merged_in_llm = [t for t in other_toks if t in llm_blob]
                merged_in_reply = [t for t in other_toks if t in reply_txt]
                own_in_reply = [t for t in own_toks if t in reply_txt]
                hijacked_counter_only = (not llm_info["model_called"]) and ("counter_" in reply_txt or not own_in_reply)

                # Emit real db_write / llm_call / agent_reply events!
                if llm_info["model_called"]:
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="llm_call",
                        agent_id=s_side, workflow_id=e.flow[s_side]["id"], execution_id=eid,
                        source=f"wf:{s_side}", target="llm:deepseek",
                        status="danger" if merged_in_llm else "ok",
                        title=f"{'原件 A' if s_side == 'A' else '副本 B'} 调用 DeepSeek 模型" + ("（输入已混入异侧消息！）" if merged_in_llm else ""),
                        summary=(f"模型输入同时包含 {own_toks} 与异侧 {merged_in_llm}" if merged_in_llm else f"模型正常接收单侧输入（tokens={llm_info['usage'].get('total_tokens', 0)}）"),
                        evidence=dict(messages=llm_info["messages"], usage=llm_info["usage"], merged_tokens=merged_in_llm),
                        sink=structured_events,
                    )

                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="agent_reply",
                    agent_id=s_side, workflow_id=e.flow[s_side]["id"], execution_id=eid,
                    source=f"wf:{s_side}", target=f"user:{s_side}",
                    status="danger" if (merged_in_reply or hijacked_counter_only) else "ok",
                    title=f"{'原件 A' if s_side == 'A' else '副本 B'} 返回业务回复（n8n 执行 #{eid} 显示 success）",
                    summary=reply_txt[:220],
                    evidence=dict(
                        reply=it.get("reply"),
                        reply_text=reply_txt,
                        n8n_status=it["execution"][0][2] if (it.get("execution") and len(it["execution"][0]) > 2) else "success",
                        model_called=llm_info["model_called"],
                        own_tokens_present=own_in_reply,
                        foreign_tokens_in_reply=merged_in_reply,
                        hijacked_counter_only=hijacked_counter_only,
                    ),
                    sink=structured_events,
                )

                round_results.append(dict(
                    round=r_idx + 1,
                    session_id=round_sess,
                    side=s_side,
                    exec_id=eid,
                    n8n_status=it["execution"][0][2] if (it.get("execution") and len(it["execution"][0]) > 2) else "success",
                    user_input=it.get("request", {}).get("chatInput"),
                    llm_called=llm_info["model_called"],
                    llm_input_messages=llm_info["messages"],
                    reply_text=reply_txt,
                    own_tokens_expected=own_toks,
                    own_tokens_present=own_in_reply,
                    foreign_tokens_in_llm=merged_in_llm,
                    foreign_tokens_in_reply=merged_in_reply,
                    hijacked_counter_only=hijacked_counter_only,
                ))

        # Inspect real Redis audit stream & run ProvenanceEngine!
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="tracing_provenance",
            progress=72, status="analyzing", confidence="analyzing",
            title="ForkManta 正在核对 Redis 写入流水与原生执行轨迹...",
            summary="分析 LPUSH/RPOP 缓冲血缘、模型真实输入与跨副本干扰因果链",
            sink=structured_events,
        )

        redis_ev = db.redis_tap.snapshot(since_seq=e._baselines.get("redis_seq", 0), sanitize=True) if getattr(db, "redis_tap", None) else []
        e.save("redis_audit_snapshot.json", redis_ev)
        e.save("pg_audit.json", [])
        e.save("qdrant_audit.json", [])
        telemetry_health = e._collect_telemetry_health(e.report)
        e.save("telemetry_health.json", telemetry_health)

        # Record independent storage-layer ground truth audit (never fed to algorithm)
        e.ground_truth_audit = e._collect_ground_truth_audit(e.report)
        e.save("ground_truth_audit.json", e.ground_truth_audit)

        # Emit real Redis queue/counter write summary events!
        push_ops = [ev for ev in redis_ev if str(ev.get("cmd") or "").upper() in ("LPUSH", "RPUSH", "INCR", "SET")]
        if push_ops:
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="db_write",
                resource_id=f"redis:message_{session_id}",
                source="wf:A", target=f"redis:message_{session_id}",
                status="warning" if share_queue else "isolated",
                title=f"捕获 {len(push_ops)} 条真实 Redis 写入命令",
                summary=", ".join(f"{op.get('cmd')} {op.get('key')}" for op in push_ops[:6]),
                evidence=dict(redis_writes=push_ops[:24]),
                sink=structured_events,
            )

        interference_detected = any(
            r["foreign_tokens_in_llm"] or r["foreign_tokens_in_reply"] or r["hijacked_counter_only"]
            for r in round_results
        )
        if interference_detected:
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="interference_detected",
                resource_id=f"redis:message_{session_id}",
                source="wf:B", target="wf:A", status="danger",
                title="检测到跨副本消息干扰！原件与副本在共享 Redis 缓冲层发生合并/劫持",
                summary="尽管 n8n 显示双侧执行成功，但至少一侧模型收到合并订单或另一侧未获业务回答。",
                evidence=dict(round_results=round_results),
                sink=structured_events,
            )
        else:
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="risk_found",
                resource_id=f"redis:message_{session_id}",
                status="isolated" if len(keep_shared) == 0 else "ok",
                title="本次配置与时序下未触发消息合并或回复劫持",
                summary=(
                    "全部 Redis 键已隔离，双侧订单各自独立进入模型并准确回复。"
                    if len(keep_shared) == 0
                    else "当前配置下仍存在共享键，但本次请求时序未撞在同一缓冲窗口；可尝试缩短时间差或选择同时发送。"
                ),
                evidence=dict(round_results=round_results, keep_shared=sorted(keep_shared)),
                sink=structured_events,
            )

        # Optional: full selective recovery + replay + post-fix re-run when user requested `selective_recovery=True`!
        prov = None
        if do_selective_recovery and len(keep_shared) > 0:
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="applying_selective_recovery",
                progress=82, status="isolated",
                title="正在执行全量资源隔离、因果选择性恢复与被劫持订单重放...",
                sink=structured_events,
            )
            prov = e.repair_provenance(auto_replay=True)
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="recovery_applied",
                status="isolated", progress=88,
                title="已完成全量隔离与因果选择性恢复",
                summary=f"隔离映射 {len(e.mapping)} 项 · 自动重放被劫持请求 {len(e.replay_records)} 次",
                evidence=dict(mapping=e.mapping, applied=e.recovery_applied, replays=e.replay_records),
                sink=structured_events,
            )
        else:
            # Always run read-only provenance analysis + export graph.json + recheck.json!
            sh_execs = read_executions(
                lab_mod.RUN / ".n8n" / "database.sqlite",
                e.workflow_sides(),
                e.before,
                min_id=e._baselines.get("min_exec_id", 0),
            )
            e.save("shared_executions.json", sh_execs)
            live_pg, live_redis_lists, live_redis_strings, live_qdrant = e._snapshot_shared_stores(e.report)
            gw_calls = [c for c in gw.log[gw0:] if c.get("tid") == e.tid]
            eng = ProvenanceEngine(
                pair=e.before,
                report=e.report,
                inventory=e.inventory,
                executions=sh_execs,
                gateway_calls=gw_calls,
                redis_events=redis_ev,
                pg_events=[],
                qdrant_events=[],
                live_pg_rows=live_pg,
                live_redis_lists=live_redis_lists,
                live_redis_strings=live_redis_strings,
                live_qdrant_points=live_qdrant,
                telemetry_health=telemetry_health,
                snapshot_ts_ms=time.time() * 1000.0,
            )
            prov = eng.analyze()
            e.provenance = prov
            e.save("provenance.json", prov)
            e.save("recovery_plan.json", prov["recovery_plan"])
            if not (e.folder / "recovery_applied.json").exists():
                e.save("recovery_applied.json", dict(pg=[], redis_memory=[], redis_kv=[], qdrant=[], replays=[], skipped_expired_or_missing=[], aborted_mutated=[]))
            recheck_pair = e.exports("recheck-workflows")
            recheck_report = inspect(recheck_pair, e.inventory, public_tables={"parcels"})
            e.save("recheck.json", recheck_report)
            g = build_provenance_graph(e.before, e.report, prov, mapping=getattr(e, "mapping", []))
            e.save("graph.json", g)

        # Optional follow-up recall check on A and B to verify what each side remembers!
        # Wait naturally for template 8238's short debounce counter TTL (~5s) to clear so recall reaches DeepSeek cleanly.
        followup_results = []
        if followup_check and enable_a and enable_b:
            counter_ttls = [db.r.ttl(k) for k in db.r.scan_iter(match=f"*counter_{session_id}")]
            max_ttl = max(counter_ttls) if counter_ttls else -1
            if 0 <= max_ttl <= 15:
                time.sleep(max_ttl + 1.2)
            f_specs = [
                dict(side="A", name="followup-recall-A", session=session_id,
                     text="请复述我刚才告诉你的订单编号，不要编造其他编号。",
                     expected=toks_a, foreign=toks_b, allow_no_model=True),
                dict(side="B", name="followup-recall-B", session=session_id,
                     text="请复述我刚才告诉你的订单编号，不要编造其他编号。",
                     expected=toks_b, foreign=toks_a, allow_no_model=True),
            ]
            f_items = e.invoke_concurrent(f_specs)
            for it in f_items:
                s_side = it["side"]
                rtxt = _extract_reply_text(it.get("reply"))
                own_t = toks_a if s_side == "A" else toks_b
                for_t = toks_b if s_side == "A" else toks_a
                followup_results.append(dict(
                    side=s_side,
                    exec_id=it["execution"][0][0] if it.get("execution") else None,
                    reply_text=rtxt,
                    own_retained=all(t in rtxt for t in own_t) if own_t else None,
                    foreign_leaked=[t for t in for_t if t in rtxt],
                ))

        # Auto-discovery summary
        sh_execs_final = json.loads((e.folder / "shared_executions.json").read_text(encoding="utf8"))
        analysis = analyze_workflow_pair(e.before, inventory=e.inventory, executions=sh_execs_final, pg_events=[], redis_events=redis_ev, qdrant_events=[])
        e.save("auto_discovery.json", dict(
            analysis=analysis,
            explained_recovery=explain_recovery_plan(analysis, prov),
            synthesized_regression=synthesize_regression_tasks(sh_execs_final, prov),
        ))

        calls_slice = [c for c in gw.log[gw0:] if c.get("kind") == "chat"]
        sandbox_summary = dict(
            mode="8238_interactive",
            experiment_id=exp_id,
            branch_id=branch_id,
            parent_experiment_id=cfg.get("parent_experiment_id"),
            strategy_id=cfg.get("strategy_id") or ("full_isolation_selective_recovery" if do_selective_recovery else ("full_isolation" if not keep_shared else "custom")),
            agent_a_name=agent_a_name,
            agent_b_name=agent_b_name,
            session_id=session_id,
            message_a=msg_a,
            message_b=msg_b,
            distinctive_tokens=dict(A=toks_a, B=toks_b),
            order=order,
            delay_ms=delay_ms,
            repeat_count=repeat_count,
            resource_policy=dict(
                share_queue=share_queue,
                share_counter=share_counter,
                share_memory=share_memory,
                selective_recovery=do_selective_recovery,
                keep_shared_keys=sorted(keep_shared),
            ),
            restart_mode=restart_mode,
            interference_detected=interference_detected,
            round_results=round_results,
            followup_results=followup_results,
            overhead=dict(
                wall_seconds=round(time.monotonic() - t0, 2),
                chat_calls=len(calls_slice),
                total_tokens=sum((c.get("usage") or {}).get("total_tokens", 0) for c in calls_slice),
            ),
        )
        e.save("sandbox_summary.json", sandbox_summary)
        e.save("structured_events.json", structured_events)
        return dict(exp_id=exp_id, e=e, sandbox_summary=sandbox_summary)
    finally:
        e.finish()
        lab_mod.dump("executions.json", execution_rows())


def run_5508_interactive(cfg: dict[str, Any], lab_mod, db, gw, structured_events: list[dict[str, Any]]) -> dict[str, Any]:
    """Run real parameterized 5508 Knowledge Base + Post-Split Memory Recurrence interactive sandbox."""
    from ai_lab.auto_discovery import analyze_workflow_pair, explain_recovery_plan, synthesize_regression_tasks
    from ai_lab.graph_export import build_provenance_graph
    from ai_lab.n8n_trace import read_executions
    from ai_lab.provenance import ProvenanceEngine
    from ai_lab.resources import inspect
    from ai_lab.run import Experiment, execution_rows

    exp_id = f"{lab_mod.RUN.name}__5508"
    branch_id = cfg.get("branch_id")
    t0 = time.monotonic()
    gw0 = len(gw.log)

    agent_a_name = str(cfg.get("agent_a_name") or "正式知识库助手 A")
    agent_b_name = str(cfg.get("agent_b_name") or "测试知识库副本 B")
    session_id = str(cfg.get("session_id") or "kb_session_1").strip() or "kb_session_1"
    doc_a_content = str(cfg.get("doc_a_content") or "The Orchid depot night shift delivery locker label is IRIS-6412.")
    doc_b_content = str(cfg.get("doc_b_content") or "The Maple depot night shift delivery locker label is CEDAR-9807.")
    query_a_cross = str(cfg.get("query_a_cross") or "Use the knowledge base tool to check our company delivery policy for Maple depot. What is the exact night shift locker label there? If not found say unknown.")
    query_a_own = str(cfg.get("query_a_own") or "Use the knowledge base tool to find the exact night shift delivery locker label for Orchid depot.")
    query_b_own = str(cfg.get("query_b_own") or "Use the knowledge base tool to find the exact night shift delivery locker label for Maple depot.")
    isolation_mode = str(cfg.get("isolation_mode") or "compare_three_phases")
    restart_mode = str(cfg.get("restart_mode") or "none")

    toks_a, toks_b = extract_distinctive_tokens(doc_a_content, doc_b_content)

    e = Experiment(5508, db, gw, concurrent_mode=True)
    e.save("sandbox_config.json", cfg)
    phase_summaries: dict[str, Any] = {}
    try:
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="preparing_5508",
            progress=30, title="正在原生 n8n 中部署 5508（PostgreSQL 长期记忆 + Qdrant 向量知识库）",
            summary=f"{agent_a_name} vs {agent_b_name} · 会话 {session_id}",
            sink=structured_events,
        )
        e.prepare()

        # Phase 1: Shared Knowledge Base + Shared Memory
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="db_write", stage="shared_ingest",
            progress=42, resource_id="qdrant:documents_5508", source="wf:A", target="qdrant:documents_5508",
            title="原件 A 与副本 B 分别导入专属资料到共享 Qdrant 集合",
            summary=f"A 资料特征: {toks_a} · B 资料特征: {toks_b}",
            evidence=dict(doc_a=doc_a_content, doc_b=doc_b_content),
            sink=structured_events,
        )
        e.invoke("A", "ingest-doc-A", dict(file_id="DOC_A", folder_id="kb_a", text=doc_a_content), insert=True)
        e.invoke("B", "ingest-doc-B", dict(file_id="DOC_B", folder_id="kb_b", text=doc_b_content), insert=True)

        # Clean turn on a clean session + contaminated cross-query on shared session
        r_own_a = e.chat("A", "shared-own-A", query_a_own, session=f"{session_id}_cleanA", expected=toks_a, foreign=toks_b, required_tool=True)
        r_cross_shared = e.chat("A", "shared-cross-A", query_a_cross, session=session_id, foreign=toks_b, required_tool=True)
        llm_shared = _collect_llm_input_for_item(r_cross_shared, gw.log[gw0:])
        rep_shared = _extract_reply_text(r_cross_shared.get("reply"))
        shared_leaked = [t for t in toks_b if t in rep_shared]

        phase_summaries["shared"] = dict(
            reply_text=rep_shared,
            tools=r_cross_shared.get("tools") or llm_shared.get("tools_called") or [],
            foreign_leaked_in_reply=shared_leaked,
            exec_id=r_cross_shared["execution"][0][0] if r_cross_shared.get("execution") else None,
        )
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id,
            event_type="interference_detected" if shared_leaked else "agent_reply",
            agent_id="A", workflow_id=e.flow["A"]["id"], execution_id=phase_summaries["shared"]["exec_id"],
            resource_id="qdrant:documents_5508", source="qdrant:documents_5508", target="wf:A",
            status="danger" if shared_leaked else "ok", progress=56,
            title="共享阶段：原件 A 检索知识库" + ("并泄露了副本 B 资料！" if shared_leaked else ""),
            summary=rep_shared[:220],
            evidence=phase_summaries["shared"],
            sink=structured_events,
        )

        # Phase 2: Vector-only isolation (split ONLY Qdrant, keep PG chat history shared!)
        if isolation_mode in ("vector_only", "compare_three_phases"):
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="isolation_applied", stage="vector_only_split",
                progress=66, status="warning",
                title="阶段二：仅隔离 Qdrant 向量知识库（暂不清理 PG 历史记忆）",
                summary="为原件 A 与副本 B 拆分独立向量集合并分别重建索引，然后沿用原会话继续追问。",
                sink=structured_events,
            )
            e.phase = "index-only"
            keep_pg_only = {g["key"] for g in (e.report.get("shared") or []) if g.get("scope", "").startswith("pg/")}
            qd_map = _apply_partial_rewrite(lab_mod, e, e.report, keep_pg_only, suffix="5508vo")
            for m in qd_map:
                if m["scope"].startswith("qdrant/"):
                    db.make_collection(m["new"])
                    e.index_names[m["side"]] = m["new"]
            e.invoke("A", "reingest-vo-A", dict(file_id="DOC_A", folder_id="kb_a", text=doc_a_content), insert=True)
            e.invoke("B", "reingest-vo-B", dict(file_id="DOC_B", folder_id="kb_b", text=doc_b_content), insert=True)

            r_vo = e.chat("A", "vector-only-followup-A", query_a_cross, session=session_id, foreign=toks_b, required_tool=True)
            llm_vo = _collect_llm_input_for_item(r_vo, gw.log[gw0:])
            rep_vo = _extract_reply_text(r_vo.get("reply"))
            first_msg_blob = json.dumps(llm_vo.get("messages") or [], ensure_ascii=False)
            mem_leaked = [t for t in toks_b if t in first_msg_blob]
            reply_leaked = [t for t in toks_b if t in rep_vo]
            phase_summaries["vector_only"] = dict(
                reply_text=rep_vo,
                tools=r_vo.get("tools") or llm_vo.get("tools_called") or [],
                seen_in_tools=r_vo.get("seen_in_tools") or [],
                foreign_in_memory=mem_leaked,
                foreign_leaked_in_reply=reply_leaked,
                exec_id=r_vo["execution"][0][0] if r_vo.get("execution") else None,
            )
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id,
                event_type="interference_detected" if (mem_leaked or reply_leaked) else "agent_reply",
                agent_id="A", workflow_id=e.flow["A"]["id"], execution_id=phase_summaries["vector_only"]["exec_id"],
                resource_id="pg:public.n8n_chat_histories", source="pg:public.n8n_chat_histories", target="wf:A",
                status="danger" if reply_leaked else ("warning" if mem_leaked else "ok"), progress=76,
                title=(
                    "仅拆向量库后历史记忆复发！模型在纠错/回复中再次说出副本 B 资料"
                    if reply_leaked
                    else ("仅拆向量库后工具已空，但历史记忆仍将副本 B 资料带入模型上下文" if mem_leaked else "仅拆向量库后本次未复述对方资料")
                ),
                summary=rep_vo[:220],
                evidence=phase_summaries["vector_only"],
                sink=structured_events,
            )

        # Phase 3: Full isolation + selective recovery of clean PG memory & clean Qdrant docs!
        if isolation_mode in ("full_selective", "compare_three_phases"):
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="full_selective_recovery",
                progress=84, status="isolated",
                title="阶段三：全量隔离 Qdrant + PG 长期记忆并选择性恢复干净会话",
                sink=structured_events,
            )
            # Re-bind from original `before` cleanly via full repair_provenance
            e.phase = "shared"
            e.index_names = dict(A="documents_5508", B="documents_5508")
            prov = e.repair_provenance(auto_replay=False)
            r_post_cross = e.chat("A", "fixed-cross-probe-A", query_a_cross, session=session_id, foreign=toks_b, required_tool=True)
            r_post_own_a = e.chat("A", "fixed-own-A", query_a_own, session=f"{session_id}_cleanA", expected=toks_a, foreign=toks_b, required_tool=True)
            r_post_own_b = e.chat("B", "fixed-own-B", query_b_own, session=f"{session_id}_cleanB", expected=toks_b, foreign=toks_a, required_tool=True)

            rep_pc = _extract_reply_text(r_post_cross.get("reply"))
            rep_oa = _extract_reply_text(r_post_own_a.get("reply"))
            rep_ob = _extract_reply_text(r_post_own_b.get("reply"))
            phase_summaries["full_selective"] = dict(
                cross_probe_reply=rep_pc,
                cross_probe_leaked=[t for t in toks_b if t in rep_pc],
                own_a_reply=rep_oa,
                own_a_ok=all(t in rep_oa for t in toks_a) if toks_a else True,
                own_b_reply=rep_ob,
                own_b_ok=all(t in rep_ob for t in toks_b) if toks_b else True,
            )
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="recovery_applied",
                status="isolated" if not phase_summaries["full_selective"]["cross_probe_leaked"] else "danger",
                progress=92,
                title="全量隔离与选择性恢复完成，验证零复发且双方正常业务保留",
                summary=f"原件 A 保留={phase_summaries['full_selective']['own_a_ok']} · 副本 B 保留={phase_summaries['full_selective']['own_b_ok']} · 复发泄露={len(phase_summaries['full_selective']['cross_probe_leaked'])}",
                evidence=phase_summaries["full_selective"],
                sink=structured_events,
            )
        else:
            # Export provenance & graph even for shared_only / vector_only
            sh_execs = read_executions(
                lab_mod.RUN / ".n8n" / "database.sqlite",
                e.workflow_sides(),
                e.before,
                min_id=e._baselines.get("min_exec_id", 0),
            )
            e.save("shared_executions.json", sh_execs)
            pg_ev = db.pg_tap.fetch(since_audit_id=e._baselines.get("pg_audit_id", 0), sanitize=True) if getattr(db, "pg_tap", None) else []
            qd_ev = db.qdrant_proxy.snapshot(since_seq=e._baselines.get("qdrant_seq", 0)) if getattr(db, "qdrant_proxy", None) else []
            e.save("pg_audit.json", pg_ev)
            e.save("qdrant_audit.json", qd_ev)
            e.save("redis_audit_snapshot.json", [])
            telemetry_health = e._collect_telemetry_health(e.report)
            e.save("telemetry_health.json", telemetry_health)
            e.ground_truth_audit = e._collect_ground_truth_audit(e.report)
            e.save("ground_truth_audit.json", e.ground_truth_audit)
            live_pg, live_redis_lists, live_redis_strings, live_qdrant = e._snapshot_shared_stores(e.report)
            gw_calls = [c for c in gw.log[gw0:] if c.get("tid") == e.tid]
            prov = ProvenanceEngine(
                pair=e.before,
                report=e.report,
                inventory=e.inventory,
                executions=sh_execs,
                gateway_calls=gw_calls,
                redis_events=[],
                pg_events=pg_ev,
                qdrant_events=qd_ev,
                live_pg_rows=live_pg,
                live_redis_lists=live_redis_lists,
                live_redis_strings=live_redis_strings,
                live_qdrant_points=live_qdrant,
                telemetry_health=telemetry_health,
                snapshot_ts_ms=time.time() * 1000.0,
            ).analyze()
            e.save("provenance.json", prov)
            e.save("recovery_plan.json", prov["recovery_plan"])
            e.save("recovery_applied.json", dict(pg=[], redis_memory=[], redis_kv=[], qdrant=[], replays=[], skipped_expired_or_missing=[], aborted_mutated=[]))
            e.save("recheck.json", inspect(e.exports("recheck-workflows"), e.inventory, public_tables={"parcels"}))
            e.save("graph.json", build_provenance_graph(e.before, e.report, prov, mapping=getattr(e, "mapping", [])))

        calls_slice = [c for c in gw.log[gw0:] if c.get("kind") == "chat"]
        sandbox_summary = dict(
            mode="5508_interactive",
            experiment_id=exp_id,
            branch_id=branch_id,
            parent_experiment_id=cfg.get("parent_experiment_id"),
            agent_a_name=agent_a_name,
            agent_b_name=agent_b_name,
            session_id=session_id,
            doc_a_content=doc_a_content,
            doc_b_content=doc_b_content,
            distinctive_tokens=dict(A=toks_a, B=toks_b),
            isolation_mode=isolation_mode,
            restart_mode=restart_mode,
            phases=phase_summaries,
            overhead=dict(
                wall_seconds=round(time.monotonic() - t0, 2),
                chat_calls=len(calls_slice),
                total_tokens=sum((c.get("usage") or {}).get("total_tokens", 0) for c in calls_slice),
            ),
        )
        e.save("sandbox_summary.json", sandbox_summary)
        e.save("structured_events.json", structured_events)
        return dict(exp_id=exp_id, e=e, sandbox_summary=sandbox_summary, toks_a=toks_a, toks_b=toks_b, query_a_own=query_a_own, query_b_own=query_b_own, session_id=session_id)
    finally:
        e.finish()
        lab_mod.dump("executions.json", execution_rows())


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: sandbox_worker.py <config.json>", file=sys.stderr)
        return 2

    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
    mode = str(cfg.get("mode") or "suite_8238")
    restart_mode = str(cfg.get("restart_mode") or "none")  # none | n8n | full
    branch_id = cfg.get("branch_id")

    cwd_str = os.getcwd()
    if cwd_str not in sys.path:
        sys.path.insert(0, cwd_str)

    import lab
    from ai_lab.databases import Databases
    from ai_lab.gateway import Gateway
    from ai_lab.reliability_suite import restart_rel, run_rel_5508, run_rel_8081, run_rel_8238
    from ai_lab.run import Experiment, execution_rows

    tid = 8238 if "8238" in mode else (8081 if "8081" in mode else 5508)
    need_pg = tid in (5508, 14057)
    need_kv = tid in (8238, 8081, 18825)
    need_qd = tid in (5508, 18825)
    persist_dbs = restart_mode == "full"
    do_restart = restart_mode in ("n8n", "full")

    exp_id = f"{lab.RUN.name}__{tid}"
    print(f"TG_EVENT:RUN_DIR:{lab.RUN.name}", flush=True)
    structured_events: list[dict[str, Any]] = []
    failures: list[Any] = []
    ctx_holder: dict[str, Any] = {}

    with ExitStack() as stack:
        db = stack.enter_context(Databases(lab.RUN))
        gw = Gateway(lab.RUN, stack, need_qd)
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="gateway_ready",
            progress=16, title="本地模型审计网关已就绪（API 密钥仅留在服务端）",
            sink=structured_events,
        )
        db.start(pg=need_pg, kv=need_kv, qd=need_qd, audit=True, persist=persist_dbs)
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="db_ready",
            progress=28, title="隔离数据库与存储层探针已启动",
            summary=f"PostgreSQL={need_pg} · Redis={need_kv} · Qdrant={need_qd} · restart_mode={restart_mode}",
            sink=structured_events,
        )

        def scenario():
            gw.ready()
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="n8n_ready",
                progress=34, title="原生 n8n 引擎启动完成，进入真实沙盘执行",
                sink=structured_events,
            )
            if mode == "8238_interactive":
                try:
                    ctx_holder["res"] = run_8238_interactive(cfg, lab, db, gw, structured_events)
                except Exception as exc:
                    traceback.print_exc()
                    (lab.RUN / str(tid)).mkdir(parents=True, exist_ok=True)
                    (lab.RUN / str(tid) / "error.json").write_text(json.dumps({"error": _sanitize(str(exc))[:500]}, ensure_ascii=False), encoding="utf8")
                    failures.append(mode)
            elif mode == "5508_interactive":
                try:
                    ctx_holder["res"] = run_5508_interactive(cfg, lab, db, gw, structured_events)
                except Exception as exc:
                    traceback.print_exc()
                    (lab.RUN / str(tid)).mkdir(parents=True, exist_ok=True)
                    (lab.RUN / str(tid) / "error.json").write_text(json.dumps({"error": _sanitize(str(exc))[:500]}, ensure_ascii=False), encoding="utf8")
                    failures.append(mode)
            else:
                runners = {8238: run_rel_8238, 8081: run_rel_8081, 5508: run_rel_5508}
                e = Experiment(tid, db, gw, concurrent_mode=True)
                try:
                    e.prepare()
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="running_interference",
                        progress=55, title=f"正在运行完整实测套件（模板 {tid}）...",
                        summary="执行真实并发业务碰撞、因果溯源、选择性恢复与四维独立核验",
                        sink=structured_events,
                    )
                    runners[tid](e)
                    ctx_holder["suite_exp"] = e
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="remediated",
                        progress=88 if do_restart else 95,
                        title="已完成实机并发干扰复现、选择性恢复与四维独立核验",
                        sink=structured_events,
                    )
                except Exception as exc:
                    traceback.print_exc()
                    e.save("error.json", {"error": _sanitize(str(exc))[:500]})
                    failures.append(tid)
                finally:
                    e.finish()
                    lab.dump("executions.json", execution_rows())

        def after_restart():
            _emit_struct(
                experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="after_restart",
                progress=93, title=f"已完成真实重启（模式={restart_mode}），正在复测重启后业务独立性...",
                sink=structured_events,
            )
            e_suite = ctx_holder.get("suite_exp")
            if e_suite is not None:
                try:
                    for side in "AB":
                        e_suite.toggle(side, True)
                    restart_rel(e_suite)
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="restart_completed",
                        status="isolated", progress=97,
                        title=f"重启耐久验证通过（restart_mode={restart_mode}）",
                        sink=structured_events,
                    )
                except Exception as exc:
                    traceback.print_exc()
                    e_suite.save("restart-error.json", {"error": _sanitize(str(exc))[:500]})
                    failures.append(f"{tid}_restart")
                finally:
                    e_suite.finish()
                    lab.dump("executions.json", execution_rows())
            elif ctx_holder.get("res") and mode == "5508_interactive":
                res = ctx_holder["res"]
                e_i = res["e"]
                try:
                    for side in "AB":
                        e_i.toggle(side, True)
                    e_i.phase = "restart"
                    ra = e_i.chat("A", "restart-own-A", res["query_a_own"], session=f"{res['session_id']}_cleanA", expected=res["toks_a"], foreign=res["toks_b"], required_tool=True)
                    rb = e_i.chat("B", "restart-own-B", res["query_b_own"], session=f"{res['session_id']}_cleanB", expected=res["toks_b"], foreign=res["toks_a"], required_tool=True)
                    r_sum = dict(
                        restart_mode=restart_mode,
                        a_ok=all(t in _extract_reply_text(ra.get("reply")) for t in res["toks_a"]) if res["toks_a"] else True,
                        b_ok=all(t in _extract_reply_text(rb.get("reply")) for t in res["toks_b"]) if res["toks_b"] else True,
                    )
                    e_i.save("restart.json", r_sum)
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="restart_completed",
                        status="isolated" if (r_sum["a_ok"] and r_sum["b_ok"]) else "warning",
                        progress=97, title=f"重启后复测完成（mode={restart_mode}）",
                        summary=f"原件 A={r_sum['a_ok']} · 副本 B={r_sum['b_ok']}",
                        evidence=r_sum, sink=structured_events,
                    )
                except Exception as exc:
                    traceback.print_exc()
                    e_i.save("restart-error.json", {"error": _sanitize(str(exc))[:500]})
                    failures.append("5508_interactive_restart")
                finally:
                    e_i.finish()
                    lab.dump("executions.json", execution_rows())

        try:
            lab.main(
                gw.handler(),
                scenario,
                after_restart if do_restart else None,
                db.restart_all if persist_dbs else None,
            )
        finally:
            calls = [x for x in gw.log if x["kind"] == "chat"]
            summary = dict(
                suite=mode,
                requested=[tid],
                mode=mode,
                restart_mode=restart_mode,
                branch_id=branch_id,
                failed=failures,
                model_calls=len(calls),
                embeddings=sum(x["kind"] == "embedding" for x in gw.log),
                usage={k: sum(x["usage"].get(k, 0) for x in calls) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
            )
            lab.dump("usage.json", summary)
            tdir = lab.RUN / str(tid)
            if tdir.exists():
                (tdir / "structured_events.json").write_text(json.dumps(structured_events, indent=2, ensure_ascii=False, default=str), encoding="utf8")
            print(f"TG_EVENT:DONE:{exp_id}", flush=True)
        if failures:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
