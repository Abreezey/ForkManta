"""Real Node-Level Execution Path Coverage & Unreached-Path Diagnostics (ForkManta v0.6.0).

Decodes native n8n SQLite `execution_data` (via `forkmanta.adapters.n8n_trace.unflatted`) and
cross-checks against LLM gateway logs (`calls.jsonl`) and physical DB audits to answer:
  - Which exact original workflow nodes actually executed, succeeded, errored, or were skipped?
  - Which IF / Switch branch was taken at runtime?
  - Did execution actually reach the target AI Agent, LLM, memory, and tool nodes?
  - If the target business path was NOT reached, WHY did execution stop, and which input field
    or routing constraint explains it?
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

from ..adapters.n8n_trace import unflatted


def _short_type(ntype: str) -> str:
    return str(ntype or "").split(".")[-1]


def _preview_json(obj: Any, limit: int = 180) -> str:
    if obj is None:
        return ""
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        s = str(obj)
    return s[:limit] + ("…" if len(s) > limit else "")


def _extract_run_data_from_sqlite(
    sqlite_path: Path,
    workflow_id_to_side: dict[str, str],
    min_exec_id: int = 0,
) -> list[dict[str, Any]]:
    """Read real per-execution node-level runData from native n8n SQLite store."""
    if not sqlite_path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        with sqlite3.connect(sqlite_path.as_uri() + "?mode=ro", uri=True) as con:
            rows = con.execute(
                "SELECT e.id, e.workflowId, e.status, e.startedAt, e.stoppedAt, d.data "
                "FROM execution_entity e LEFT JOIN execution_data d ON e.id = d.executionId "
                "WHERE e.id > ? ORDER BY e.id",
                (min_exec_id,),
            ).fetchall()
    except Exception:
        return []

    for eid, wf_id, status, started_at, stopped_at, raw_data in rows:
        side = workflow_id_to_side.get(str(wf_id))
        if workflow_id_to_side and side is None:
            continue
        node_details: dict[str, dict[str, Any]] = {}
        exec_order: list[str] = []
        last_node: str | None = None
        top_error: str | None = None
        if raw_data:
            try:
                decoded = unflatted(raw_data)
                res_data = (decoded.get("resultData") or {}) if isinstance(decoded, dict) else {}
                last_node = res_data.get("lastNodeExecuted")
                err_obj = res_data.get("error")
                if isinstance(err_obj, dict):
                    top_error = str(err_obj.get("message") or err_obj.get("description") or "")[:240]
                run_data = res_data.get("runData") or {}
                if isinstance(run_data, dict):
                    # Sort nodes chronologically by startTime
                    ordered_items = []
                    for nname, runs in run_data.items():
                        if not isinstance(runs, list) or not runs:
                            continue
                        first_r = runs[0] if isinstance(runs[0], dict) else {}
                        st_ms = first_r.get("startTime") or 0
                        ordered_items.append((st_ms, str(nname), runs))
                    ordered_items.sort(key=lambda x: x[0])

                    for _, nname, runs in ordered_items:
                        exec_order.append(nname)
                        err_msg = None
                        branch_hits: list[int] = []
                        total_items = 0
                        total_ms = 0
                        out_preview = ""
                        in_preview = ""
                        for r in runs:
                            if not isinstance(r, dict):
                                continue
                            total_ms += int(r.get("executionTime") or 0)
                            if r.get("error"):
                                e = r["error"]
                                err_msg = str(e.get("message") if isinstance(e, dict) else e)[:240]
                            if not in_preview and r.get("inputOverride"):
                                in_preview = _preview_json(r.get("inputOverride"))
                            data_block = r.get("data") or {}
                            if isinstance(data_block, dict):
                                for ch, groups in data_block.items():
                                    if not isinstance(groups, list):
                                        continue
                                    for b_idx, grp in enumerate(groups):
                                        if isinstance(grp, list) and len(grp) > 0:
                                            if ch == "main" and b_idx not in branch_hits:
                                                branch_hits.append(b_idx)
                                            total_items += len(grp)
                                            if not out_preview:
                                                first_item = grp[0]
                                                out_preview = _preview_json(
                                                    first_item.get("json") if isinstance(first_item, dict) and "json" in first_item else first_item
                                                )
                        node_details[nname] = dict(
                            node=nname,
                            runs_count=len(runs),
                            status="error" if err_msg else "success",
                            error=err_msg,
                            execution_time_ms=total_ms,
                            branch_hits=branch_hits,
                            output_items=total_items,
                            input_preview=in_preview,
                            output_preview=out_preview,
                        )
            except Exception as ex:
                top_error = top_error or f"trace_decode_error: {ex}"

        out.append(
            dict(
                exec_id=int(eid),
                workflow_id=str(wf_id),
                side=side or "unknown",
                status=str(status or ""),
                started_at=str(started_at or ""),
                stopped_at=str(stopped_at or ""),
                last_node_executed=last_node,
                error=top_error,
                executed_nodes=exec_order,
                node_details=node_details,
            )
        )
    return out


def analyze_execution_coverage(
    *,
    original_workflow: dict[str, Any],
    sqlite_path: Path | None = None,
    workflow_id_to_side: dict[str, str] | None = None,
    min_exec_id: int = 0,
    adaptation_report: dict[str, Any] | None = None,
    input_schema: dict[str, Any] | None = None,
    chat_calls_count: int = 0,
    pg_rows_observed: int = 0,
    redis_writes_observed: int = 0,
    qdrant_points_observed: int = 0,
    round_turns: list[dict[str, Any]] | None = None,
    pre_extracted_executions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute real node-level execution coverage, branch hits, and actionable unreached diagnostics."""
    executions = (
        list(pre_extracted_executions)
        if pre_extracted_executions is not None
        else (
            _extract_run_data_from_sqlite(sqlite_path, workflow_id_to_side or {}, min_exec_id=min_exec_id)
            if sqlite_path
            else []
        )
    )

    orig_nodes = [
        n for n in (original_workflow.get("nodes") or [])
        if _short_type(n.get("type", "")) != "stickyNote"
    ]
    by_name = {str(n.get("name") or ""): n for n in orig_nodes}

    adapt_a = (adaptation_report or {}).get("A") if isinstance(adaptation_report, dict) and "A" in (adaptation_report or {}) else (adaptation_report or {})
    stub_map = {str(s.get("node")): s for s in ((adapt_a or {}).get("stubbed_components") or [])}
    adapt_map = {str(a.get("node")): a for a in ((adapt_a or {}).get("adapted_components") or [])}

    # Aggregate node execution statistics across all executions
    node_stats: dict[str, dict[str, Any]] = {}
    for ex in executions:
        for nname, det in (ex.get("node_details") or {}).items():
            if nname == "__tg_event_ingress":
                continue
            cur = node_stats.setdefault(
                nname,
                dict(
                    node=nname,
                    executed_count=0,
                    success_count=0,
                    error_count=0,
                    errors=[],
                    branch_hits=set(),
                    sides=set(),
                    last_output_preview="",
                    total_ms=0,
                ),
            )
            cur["executed_count"] += int(det.get("runs_count") or 1)
            if det.get("status") == "error":
                cur["error_count"] += 1
                if det.get("error") and det["error"] not in cur["errors"]:
                    cur["errors"].append(det["error"])
            else:
                cur["success_count"] += 1
            for b in (det.get("branch_hits") or []):
                cur["branch_hits"].add(int(b))
            if ex.get("side"):
                cur["sides"].add(str(ex["side"]))
            if det.get("output_preview"):
                cur["last_output_preview"] = det["output_preview"]
            cur["total_ms"] += int(det.get("execution_time_ms") or 0)

    executed_original_nodes: list[str] = []
    skipped_original_nodes: list[str] = []
    error_nodes: list[dict[str, Any]] = []
    branch_coverage: list[dict[str, Any]] = []
    node_coverage_map: dict[str, dict[str, Any]] = {}

    agent_nodes_total: list[str] = []
    agent_nodes_hit: list[str] = []
    memory_nodes_total: list[str] = []
    memory_nodes_hit: list[str] = []
    llm_nodes_total: list[str] = []
    llm_nodes_hit: list[str] = []
    tool_nodes_total: list[str] = []
    tool_nodes_hit: list[str] = []
    mocked_tools: list[str] = []
    bypassed_nodes: list[str] = []
    bypassed_passthrough_nodes: list[str] = []

    for n in orig_nodes:
        nm = str(n.get("name") or "")
        ntype = str(n.get("type") or "")
        st = _short_type(ntype)
        stat = node_stats.get(nm)
        stub = stub_map.get(nm)
        adap = adapt_map.get(nm)

        if st in ("agent", "chainLlm", "chainRetrievalQa"):
            agent_nodes_total.append(nm)
        elif st in ("memoryPostgresChat", "memoryRedisChat", "memoryBufferWindow"):
            memory_nodes_total.append(nm)
        elif st.startswith(("lmChat", "lmOllama", "lmOpenAi")):
            llm_nodes_total.append(nm)
        elif st.endswith("Tool") or st in ("toolVectorStore", "toolCalculator", "toolThink", "mcpClientTool"):
            tool_nodes_total.append(nm)

        is_bypassed = bool(
            stub and stub.get("action") in (
                "bypass_external_subnode",
                "disable_external_side_effect",
                "disabled_off_path",
                "disable_secondary_trigger",
            )
        )
        if is_bypassed:
            bypassed_nodes.append(nm)
            comp_status = "bypassed_passthrough"
        elif stub and stub.get("action") == "redirect_to_mock_tool":
            mocked_tools.append(nm)
            comp_status = "mock_controlled"
        elif adap:
            comp_status = str(adap.get("component_status") or "local_isolated")
        else:
            comp_status = "native_executed"

        # v0.7.0 HONEST COVERAGE CONTRACT:
        # Disabled/bypassed n8n nodes still emit pass-through entries in `runData`.
        # NEVER count bypassed nodes as executed business nodes in numerator OR clamp >100%!
        if is_bypassed:
            if stat:
                bypassed_passthrough_nodes.append(nm)
            exec_state = "bypassed_passthrough"
            detailed_state = "bypassed_passthrough"
        elif stat:
            executed_original_nodes.append(nm)
            if nm in agent_nodes_total:
                agent_nodes_hit.append(nm)
            if nm in memory_nodes_total:
                memory_nodes_hit.append(nm)
            if nm in llm_nodes_total:
                llm_nodes_hit.append(nm)
            if nm in tool_nodes_total:
                tool_nodes_hit.append(nm)
            if stat["error_count"] > 0:
                error_nodes.append(dict(node=nm, short_type=st, errors=stat["errors"], count=stat["error_count"]))
            exec_state = "error" if stat["error_count"] > 0 else ("mocked" if comp_status == "mock_controlled" else "executed")
            detailed_state = (
                "error"
                if stat["error_count"] > 0
                else (
                    "mock_controlled"
                    if comp_status == "mock_controlled"
                    else ("local_isolated" if comp_status == "local_isolated" else "native_executed")
                )
            )
        else:
            skipped_original_nodes.append(nm)
            exec_state = "skipped"
            detailed_state = "skipped_unreached" if executions else "insufficient_evidence"

        bh = sorted(stat["branch_hits"]) if (stat and not is_bypassed) else []
        if st in ("if", "switch", "filter"):
            branch_coverage.append(
                dict(
                    node=nm,
                    short_type=st,
                    executed=bool(stat and not is_bypassed),
                    branches_hit=bh,
                    hit_true=(0 in bh),
                    hit_false=(1 in bh),
                    status_zh=(
                        "命中真分支 + 假分支" if (0 in bh and 1 in bh)
                        else "仅命中真分支 (True)" if 0 in bh
                        else "仅命中假分支 (False)" if 1 in bh
                        else ("已执行但无分支输出" if (stat and not is_bypassed) else "未执行")
                    ),
                )
            )

        node_coverage_map[nm] = dict(
            node=nm,
            type=ntype,
            short_type=st,
            exec_state=exec_state,
            detailed_state=detailed_state,
            component_status=comp_status,
            is_bypassed=is_bypassed,
            passthrough_observed=bool(is_bypassed and stat),
            executed_count=0 if is_bypassed else (stat["executed_count"] if stat else 0),
            passthrough_count=(stat["executed_count"] if (is_bypassed and stat) else 0),
            error_count=0 if is_bypassed else (stat["error_count"] if stat else 0),
            errors=[] if is_bypassed else (stat["errors"] if stat else []),
            branch_hits=bh,
            sides=sorted(stat["sides"]) if stat else [],
            total_ms=0 if is_bypassed else (stat["total_ms"] if stat else 0),
            last_output_preview="" if is_bypassed else (stat["last_output_preview"] if stat else ""),
        )

    # Determine whether target business path was genuinely reached!
    has_agent_design = len(agent_nodes_total) > 0
    llm_actually_called = chat_calls_count > 0 or len(llm_nodes_hit) > 0 or any(
        bool(t.get("llm_called")) for t in (round_turns or [])
    )
    agent_reached = len(agent_nodes_hit) > 0
    memory_reached = len(memory_nodes_hit) > 0 or pg_rows_observed > 0 or redis_writes_observed > 0

    if has_agent_design:
        target_business_reached = bool(agent_reached and llm_actually_called and not (len(error_nodes) > 0 and not llm_actually_called))
    else:
        target_business_reached = bool(executed_original_nodes and (pg_rows_observed > 0 or redis_writes_observed > 0 or qdrant_points_observed > 0))

    # Build actionable diagnostics ("为什么没有运行到这里")
    diagnostics: list[dict[str, Any]] = []
    for err in error_nodes:
        joined = " ; ".join(err["errors"])
        field_hint = None
        if input_schema:
            nf = (input_schema.get("node_to_fields") or {}).get(err["node"]) or []
            if nf:
                field_hint = nf[0]
        diagnostics.append(
            dict(
                code="node_execution_error",
                severity="error",
                node=err["node"],
                field=field_hint,
                title=f"节点「{err['node']}」执行报错",
                detail=joined[:260],
                suggestion=(
                    f"检查入口输入字段 `{field_hint}` 是否满足表达式要求，或在输入编辑器中补充该字段后重试。"
                    if field_hint
                    else "查看该节点报错信息与输入数据结构，确认所需字段已完整传入。"
                ),
            )
        )

    # Detect upstream `Set` nodes that omit `includeOtherFields: true` and drop `$json.*` fields
    # required by downstream IF/Agent nodes (a real-world n8n v3.4 authoring pitfall seen in 19100!).
    for n in orig_nodes:
        if _short_type(n.get("type", "")) != "set":
            continue
        snm = str(n.get("name") or "")
        if snm not in node_stats:
            continue
        sp = n.get("parameters") or {}
        if sp.get("includeOtherFields") is True or sp.get("mode") == "raw":
            continue
        assigned = {
            str(a.get("name") or "")
            for a in ((sp.get("assignments") or {}).get("assignments") or [])
            if isinstance(a, dict) and a.get("name")
        }
        # Check if any downstream executed/skipped IF or Agent expects top-level `$json.body` or field not in `assigned`
        dropped_refs: list[tuple[str, str]] = []
        for f in ((input_schema or {}).get("fields") or []):
            for u in (f.get("usages") or []):
                rp = str(u.get("raw_path") or "")
                top_key = rp.split(".")[0] if rp else ""
                unode = str(u.get("node") or "")
                if top_key and top_key not in assigned and "$json." in str(u.get("expression") or ""):
                    if unode != snm and (unode in [b["node"] for b in branch_coverage] or unode in agent_nodes_total):
                        dropped_refs.append((unode, rp))
        if dropped_refs and has_agent_design and not agent_reached:
            dn, drp = dropped_refs[0]
            diagnostics.append(
                dict(
                    code="upstream_set_dropped_fields",
                    severity="error",
                    node=snm,
                    field=drp,
                    title=f"前置节点「{snm}」(Set) 未开启 includeOtherFields，导致下游所需的 `{drp}` 字段被丢弃",
                    detail=f"节点「{snm}」仅输出自身赋值字段（{', '.join(sorted(assigned)[:5])}），清空了上游入口数据；下游「{dn}」读取 `$json.{drp}` 时得到空值，导致未能进入目标 Agent。",
                    suggestion=f"这是原始工作流自身的字段传递缺陷：在 n8n 中为节点「{snm}」启用「Include Other Input Fields」后重新导入测试。",
                )
            )

    if has_agent_design and not agent_reached:
        missed_ifs = [b for b in branch_coverage if b["executed"] and b["hit_false"] and not b["hit_true"]]
        if missed_ifs:
            mif = missed_ifs[0]
            rel_constraints = [
                c for c in ((input_schema or {}).get("routing_constraints") or [])
                if c.get("node") == mif["node"]
            ]
            f_hint = rel_constraints[0].get("field") if rel_constraints else None
            diagnostics.append(
                dict(
                    code="if_branch_missed",
                    severity="warning",
                    node=mif["node"],
                    field=f_hint,
                    title=f"业务路由停在条件节点「{mif['node']}」假分支，未进入目标 Agent",
                    detail="工作流虽返回 success，但输入未满足条件节点要求，请求被分流至旁路/NoOp。",
                    suggestion=(
                        f"请确认输入字段 `{f_hint}` 满足条件（{rel_constraints[0].get('summary')}），修改后一键重测。"
                        if rel_constraints
                        else f"请在右侧输入编辑器中补充「{mif['node']}」所需的路由判断字段。"
                    ),
                )
            )
        else:
            diagnostics.append(
                dict(
                    code="target_agent_not_reached",
                    severity="warning",
                    node=agent_nodes_total[0],
                    field=(input_schema or {}).get("primary_message_field"),
                    title=f"目标 Agent「{agent_nodes_total[0]}」未被触发",
                    detail="本次实测执行未到达主业务 Agent 节点，因此无法给出隔离安全通过结论。",
                    suggestion="检查上游入口字段格式与条件分支输出，或提供一条脱敏真实业务样例 JSON 重新测试。",
                )
            )

    if has_agent_design and agent_reached and not llm_actually_called:
        diagnostics.append(
            dict(
                code="llm_not_called",
                severity="warning",
                node=llm_nodes_total[0] if llm_nodes_total else agent_nodes_total[0],
                field=(input_schema or {}).get("primary_message_field"),
                title="已到达 Agent 但未产生实际模型调用",
                detail="可能由于消息文本字段为空或上游记忆节点提前报错导致模型未被调用。",
                suggestion="检查消息内容字段是否已正确映射并重新运行。",
            )
        )

    if memory_nodes_total and not memory_reached:
        diagnostics.append(
            dict(
                code="memory_not_accessed",
                severity="warning",
                node=memory_nodes_total[0],
                field=(input_schema or {}).get("primary_session_field"),
                title=f"长期记忆节点「{memory_nodes_total[0]}」未产生实际读写",
                detail="记忆节点存在静态配置，但本次运行未观测到有效数据库写入或读取。",
                suggestion="确认会话 ID 表达式所需字段存在且非空，并检查数据库连接权限。",
            )
        )

    # Build MiroFish-style Business Verification Checklist (Section 11.6)
    entry_node = (input_schema or {}).get("entry_node") or (executed_original_nodes[0] if executed_original_nodes else "")
    checklist: list[dict[str, Any]] = [
        dict(
            key="entry",
            label="业务消息入口",
            status="ok" if (entry_node in node_stats or len(executions) > 0) else "missed",
            detail="已触发" if (entry_node in node_stats or len(executions) > 0) else "未触发",
            node=entry_node,
        ),
    ]
    if branch_coverage:
        any_true = any(b["hit_true"] for b in branch_coverage)
        checklist.append(
            dict(
                key="routing",
                label="条件分支路由",
                status="ok" if any_true else "warning",
                detail=branch_coverage[0]["status_zh"],
                node=branch_coverage[0]["node"],
            )
        )
    if agent_nodes_total:
        checklist.append(
            dict(
                key="agent",
                label="目标 AI Agent",
                status="ok" if agent_reached else "missed",
                detail=f"已执行 ({len(agent_nodes_hit)}/{len(agent_nodes_total)})" if agent_reached else "未命中",
                node=agent_nodes_total[0],
            )
        )
    if llm_nodes_total or has_agent_design:
        checklist.append(
            dict(
                key="llm",
                label="真实模型调用",
                status="ok" if llm_actually_called else "missed",
                detail=f"{chat_calls_count} 次调用" if llm_actually_called else "0 次（未调用模型）",
                node=llm_nodes_total[0] if llm_nodes_total else (agent_nodes_total[0] if agent_nodes_total else ""),
            )
        )
    if memory_nodes_total:
        mem_cnt = pg_rows_observed + redis_writes_observed
        checklist.append(
            dict(
                key="memory",
                label="长期记忆存储访问",
                status="ok" if memory_reached else "missed",
                detail=f"已读写（{mem_cnt} 条记录）" if mem_cnt > 0 else ("节点已执行" if memory_nodes_hit else "未观测到读写"),
                node=memory_nodes_total[0],
            )
        )
    if mocked_tools:
        checklist.append(
            dict(
                key="mock_tools",
                label="受控模拟工具",
                status="mocked",
                detail=f"本地模拟 ({len(mocked_tools)} 项)",
                node=mocked_tools[0],
            )
        )
    if bypassed_nodes:
        checklist.append(
            dict(
                key="bypassed",
                label="外部副作用/云端节点",
                status="bypassed",
                detail=f"已安全旁路 ({len(bypassed_nodes)} 项，未验证外部平台)",
                node=bypassed_nodes[0],
            )
        )

    active_non_bypassed_total = max(0, len(orig_nodes) - len(bypassed_nodes))
    executed_non_bypassed_count = len(executed_original_nodes)
    denom_nodes = max(1, active_non_bypassed_total)
    honest_ratio = round(executed_non_bypassed_count / denom_nodes, 3) if active_non_bypassed_total > 0 else 0.0
    state_counts: dict[str, int] = {}
    for nd in node_coverage_map.values():
        ds = str(nd.get("detailed_state") or "insufficient_evidence")
        state_counts[ds] = state_counts.get(ds, 0) + 1

    return dict(
        schema="forkmanta.execution_coverage/v2",
        total_executions=len(executions),
        target_business_reached=target_business_reached,
        agent_reached=agent_reached,
        llm_actually_called=llm_actually_called,
        memory_accessed=memory_reached,
        total_original_nodes=len(orig_nodes),
        active_non_bypassed_total=active_non_bypassed_total,
        executed_non_bypassed_count=executed_non_bypassed_count,
        bypassed_passthrough_count=len(bypassed_passthrough_nodes),
        executed_original_nodes=executed_original_nodes,
        skipped_original_nodes=skipped_original_nodes,
        error_nodes=error_nodes,
        bypassed_nodes=bypassed_nodes,
        bypassed_passthrough_nodes=bypassed_passthrough_nodes,
        mocked_tools=mocked_tools,
        node_coverage_ratio=honest_ratio,
        coverage_label_zh=(
            f"有效节点实测执行 {executed_non_bypassed_count}/{active_non_bypassed_total}"
            + (f"（另有 {len(bypassed_nodes)} 个外部副作用节点禁用旁路）" if bypassed_nodes else "")
            + (f"（{len(skipped_original_nodes)} 个条件未命中）" if skipped_original_nodes else "")
        ),
        node_state_counts=state_counts,
        node_coverage_map=node_coverage_map,
        branch_coverage=branch_coverage,
        resource_access_coverage=dict(
            postgres_rows=pg_rows_observed,
            redis_writes=redis_writes_observed,
            qdrant_points=qdrant_points_observed,
        ),
        llm_coverage=dict(
            chat_calls=chat_calls_count,
            llm_nodes_hit=llm_nodes_hit,
            llm_nodes_total=llm_nodes_total,
        ),
        tool_coverage=dict(
            tools_total=tool_nodes_total,
            tools_hit=tool_nodes_hit,
            mocked_tools=mocked_tools,
            bypassed_tools=[n for n in bypassed_nodes if n in tool_nodes_total],
        ),
        checklist=checklist,
        diagnostics=diagnostics,
        executions=executions,
    )
