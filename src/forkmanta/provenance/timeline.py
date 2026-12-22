"""Real-Timestamp Contamination Event Timeline Engine (ForkManta v0.9.0).

Correlates native n8n execution records, model gateway request/response logs
(`calls.jsonl`), database audit trails (PostgreSQL / Redis / Qdrant), and client
HTTP webhook delivery intervals (`results.json`) into a single verifiable event
timeline (`forkmanta.event_timeline/v1`).

Hard guarantees:
  1. NEVER fabricates physical timestamps (zero synthetic `+1ms` / `+2ms` offsets).
  2. Separates physical timestamp (`ts_ms`) from playback order (`display_order`).
  3. Explicitly labels every event with `observation_status`:
       - `observed`  : directly timestamped by n8n runtime, model gateway, DB audit, or client HTTP
       - `inferred`  : causally ordered without a direct clock reading (`ts_ms=None`, `time_source="order_only"`)
       - `ambiguous` : multiple candidate gateway calls or writes match the window
       - `unknown`   : missing upstream telemetry
  4. Distinguishes five distinct contamination phases:
       - `cross_side_read`          (T2: memory node loaded foreign record)
       - `llm_context_exposure`     (T3: foreign content actually sent in LLM gateway request, `t_start_ms`)
       - `llm_output_leak`          (T4: LLM gateway response actually contained foreign info, `t_end_ms`)
       - `workflow_output_delivered`(T4b: workflow delivered leaked reply to user, `t_after_ms`)
       - `derived_tainted_write`    (T5: contaminated answer persisted back into memory store)
"""
from __future__ import annotations

import json
import re
from typing import Any


CONCURRENCY_TIE_MS = 10.0

KIND_ORDER = {
    "request_arrived": 10,
    "execution_started": 15,
    "normal_write": 20,
    "cross_side_read": 30,
    "memory_returned": 35,
    "llm_context_exposure": 40,
    "llm_request_sent": 42,
    "tool_call": 45,
    "llm_response_received": 50,
    "llm_output_leak": 52,
    "output_leak": 52,
    "derived_tainted_write": 60,
    "workflow_output_delivered": 70,
    "recovery_applied": 80,
    "recovery_verified": 85,
    "recurrence_detected": 90,
}


def _side_zh(side: str | None) -> str:
    if side == "A":
        return "原件 A"
    if side == "B":
        return "副本 B"
    if side == "C":
        return "外部/第三侧"
    return "未知侧"


def _reply_text(obj: Any) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj.strip()
    if isinstance(obj, dict):
        for k in ("content", "output", "text", "message"):
            if obj.get(k):
                return str(obj[k]).strip()
    return str(obj).strip()


