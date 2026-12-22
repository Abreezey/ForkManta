"""Multi-option isolation & counterfactual remediation planner grounded in real experiment evidence.

Explicitly distinguishes between:
  - `measured_real_run`: outcomes directly verified by real recorded executions in this run
  - `projected_from_evidence`: counterfactual projections derived from provenance, conflicts, and
    quarantine records (never masquerading as executed results!)
"""
from typing import Any


def _classify_resource_family(item: dict[str, Any]) -> str:
    txt = " ".join([
        str(item.get("policy") or ""),
        str(item.get("decision") or ""),
        str(item.get("key") or ""),
        str(item.get("resource") or ""),
        str(item.get("scope") or ""),
        " ".join(str(x) for x in (item.get("kinds") or [])),
    ]).lower()
    if "qdrant" in txt or "vector" in txt or "knowledge" in txt or "index" in txt or "ltm" in txt:
        return "vector"
    if "memory" in txt or "chat_histor" in txt or "session" in txt:
        return "memory"
    if "bot" in txt or "inbox" in txt or "telegram" in txt:
        return "inbox"
    return "database"


def generate_remediation_options(
    conflicts: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    recovery_plan: dict[str, Any] | None = None,
    recovery_applied: dict[str, Any] | None = None,
    mapping: list[dict[str, Any]] | None = None,
    results: list[dict[str, Any]] | None = None,
    quarantine_queue: list[dict[str, Any]] | None = None,
    resolutions: list[dict[str, Any]] | None = None,
    telemetry_health: dict[str, Any] | None = None,
    source_kind: str = "recorded_ai_run",
) -> dict[str, Any]:
    """Generate 7 concrete, evidence-grounded remediation options & before/after resource diffs."""
    shared = list((conflicts or {}).get("shared") or [])
    unknown = list((conflicts or {}).get("unknown") or (conflicts or {}).get("unresolved") or [])
    q_queue = list(quarantine_queue or [])
    res_list = list(resolutions or [])
    latest_res = {r["item_id"]: r for r in res_list}

    # Count real provenance & recovery stats
    restore = (recovery_plan or {}).get("restore") or {}
    quar = (recovery_plan or {}).get("quarantine") or {}
    replays = list((recovery_plan or {}).get("replays") or [])

    clean_pg = sum(len(x.get("row_ids") or []) for x in (restore.get("pg") or []))
    clean_rm = sum(int(x.get("count") or len(x.get("messages_oldest_first") or [])) for x in (restore.get("redis_memory") or []))
    clean_kv = len(restore.get("redis_kv") or [])
    clean_qd = sum(len(x.get("point_ids") or []) for x in (restore.get("qdrant") or []))
    total_clean = clean_pg + clean_rm + clean_kv + clean_qd

    quar_pg = len(quar.get("pg") or [])
    quar_rm = len(quar.get("redis_memory") or [])
    quar_kv = len(quar.get("redis_kv") or [])
    quar_qd = len(quar.get("qdrant") or [])
    total_quar = quar_pg + quar_rm + quar_kv + quar_qd or len(q_queue)

    tainted_items = [q for q in q_queue if str(q.get("reason") or "").startswith("tainted:")]
    ambig_items = [q for q in q_queue if q.get("status") in ("ambiguous_owner", "ambiguous")]
    ext_items = [q for q in q_queue if q.get("status") in ("external_or_unattributed", "unattributed")]
    insuff_items = [q for q in q_queue if q.get("status") == "insufficient_evidence"]

    resolved_assigned = [r for r in latest_res.values() if r.get("action") in ("assign-A", "assign-B")]
    unresolved_ambig = [q for q in ambig_items if q.get("item_id") not in latest_res]

    affected_sessions = sorted({
        str(x.get("key") or x.get("session_id") or x.get("location"))
        for x in (quar.get("pg") or []) + (quar.get("redis_memory") or []) + q_queue
        if (x.get("key") or x.get("session_id") or x.get("location"))
    })

    # Inspect real recorded phases (e.g. `index-only` in 5508/18825, `22827-inbox` in 005700, `fixed` in all)
    phases_present = {r.get("phase") for r in (results or []) if isinstance(r, dict) and r.get("phase")}
    index_only_leaks = [
        r for r in (results or [])
        if isinstance(r, dict) and r.get("phase") in ("index-only", "fixed")
        and (r.get("seen_in_memory") or r.get("seen_in_reply"))
    ]
    index_only_measured = "index-only" in phases_present or any(
        r.get("phase") == "fixed" and r.get("seen_in_memory") for r in (results or []) if isinstance(r, dict)
    )
    inbox_only_measured = "22827-inbox" in phases_present
    fixed_measured = ("fixed" in phases_present or "22827-fixed" in phases_present or "protected" in phases_present) and (recovery_applied is not None or source_kind == "recorded_public_run")

    # Classify shared resources by family
    by_family = {"database": [], "vector": [], "memory": [], "inbox": []}
    for g in shared:
        pol = g.get("decision") or g.get("policy") or ""
        if pol in ("retain-approved-reporting", "allow-shared-readonly-candidate"):
            continue
        by_family[_classify_resource_family(g)].append(g)

    unhealthy_taps = [
        k for k, v in (telemetry_health or {}).items()
        if isinstance(v, dict) and v.get("healthy") is False
    ]
    aborted_drift = (recovery_applied or {}).get("aborted_mutated") or []

    # Build normalized resource binding diff table
    binding_diffs = []
    for m in (mapping or []):
        binding_diffs.append(dict(
            scope=m.get("scope"),
            side=m.get("side"),
            old=m.get("old"),
            new=m.get("new"),
            kind=m.get("kind") or ("qdrant" if "qdrant" in str(m.get("scope", "")) else "redis" if "redis" in str(m.get("scope", "")) else "postgres"),
        ))
    if not binding_diffs and shared:
        for g in shared:
            pol = g.get("decision") or g.get("policy") or ""
            if pol in ("retain-approved-reporting", "allow-shared-readonly-candidate"):
                continue
            key = g.get("key") or g.get("resource") or "(resource)"
            binding_diffs.append(dict(
                scope=g.get("scope") or "inferred",
                side="B",
                old=key,
                new=f"tg_isolated_b_{key}" if not str(key).startswith("tg_") else key,
                kind=_classify_resource_family(g),
            ))

    uncertain_risks = []
    if unknown:
        uncertain_risks.append(f"{len(unknown)} 个未解析或动态资源绑定需要人工确认")
    if unhealthy_taps:
        uncertain_risks.append(f"审计探针断流/异常: {', '.join(unhealthy_taps)}，期间数据不可自动恢复")
    if aborted_drift:
        uncertain_risks.append(f"{len(aborted_drift)} 项在恢复窗口期发生实时变更已被漂移守卫中止")
    if unresolved_ambig:
        uncertain_risks.append(f"{len(unresolved_ambig)} 项同内容并发歧义数据待人工裁决")

    options = [
        dict(
            id="keep_as_is",
            title="保持现状（对照基线）",
            subtitle="不拆分任何共享资源或会话记忆，保留当前原件与副本共存状态",
            recommended=False,
            evidence_basis="measured_real_run" if ("shared" in phases_present or "22827-shared" in phases_present) else "projected_from_evidence",
            isolates=[],
            binding_changes=[],
            clean_retained=total_clean,
            clean_lost=0,
            polluted_blocked=0,
            residual_leak_risk="high" if shared else "low",
            affected_sessions=affected_sessions,
            unrecovered_items=0,
            quarantined_for_review=0,
            business_impact="存在跨副本抢占、上下文串联与静默覆盖风险（n8n 执行状态仍可能显示成功）",
            uncertain_risks=uncertain_risks,
        ),
        dict(
            id="split_db_only",
            title="仅隔离数据库 / 键值状态 / 业务表",
            subtitle="拆分 PostgreSQL 表、Redis 业务键或 Data Table，但不处理向量知识库与旧会话记忆",
            recommended=False,
            evidence_basis="measured_real_run" if (source_kind == "recorded_public_run" and fixed_measured) else "projected_from_evidence",
            isolates=["database"],
            binding_changes=[b for b in binding_diffs if b["kind"] in ("postgres", "redis", "database")],
            clean_retained=clean_pg + clean_kv,
            clean_lost=clean_rm + clean_qd if (by_family["memory"] or by_family["vector"]) else 0,
            polluted_blocked=quar_pg + quar_kv,
            residual_leak_risk="high" if (by_family["vector"] or by_family["memory"]) else "low",
            affected_sessions=affected_sessions if by_family["memory"] else [],
            unrecovered_items=clean_rm + clean_qd,
            quarantined_for_review=len(ambig_items),
            business_impact="可阻止直接写表/写键覆盖，但若存在共享 Qdrant 或未隔离记忆，跨副本检索与历史泄露仍会持续",
            uncertain_risks=uncertain_risks,
        ),
        dict(
            id="split_vector_only",
            title="仅隔离向量知识库（Qdrant）",
            subtitle="为原件与副本拆分独立向量集合并重建索引，但保留原有共享会话记忆",
            recommended=False,
            evidence_basis="measured_real_run" if index_only_measured else "projected_from_evidence",
            isolates=["vector"],
            binding_changes=[b for b in binding_diffs if b["kind"] in ("qdrant", "vector")],
            clean_retained=clean_qd,
            clean_lost=0,
            polluted_blocked=quar_qd,
            residual_leak_risk="high" if (by_family["memory"] or index_only_leaks) else "medium",
            affected_sessions=affected_sessions,
            unrecovered_items=0,
            quarantined_for_review=quar_qd,
            business_impact=(
                f"实测证伪：仅拆知识库后工具不再返回对方资料，但历史记忆仍将对方标识带入模型（本运行检出 {len(index_only_leaks)} 条历史带出/复述）"
                if index_only_leaks
                else "工具检索侧被隔离，但受污染历史对话仍可能通过记忆节点复发敏感内容"
            ),
            uncertain_risks=uncertain_risks,
        ),
        dict(
            id="split_memory_only",
            title="仅隔离会话记忆（不拆底层业务/向量库）",
            subtitle="拆分 PG/Redis 聊天记忆键，但仍共用向量知识库或共享业务表",
            recommended=False,
            evidence_basis="projected_from_evidence",
            isolates=["memory"],
            binding_changes=[b for b in binding_diffs if b["kind"] in ("memory", "redis", "postgres")],
            clean_retained=clean_rm + clean_pg,
            clean_lost=0,
            polluted_blocked=quar_rm + quar_pg,
            residual_leak_risk="high" if (by_family["vector"] or by_family["database"] or by_family["inbox"]) else "low",
            affected_sessions=affected_sessions,
            unrecovered_items=0,
            quarantined_for_review=quar_rm + quar_pg,
            business_impact="历史对话不再串台，但后续请求仍会从共享知识库/共享业务表重新吸入跨副本污染",
            uncertain_risks=uncertain_risks,
        ),
        dict(
            id="split_all_no_recovery",
            title="全量隔离资源与受影响记忆（清空重置，不迁移历史）",
            subtitle="为所有危险共享资源分配全新独立目标并切断受影响历史会话，跳过历史恢复",
            recommended=False,
            evidence_basis="projected_from_evidence",
            isolates=["inbox", "database", "vector", "memory"],
            binding_changes=binding_diffs,
            clean_retained=0,
            clean_lost=total_clean,
            polluted_blocked=total_quar,
            residual_leak_risk="low" if not unknown else "medium",
            affected_sessions=affected_sessions,
            unrecovered_items=total_clean,
            quarantined_for_review=0,
            business_impact=f"安全性高，但会丢失全部 {total_clean} 条已确认清白的既有记忆/知识库/业务状态，导致原件丢失历史上下文",
            uncertain_risks=uncertain_risks,
        ),
        dict(
            id="full_isolation_selective_recovery",
            title="全量隔离 + 因果选择性恢复（ForkManta 推荐方案）",
            subtitle="隔离全部危险共享并保留获准只读共享，仅恢复经来源归属证明清白的历史数据与被劫持原始请求",
            recommended=True,
            evidence_basis="measured_real_run" if fixed_measured else "projected_from_evidence",
            isolates=["inbox", "database", "vector", "memory"],
            binding_changes=binding_diffs,
            clean_retained=total_clean,
            clean_lost=0,
            polluted_blocked=total_quar,
            residual_leak_risk="low" if (not unknown and not unhealthy_taps and not aborted_drift) else "medium",
            affected_sessions=affected_sessions,
            unrecovered_items=len(aborted_drift),
            quarantined_for_review=total_quar,
            replays_planned=len(replays),
            business_impact=(
                f"兼顾零污染与业务连续性：计划恢复 {total_clean} 条清白记录"
                + (f" + {len(replays)} 次被劫持输入自动重放" if replays else "")
                + f"，保守隔离 {total_quar} 条污染/歧义/外部/证据不足项"
            ),
            uncertain_risks=uncertain_risks,
        ),
        dict(
            id="human_quarantine_handoff",
            title="选择性恢复 + 歧义项人工裁决协同方案",
            subtitle="在推荐方案基础上，将并发歧义与外部来源项交由人工审查并生成可审计 resolved_recovery_plan.json",
            recommended=bool(unresolved_ambig or resolved_assigned),
            evidence_basis="projected_from_evidence" if not resolved_assigned else "operator_resolved_draft",
            isolates=["inbox", "database", "vector", "memory"],
            binding_changes=binding_diffs,
            clean_retained=total_clean + len(resolved_assigned),
            clean_lost=0,
            polluted_blocked=max(0, total_quar - len(resolved_assigned)),
            residual_leak_risk="low" if not unresolved_ambig else "medium",
            affected_sessions=affected_sessions,
            unrecovered_items=len(unresolved_ambig),
            quarantined_for_review=max(0, len(q_queue) - len(latest_res)),
            operator_resolved_count=len(resolved_assigned),
            business_impact=(
                f"已录得 {len(latest_res)} 条人工裁决（其中 {len(resolved_assigned)} 条归入原件/副本恢复草稿），剩余 {max(0, len(q_queue) - len(latest_res))} 项维持安全隔离"
            ),
            uncertain_risks=uncertain_risks,
        ),
    ]

    return dict(
        summary=dict(
            shared_conflict_count=len([g for g in shared if (g.get("decision") or g.get("policy")) not in ("retain-approved-reporting", "allow-shared-readonly-candidate")]),
            approved_readonly_count=len([g for g in shared if (g.get("decision") or g.get("policy")) in ("retain-approved-reporting", "allow-shared-readonly-candidate")]),
            unresolved_count=len(unknown),
            total_clean_recoverable=total_clean,
            total_quarantined=total_quar,
            tainted_count=len(tainted_items),
            ambiguous_count=len(ambig_items),
            external_count=len(ext_items),
            insufficient_count=len(insuff_items),
            replays_planned=len(replays),
            operator_resolutions=len(latest_res),
        ),
        binding_diffs=binding_diffs,
        options=options,
    )