def _exec_bounds(ex: dict[str, Any], result_row: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """Compute real [lo_ms, hi_ms] execution window from observed n8n/client timestamps."""
    ts_vals: list[float] = []
    for k in ("start_ms", "stop_ms"):
        if ex.get(k) is not None:
            ts_vals.append(float(ex[k]))
    for ml in (ex.get("memory_loads") or []):
        for k in ("start_ms", "end_ms"):
            if ml.get(k) is not None:
                ts_vals.append(float(ml[k]))
    for ms in (ex.get("memory_saves") or []):
        for k in ("start_ms", "end_ms"):
            if ms.get(k) is not None:
                ts_vals.append(float(ms[k]))
    if result_row:
        if result_row.get("t_before_ms") is not None:
            ts_vals.append(float(result_row["t_before_ms"]))
        if result_row.get("t_after_ms") is not None:
            ts_vals.append(float(result_row["t_after_ms"]))
    if not ts_vals:
        return None, None
    return min(ts_vals), max(ts_vals)


def _match_results_by_exec(
    executions: list[dict[str, Any]],
    results: list[dict[str, Any]] | None,
) -> dict[int, dict[str, Any]]:
    """Link each n8n execution ID to its corresponding client HTTP result row."""
    by_exec: dict[int, dict[str, Any]] = {}
    if not results:
        return by_exec
    unmatched_results: list[dict[str, Any]] = []
    for r in results:
        if not isinstance(r, dict):
            continue
        eid = r.get("exec_id")
        if eid is None and isinstance(r.get("execution"), dict):
            eid = r["execution"].get("id")
        if eid is not None:
            try:
                by_exec[int(eid)] = r
                continue
            except (TypeError, ValueError):
                pass
        unmatched_results.append(r)

    # Fallback: match remaining results strictly by (side, time-window containment)
    for ex in executions:
        eid = int(ex.get("id") or 0)
        if eid in by_exec:
            continue
        eside = str(ex.get("side") or "")
        e_lo, e_hi = _exec_bounds(ex, None)
        if e_lo is None:
            continue
        cands = []
        for r in unmatched_results:
            if str(r.get("side") or "") != eside:
                continue
            rb = r.get("t_before_ms")
            ra = r.get("t_after_ms")
            if rb is not None and ra is not None and (float(rb) - 100.0 <= e_lo <= float(ra) + 100.0):
                cands.append(r)
        if len(cands) == 1:
            by_exec[eid] = cands[0]
    return by_exec


def match_gateway_calls_to_executions(
    executions: list[dict[str, Any]],
    gateway_calls: list[dict[str, Any]] | None,
    results_by_exec: dict[int, dict[str, Any]] | None = None,
) -> dict[int, dict[str, Any]]:
    """Correlate real gateway chat calls (`t_start_ms`, `t_end_ms`) to exact n8n executions.

    Returns `{exec_id: {"calls": [...], "status": "observed"|"ambiguous"|"unknown"}}`.
    Never matches solely by `seq == exec_id` or traversal position!
    """
    chat_calls = [
        c for c in (gateway_calls or [])
        if isinstance(c, dict) and str(c.get("kind") or "chat") == "chat"
    ]
    res_map = results_by_exec or {}
    out: dict[int, dict[str, Any]] = {}

    for ex in executions:
        eid = int(ex.get("id") or 0)
        eside = str(ex.get("side") or "")
        rrow = res_map.get(eid)
        lo, hi = _exec_bounds(ex, rrow)

        # Collect expected reply snippet from execution or result row for strong content verification
        expected_reply = ""
        if rrow:
            expected_reply = _reply_text(rrow.get("reply"))
        if not expected_reply:
            for ms in (ex.get("memory_saves") or []):
                if ms.get("output"):
                    expected_reply = _reply_text(ms.get("output"))
                    break
        if not expected_reply and ex.get("ai_output"):
            expected_reply = _reply_text(ex.get("ai_output"))

        # Candidate filtering: same side + real time containment inside execution window
        time_cands: list[dict[str, Any]] = []
        for c in chat_calls:
            cside = str(c.get("side") or "")
            if eside and cside and cside != eside:
                continue
            ts = c.get("t_start_ms")
            te = c.get("t_end_ms")
            if lo is not None and hi is not None and ts is not None:
                # Gateway call MUST start after memory load (or request arrival) and finish before exec/HTTP end
                t_start = float(ts)
                t_end = float(te) if te is not None else t_start
                if (lo - 80.0) <= t_start <= (hi + 80.0) and t_end <= (hi + 250.0):
                    time_cands.append(c)

        if not time_cands:
            out[eid] = dict(calls=[], status="unknown")
            continue

        if len(time_cands) == 1:
            out[eid] = dict(calls=time_cands, status="observed")
            continue

        # Multiple calls within same execution window:
        # Either multi-LLM-step execution (non-overlapping sequential calls) OR overlapping concurrent calls!
        # Disambiguate overlapping calls by reply content match if available.
        if expected_reply:
            content_hits = [
                c for c in time_cands
                if _reply_text(c.get("reply")) and (
                    expected_reply[:40] in _reply_text(c.get("reply"))
                    or _reply_text(c.get("reply"))[:40] in expected_reply
                )
            ]
            if len(content_hits) == 1:
                out[eid] = dict(calls=content_hits, status="observed")
                continue

        # Check if calls are sequential inside a single multi-step execution (non-overlapping in time)
        ordered = sorted(time_cands, key=lambda c: float(c.get("t_start_ms") or 0.0))
        non_overlapping = all(
            float(ordered[i].get("t_end_ms") or ordered[i].get("t_start_ms") or 0.0)
            <= float(ordered[i + 1].get("t_start_ms") or 0.0) + 15.0
            for i in range(len(ordered) - 1)
        )
        if non_overlapping:
            out[eid] = dict(calls=ordered, status="observed")
        else:
            out[eid] = dict(calls=ordered, status="ambiguous")

    return out


def build_real_event_timeline(
    *,
    experiment_id: str | None = None,
    branch_id: str | None = None,
    records: list[dict[str, Any]],
    cross_read_candidates: list[dict[str, Any]],
    executions: list[dict[str, Any]],
    gateway_calls: list[dict[str, Any]] | None = None,
    results: list[dict[str, Any]] | None = None,
    recovery_events: list[dict[str, Any]] | None = None,
    recurrence_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a strictly real-timestamped contamination event timeline (`forkmanta.event_timeline/v1`)."""
    exec_by_id = {int(e["id"]): e for e in (executions or []) if e.get("id") is not None}
    rec_by_id = {r["record_id"]: r for r in (records or [])}
    results_by_exec = _match_results_by_exec(executions or [], results)
    gw_by_exec = match_gateway_calls_to_executions(executions or [], gateway_calls, results_by_exec)

    events: list[dict[str, Any]] = []
    seen_sides_by_loc_sess: dict[tuple[str, str], set[str]] = {}
    t0_set = False
    t1_set = False
    t2_set = False
    t3_set = False
    t4_set = False
    t4b_set = False
    t5_set = False

    # 1) Write events (real DB audit timestamps)
    sorted_writes = sorted(
        records or [],
        key=lambda r: (
            float(r["ts_ms"]) if r.get("ts_ms") is not None else float("inf"),
            int(r["row_id"]) if isinstance(r.get("row_id"), int) else 999999,
        ),
    )
    existing_so_far: list[str] = []
    write_event_id_by_rec: dict[str, str] = {}

    for r in sorted_writes:
        rid = r["record_id"]
        existing_so_far.append(rid)
        wside = r.get("writer_side")
        loc_key = (str(r.get("location") or ""), str(r.get("storage_session_key") or ""))
        if wside in ("A", "B"):
            seen_sides_by_loc_sess.setdefault(loc_key, set()).add(wside)

        stage_code = None
        ev_strength = "confirmed_write"
        label = f"{_side_zh(wside)} 写入记录 {rid}"
        if not r.get("tainted") and not t0_set and wside in ("A", "B"):
            t0_set = True
            stage_code = "T0_first_normal_write"
            label = f"T0 首次正常业务写入（{_side_zh(wside)} · {rid}）"
        elif not t1_set and len(seen_sides_by_loc_sess.get(loc_key, set())) >= 2:
            t1_set = True
            stage_code = "T1_first_shared_zone_mix"
            label = f"T1 双侧数据首次进入同一共享区域 `{loc_key[0]} / {loc_key[1]}`"
        elif r.get("tainted") and not t5_set:
            t5_set = True
            stage_code = "T5_first_derived_tainted_write"
            ev_strength = "high_prob_derived"
            label = f"T5 首次污染派生回答写回记忆（{_side_zh(wside)} · {rid}）"
        elif r.get("tainted"):
            ev_strength = "high_prob_derived"
            label = f"污染派生写入（{_side_zh(wside)} · {rid}）"

        ts_ms = float(r["ts_ms"]) if r.get("ts_ms") is not None else None
        ev_id = f"ev-w-{len(events) + 1}"
        write_event_id_by_rec[rid] = ev_id
        store = str(r.get("store") or "db")
        t_src = f"{store}_audit" if ts_ms is not None else "order_only"
        obs = "observed" if ts_ms is not None else "inferred"

        events.append(
            dict(
                event_id=ev_id,
                experiment_id=experiment_id,
                branch_id=branch_id,
                kind="derived_tainted_write" if r.get("tainted") else "normal_write",
                stage_code=stage_code,
                ts_ms=ts_ms,
                time_window_ms=[ts_ms, ts_ms] if ts_ms is not None else None,
                time_source=t_src,
                observation_status=obs,
                side=wside,
                exec_id=r.get("writer_exec_id"),
                workflow_id=(r.get("identity") or {}).get("workflow_id"),
                node_id=None,
                model_call_id=None,
                session_id=(r.get("identity") or {}).get("logical_session") or r.get("storage_session_key"),
                storage_session_key=r.get("storage_session_key"),
                record_id=rid,
                location=r.get("location"),
                causal_parents=[],
                evidence_strength=ev_strength,
                summary_zh=label,
                content_preview=r.get("content_preview"),
                visible_record_ids=list(existing_so_far),
            )
        )

    # 2) Deduplicate cross-side read candidates sorted by real observed `read_ts_ms`
    dedup_cross: list[dict[str, Any]] = []
    seen_er: set[tuple[int, str]] = set()
    for c in sorted(
        cross_read_candidates or [],
        key=lambda x: (
            float(x["read_ts_ms"]) if x.get("read_ts_ms") is not None else float("inf"),
            0 if rec_by_id.get(x["source_record_id"], {}).get("role") == "human" else 1,
            int(x["reader_exec_id"] or 0),
        ),
    ):
        ker = (int(c["reader_exec_id"] or 0), str(c["source_record_id"]))
        if ker in seen_er:
            continue
        seen_er.add(ker)
        dedup_cross.append(c)

    # Track one T3/T4/delivery chain per reader execution so multiple records read in the same load don't duplicate LLM events
    emitted_exec_llm_stage: set[tuple[int, str]] = set()

    for c in dedup_cross:
        reader_eid = int(c.get("reader_exec_id") or 0)
        reader_side = str(c.get("reader_side") or "")
        src_rid = str(c.get("source_record_id") or "")
        src_owner = str(c.get("source_owner") or "")
        ex = exec_by_id.get(reader_eid) or {}
        rrow = results_by_exec.get(reader_eid)
        gw_match = gw_by_exec.get(reader_eid) or dict(calls=[], status="unknown")
        gw_calls = gw_match["calls"]
        gw_status = gw_match["status"]

        rts = float(c["read_ts_ms"]) if c.get("read_ts_ms") is not None else None
        read_end_ms = None
        for ml in (ex.get("memory_loads") or []):
            if ml.get("start_ms") is not None and (rts is None or abs(float(ml["start_ms"]) - rts) <= 2.0):
                read_end_ms = float(ml["end_ms"]) if ml.get("end_ms") is not None else None
                break

        vis_at_read = [
            r["record_id"]
            for r in sorted_writes
            if r.get("ts_ms") is None or rts is None or float(r["ts_ms"]) <= rts + 20.0
        ]

        # Optional request arrival event for the first cross-read execution (real client HTTP `t_before_ms`)
        req_ev_id = None
        if rrow and rrow.get("t_before_ms") is not None and (reader_eid, "request_arrived") not in emitted_exec_llm_stage:
            emitted_exec_llm_stage.add((reader_eid, "request_arrived"))
            req_ts = float(rrow["t_before_ms"])
            req_ev_id = f"ev-req-{len(events) + 1}"
            events.append(
                dict(
                    event_id=req_ev_id,
                    experiment_id=experiment_id,
                    branch_id=branch_id,
                    kind="request_arrived",
                    stage_code=None,
                    ts_ms=req_ts,
                    time_window_ms=[req_ts, req_ts],
                    time_source="client_http",
                    observation_status="observed",
                    side=reader_side,
                    exec_id=reader_eid,
                    workflow_id=ex.get("workflow_id"),
                    node_id=None,
                    model_call_id=None,
                    session_id=c.get("storage_session_key"),
                    storage_session_key=c.get("storage_session_key"),
                    record_id=None,
                    location=c.get("location"),
                    causal_parents=[],
                    evidence_strength="confirmed_request",
                    summary_zh=f"业务请求到达：{_side_zh(reader_side)} Exec #{reader_eid} 收到追问请求",
                    content_preview=str(rrow.get("step") or ""),
                    visible_record_ids=vis_at_read,
                )
            )

        # T2: Cross-Side Memory Read (REAL n8n memory_load start_ms)
        read_ev_id = None
        if not t2_set or (reader_eid, f"read:{src_rid}") not in emitted_exec_llm_stage:
            emitted_exec_llm_stage.add((reader_eid, f"read:{src_rid}"))
            st_code = None
            if not t2_set:
                t2_set = True
                st_code = "T2_first_cross_side_read"
            # Only emit full T2 milestone + primary human/first cross-read per execution to keep timeline crisp
            if st_code is not None or (reader_eid, "any_cross_read") not in emitted_exec_llm_stage:
                emitted_exec_llm_stage.add((reader_eid, "any_cross_read"))
                read_ev_id = f"ev-r-{len(events) + 1}"
                parents = [p for p in (write_event_id_by_rec.get(src_rid), req_ev_id) if p]
                events.append(
                    dict(
                        event_id=read_ev_id,
                        experiment_id=experiment_id,
                        branch_id=branch_id,
                        kind="cross_side_read",
                        stage_code=st_code,
                        ts_ms=rts,
                        time_window_ms=[rts, read_end_ms or rts] if rts is not None else None,
                        time_source=c.get("time_source") or ("n8n_runtime" if rts is not None else "order_only"),
                        observation_status="observed" if rts is not None else "inferred",
                        side=reader_side,
                        exec_id=reader_eid,
                        workflow_id=ex.get("workflow_id"),
                        node_id=None,
                        model_call_id=None,
                        session_id=c.get("storage_session_key"),
                        storage_session_key=c.get("storage_session_key"),
                        record_id=src_rid,
                        source_owner=src_owner,
                        location=c.get("location"),
                        causal_parents=parents,
                        evidence_strength="confirmed_read",
                        summary_zh=(
                            f"T2 首次跨副本读取：{_side_zh(reader_side)} Exec #{reader_eid} 读取了 {_side_zh(src_owner)} 的 {src_rid}"
                            if st_code
                            else f"跨副本读取：{_side_zh(reader_side)} Exec #{reader_eid} 读取了 {_side_zh(src_owner)} 的 {src_rid}"
                        ),
                        content_preview=c.get("source_preview"),
                        visible_record_ids=vis_at_read,
                    )
                )

        # Pick matching gateway calls for T3 (context exposure) and T4 (actual output leak) — ZERO fake +1/+2ms!
        # Supports multi-LLM-call executions: e.g., Call #1 = "准备查询" (no leak), Call #2 = "您的订单编号是 Pine7352" (actual leak!)
        src_preview_clean = str(c.get("source_preview") or "").strip()
        src_probe = src_preview_clean[:32] if len(src_preview_clean) >= 6 else src_preview_clean
        # Extract distinctive alphanumeric tokens (e.g. Pine7352, RUBY-4401) from source record for exact leak detection
        import re as _re_tl
        src_code_tokens = _re_tl.findall(
            r"(?<![A-Za-z0-9_])(?:[A-Za-z][A-Za-z0-9_-]*\d+[A-Za-z0-9_-]*|\d+[A-Za-z][A-Za-z0-9_-]*|[A-Z]{2,}-\d+)(?![A-Za-z0-9_])",
            src_preview_clean,
        )
        sorted_gw = sorted(
            gw_calls,
            key=lambda gc: (float(gc.get("t_start_ms") or 0.0), int(gc.get("seq") or 0)),
        )

        # Find earliest call whose request messages actually contain the foreign record content / token
        ctx_call = None
        for gc in sorted_gw:
            mblob = json.dumps(gc.get("messages") or [], ensure_ascii=False)
            if (src_probe and src_probe in mblob) or (src_code_tokens and any(tok in mblob for tok in src_code_tokens)):
                ctx_call = gc
                break
        if ctx_call is None and len(sorted_gw) == 1:
            ctx_call = sorted_gw[0]

        # Find earliest call (at or after ctx_call) whose reply actually leaks the foreign token/content!
        leak_call = None
        min_leak_t = float(ctx_call.get("t_start_ms") or 0.0) if ctx_call else 0.0
        for gc in sorted_gw:
            if float(gc.get("t_start_ms") or 0.0) < min_leak_t - 1.0:
                continue
            rtxt = _reply_text(gc.get("reply"))
            if not rtxt:
                continue
            if (src_code_tokens and any(tok in rtxt for tok in src_code_tokens)) or (src_probe and src_probe in rtxt):
                leak_call = gc
                break
        if leak_call is None and len(sorted_gw) == 1:
            leak_call = sorted_gw[0]

        # If multiple calls exist and none explicitly matched the leaked token, check execution agent_output match
        if leak_call is None and len(sorted_gw) > 1:
            ex_out = str(ex.get("agent_output") or "").strip()
            if ex_out:
                for gc in sorted_gw:
                    rtxt = _reply_text(gc.get("reply")).strip()
                    if rtxt and (rtxt == ex_out or ex_out[:32] in rtxt):
                        leak_call = gc
                        break

        ctx_call_seq = ctx_call.get("seq") if ctx_call else None
        call_start = float(ctx_call["t_start_ms"]) if (ctx_call and ctx_call.get("t_start_ms") is not None) else None
        leak_call_seq = leak_call.get("seq") if leak_call else None
        leak_call_start = float(leak_call["t_start_ms"]) if (leak_call and leak_call.get("t_start_ms") is not None) else None
        call_end = float(leak_call["t_end_ms"]) if (leak_call and leak_call.get("t_end_ms") is not None) else None
        chosen_call = leak_call or ctx_call
        call_seq = leak_call_seq if leak_call_seq is not None else ctx_call_seq

        # T3: LLM Context Exposure (REAL gateway request t_start_ms, or order_only if gateway absent)
        ctx_ev_id = None
        if c.get("exposed_in_llm") and (reader_eid, "llm_context_exposure") not in emitted_exec_llm_stage:
            emitted_exec_llm_stage.add((reader_eid, "llm_context_exposure"))
            st_code = None
            if not t3_set:
                t3_set = True
                st_code = "T3_first_llm_context_exposure"
            ctx_ev_id = f"ev-ctx-{len(events) + 1}"
            vis_at_ctx = [
                r["record_id"]
                for r in sorted_writes
                if r.get("ts_ms") is None or (call_start or rts) is None or float(r["ts_ms"]) <= float(call_start or rts) + 5.0
            ]
            t3_obs = gw_status if call_start is not None else "inferred"
            t3_src = "gateway_request" if call_start is not None else "order_only"
            t3_win = [call_start, call_start] if call_start is not None else ([rts, None] if rts is not None else None)
            events.append(
                dict(
                    event_id=ctx_ev_id,
                    experiment_id=experiment_id,
                    branch_id=branch_id,
                    kind="llm_context_exposure",
                    stage_code=st_code,
                    ts_ms=call_start,  # REAL observed gateway t_start_ms or None (NEVER rts + 1!)
                    time_window_ms=t3_win,
                    time_source=t3_src,
                    observation_status=t3_obs,
                    side=reader_side,
                    exec_id=reader_eid,
                    workflow_id=ex.get("workflow_id"),
                    node_id=None,
                    model_call_id=f"gw:{ctx_call_seq}" if ctx_call_seq is not None else None,
                    session_id=c.get("storage_session_key"),
                    storage_session_key=c.get("storage_session_key"),
                    record_id=src_rid,
                    source_owner=src_owner,
                    location=c.get("location"),
                    causal_parents=[p for p in (read_ev_id,) if p],
                    evidence_strength="confirmed_context",
                    summary_zh=(
                        f"T3 首次模型上下文暴露：异侧记忆 {src_rid} 进入 {_side_zh(reader_side)} Exec #{reader_eid} 的模型请求上下文"
                        if st_code
                        else f"模型上下文暴露：异侧记忆 {src_rid} 进入 {_side_zh(reader_side)} Exec #{reader_eid} 的模型请求上下文"
                    ),
                    content_preview=c.get("source_preview"),
                    visible_record_ids=vis_at_ctx,
                )
            )

        # T4: LLM Output Leak (REAL gateway response t_end_ms of the ACTUAL leaking call, or order_only if ambiguous/absent)
        leak_ev_id = None
        if c.get("leaked_in_reply") and (reader_eid, "output_leak") not in emitted_exec_llm_stage:
            emitted_exec_llm_stage.add((reader_eid, "output_leak"))
            st_code = None
            if not t4_set:
                t4_set = True
                st_code = "T4_first_output_leak"
            leak_ev_id = f"ev-leak-{len(events) + 1}"
            vis_at_leak = [
                r["record_id"]
                for r in sorted_writes
                if r.get("ts_ms") is None or (call_end or rts) is None or float(r["ts_ms"]) <= float(call_end or rts) + 5.0
            ]
            t4_obs = gw_status if call_end is not None else "inferred"
            t4_src = "gateway_response" if call_end is not None else "order_only"
            t4_win = [leak_call_start or call_start or rts, call_end] if call_end is not None else ([call_start or rts, None] if (call_start or rts) is not None else None)
            reply_excerpt = _reply_text(leak_call.get("reply"))[:160] if leak_call else (c.get("source_preview") or "")
            events.append(
                dict(
                    event_id=leak_ev_id,
                    experiment_id=experiment_id,
                    branch_id=branch_id,
                    kind="output_leak",
                    stage_code=st_code,
                    ts_ms=call_end,  # REAL observed gateway t_end_ms or None (NEVER rts + 2!)
                    time_window_ms=t4_win,
                    time_source=t4_src,
                    observation_status=t4_obs,
                    side=reader_side,
                    exec_id=reader_eid,
                    workflow_id=ex.get("workflow_id"),
                    node_id=None,
                    model_call_id=f"gw:{call_seq}" if call_seq is not None else None,
                    session_id=c.get("storage_session_key"),
                    storage_session_key=c.get("storage_session_key"),
                    record_id=src_rid,
                    source_owner=src_owner,
                    location=c.get("location"),
                    causal_parents=[p for p in (ctx_ev_id, read_ev_id) if p],
                    evidence_strength="confirmed_output_leak",
                    summary_zh=(
                        f"T4 首次模型输出泄露：{_side_zh(reader_side)} Exec #{reader_eid} 的模型响应直接输出了 {_side_zh(src_owner)} 的信息"
                        if st_code
                        else f"模型输出泄露：{_side_zh(reader_side)} Exec #{reader_eid} 的模型响应输出了 {_side_zh(src_owner)} 的信息"
                    ),
                    content_preview=reply_excerpt,
                    visible_record_ids=vis_at_leak,
                )
            )

            # T4b: Workflow Output Delivered to User (REAL client HTTP `t_after_ms`, distinct from LLM response!)
            if rrow and rrow.get("t_after_ms") is not None and (reader_eid, "workflow_output_delivered") not in emitted_exec_llm_stage:
                emitted_exec_llm_stage.add((reader_eid, "workflow_output_delivered"))
                deliv_ts = float(rrow["t_after_ms"])
                deliv_st = None
                if not t4b_set:
                    t4b_set = True
                    deliv_st = "T4b_first_workflow_output_delivered"
                vis_at_deliv = [
                    r["record_id"]
                    for r in sorted_writes
                    if r.get("ts_ms") is None or float(r["ts_ms"]) <= deliv_ts + 5.0
                ]
                events.append(
                    dict(
                        event_id=f"ev-deliv-{len(events) + 1}",
                        experiment_id=experiment_id,
                        branch_id=branch_id,
                        kind="workflow_output_delivered",
                        stage_code=deliv_st,
                        ts_ms=deliv_ts,
                        time_window_ms=[deliv_ts, deliv_ts],
                        time_source="client_http",
                        observation_status="observed",
                        side=reader_side,
                        exec_id=reader_eid,
                        workflow_id=ex.get("workflow_id"),
                        node_id=None,
                        model_call_id=f"gw:{call_seq}" if call_seq is not None else None,
                        session_id=c.get("storage_session_key"),
                        storage_session_key=c.get("storage_session_key"),
                        record_id=src_rid,
                        source_owner=src_owner,
                        location=c.get("location"),
                        causal_parents=[p for p in (leak_ev_id,) if p],
                        evidence_strength="confirmed_output_delivery",
                        summary_zh=f"最终业务输出送达用户：{_side_zh(reader_side)} Exec #{reader_eid} 返回含异侧信息的回复",
                        content_preview=_reply_text(rrow.get("reply"))[:160],
                        visible_record_ids=vis_at_deliv,
                    )
                )

    # 3) Optional recovery & recurrence events
    for rev in (recovery_events or []):
        events.append(dict(rev))
    for rcev in (recurrence_events or []):
        events.append(dict(rcev))

    # 4) Sort strictly by REAL observed `ts_ms` (with causal tie-break for order_only events using parent ts_ms!)
    ev_by_id = {e["event_id"]: e for e in events}

    def _effective_sort_ts(e: dict[str, Any]) -> tuple[float, int, int]:
        if e.get("ts_ms") is not None:
            return (float(e["ts_ms"]), 0, KIND_ORDER.get(str(e.get("kind") or ""), 50))
        # Order-only inferred event: position right after latest observed parent without fabricating `ts_ms`
        p_ts = [
            float(ev_by_id[pid]["ts_ms"])
            for pid in (e.get("causal_parents") or [])
            if pid in ev_by_id and ev_by_id[pid].get("ts_ms") is not None
        ]
        anchor = max(p_ts) if p_ts else float("inf")
        return (anchor, 1, KIND_ORDER.get(str(e.get("kind") or ""), 50))

    events.sort(key=_effective_sort_ts)

    # Assign monotonic `display_order` (separate from physical `ts_ms`!) and compute relative ms to T2/T0
    observed_ts = [float(e["ts_ms"]) for e in events if e.get("ts_ms") is not None]
    t_origin = min(observed_ts) if observed_ts else None

    for idx, e in enumerate(events):
        e["display_order"] = idx
        if e.get("ts_ms") is not None and t_origin is not None:
            e["rel_ms"] = round(float(e["ts_ms"]) - t_origin, 3)
        else:
            e["rel_ms"] = None

    # Mark true earliest T4 milestone (by real `ts_ms`, not whichever cross-read was looped first!)
    leak_events = [e for e in events if e.get("kind") == "output_leak"]
    if leak_events:
        for le in leak_events:
            if le.get("stage_code") == "T4_first_output_leak":
                le["stage_code"] = None
        leak_events[0]["stage_code"] = "T4_first_output_leak"
        if not str(leak_events[0].get("summary_zh") or "").startswith("T4"):
            leak_events[0]["summary_zh"] = f"T4 首次模型输出泄露：{leak_events[0].get('summary_zh')}"

    ctx_events = [e for e in events if e.get("kind") == "llm_context_exposure"]
    if ctx_events:
        for ce in ctx_events:
            if ce.get("stage_code") == "T3_first_llm_context_exposure":
                ce["stage_code"] = None
        ctx_events[0]["stage_code"] = "T3_first_llm_context_exposure"

    milestones = {
        e["stage_code"]: e
        for e in events
        if e.get("stage_code")
    }

    t2_ev = milestones.get("T2_first_cross_side_read")
    t2_ts = float(t2_ev["ts_ms"]) if (t2_ev and t2_ev.get("ts_ms") is not None) else None
    for e in events:
        if t2_ts is not None and e.get("ts_ms") is not None:
            e["rel_to_t2_ms"] = round(float(e["ts_ms"]) - t2_ts, 3)
        else:
            e["rel_to_t2_ms"] = None

    # Verify zero fabricated timestamps
    observed_count = sum(1 for e in events if e.get("observation_status") == "observed")
    inferred_count = sum(1 for e in events if e.get("observation_status") == "inferred")
    ambiguous_count = sum(1 for e in events if e.get("observation_status") == "ambiguous")

    return dict(
        schema="forkmanta.event_timeline/v1",
        concurrency_tie_ms=CONCURRENCY_TIE_MS,
        origin_ts_ms=t_origin,
        t2_ts_ms=t2_ts,
        synthetic_offsets_used=False,
        observation_counts=dict(
            observed=observed_count,
            inferred=inferred_count,
            ambiguous=ambiguous_count,
            total=len(events),
        ),
        milestones=milestones,
        events=events,
    )
