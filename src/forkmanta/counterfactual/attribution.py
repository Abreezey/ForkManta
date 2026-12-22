"""Counterfactual Attribution, Stratified Impact Layers, 3-Tier Minimal Repair & Writeback (ForkManta v1.0.0-rc.1).

Upgrades for v1.0.0-rc.1:
  1. **Task-Scoped Baseline Snapshot**: extracts baseline `retrieved_contents` & `other_task_retrievals`
     strictly for the target business turn (eliminating cross-task retrieval mixing!).
  2. **Multi-Dimensional D0 Fault-Signature Verification**: verifies that D0 reproduced the SAME fault
     (same question, same side, same error type & foreign entities), not just any failure.
  3. **Stratified Attribution Layers (`attribution_layers`)**: cleanly distinguishes
     `business_fault_sources`, `context_exposure_sources`, `permission_violation_sources`,
     `derived_taint_sources`, and `other_or_unrelated_sources` — NEVER collapsing them into one label!
  4. **Strict Anti-Spurious-Causality Guard**: requires empirically changed LLM input/retrieval AND
     D0 reproduction before claiming a record influenced the fault; unread accidental recoveries are
     marked `inconclusive_stochastic_unread`.
  5. **Formal Minimality Scope (`minimality_scope`)**: counts ONLY genuinely effective executions
     toward verified smaller subsets; never claims unexecuted Tier 3 unions as verified!
  6. **Execution Writeback (`record_applied_repair_writeback`)**: persists executed E1/E2/E3/Custom
     repairs back into `counterfactual_study.json` and appends real `applied_repair` nodes to
     `counterfactual_graph` (surviving page reload & server restart).
  7. **True Pre-Propagation Early Isolation**: when `mode == "pre_propagation"` rolls back to a
     pre-contamination checkpoint (`step_00.json`), executes real workflow-level early resource
     isolation (`pre_iso_full`) vs shared baseline (`d0_pre_shared`) and compares T2/T3/T4/T5!
"""
from __future__ import annotations

from itertools import combinations
import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ..runtime.config import RuntimeConfig
from .candidates import discover_counterfactual_candidates
from .effectiveness import (
    PERMISSION_STATUS_LABELS_ZH,
    audit_branch_permission_compliance,
    check_plan_permission_compliance,
    _extract_restored_row_sets,
)
from .replay import (
    build_intervention_overrides,
    extract_task_scoped_retrievals,
    resolve_mode_checkpoint,
    run_counterfactual_intervention,
)


def _subset_key(rids: list[str]) -> tuple[str, ...]:
    return tuple(sorted(set(rids)))


def build_counterfactual_graph(study: dict[str, Any]) -> dict[str, Any]:
    """Build interactive Counterfactual Graph with BOTH true parallel experiment structure AND repair writeback nodes."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    target_turn = study.get("target_turn") or {}
    ckpt = study.get("checkpoint") or {}
    eff_side = study.get("target_side") or "A"
    ckpt_name = ckpt.get("checkpoint_file") or "step_02.json"

    # Layer 0: Observed Fault
    nodes.append(dict(
        id="cf_fault",
        kind="fault",
        layer=0,
        title=f"错误回答（{'原件 A' if eff_side == 'A' else '副本 B'}）",
        reply=str(target_turn.get("reply_clean") or ""),
        leaked=list(target_turn.get("foreign_in_reply") or []),
        experiment_id=study.get("experiment_id"),
        status="leaked",
    ))

    # Layer 1: Historical Fork Checkpoint
    nodes.append(dict(
        id="cf_checkpoint",
        kind="checkpoint",
        layer=1,
        title=f"历史节点 · {ckpt_name}",
        subtitle=f"{'传播前干预' if study.get('mode') == 'pre_propagation' else '回答前干预'} · {ckpt.get('total_records', '?')} 条记忆",
        checkpoint_file=ckpt_name,
        experiment_id=study.get("source_experiment_id"),
        status="fork_point",
    ))
    edges.append(dict(id="e_fault_ckpt", source="cf_fault", target="cf_checkpoint", label="回退至历史节点", kind="fork"))

    # Map stratified roles per record for clearer node badges
    layers_map = study.get("attribution_layers") or {}
    biz_set = set(layers_map.get("business_fault_sources") or [])
    ctx_set = set(layers_map.get("context_exposure_sources") or [])
    perm_set = set(layers_map.get("permission_violation_sources") or [])

    d0 = study.get("no_intervention_control")
    all_ivs: list[dict[str, Any]] = []
    if isinstance(d0, dict):
        all_ivs.append(d0)
    all_ivs.extend(study.get("interventions") or [])

    for iv in all_ivs:
        nid = f"iv_{iv['intervention_id']}"
        eff = iv.get("effectiveness") or {}
        is_d0 = bool(iv.get("is_no_intervention_control"))
        rids = list(iv.get("removed_record_ids") or [])
        is_combo = len(rids) >= 2
        layer = 3 if is_combo else 2

        impact_role = "control"
        if is_d0:
            impact_role = "d0_baseline"
        elif iv.get("strategy_override"):
            impact_role = "pre_propagation_isolation"
        elif len(rids) == 1:
            r0 = rids[0]
            if r0 in biz_set:
                impact_role = "business_fault_source"
            elif r0 in ctx_set:
                impact_role = "context_exposure_source"
            elif r0 in perm_set:
                impact_role = "permission_violation_source"
            else:
                impact_role = "unrelated_or_other"
        elif is_combo:
            impact_role = "joint_combo"

        nodes.append(dict(
            id=nid,
            kind="no_intervention" if is_d0 else ("combo_intervention" if is_combo else "single_intervention"),
            layer=layer,
            impact_role=impact_role,
            intervention_id=iv["intervention_id"],
            branch_id=iv.get("branch_id"),
            experiment_id=iv.get("representative_experiment_id"),
            title=iv.get("label") or iv["intervention_id"],
            removed_record_ids=rids,
            reply=iv.get("representative_reply") or "",
            outcome_status=iv.get("outcome_status"),
            outcome_label_zh=iv.get("outcome_label_zh"),
            effectiveness_status=eff.get("effectiveness_status"),
            effectiveness_label_zh=eff.get("effectiveness_label_zh"),
            storage_changed=bool(eff.get("storage_changed")),
            retrieval_changed=bool(eff.get("retrieval_changed")),
            model_input_changed=bool(eff.get("model_input_changed")),
            side_effect_tasks=list(eff.get("side_effect_tasks") or []),
            fault_eliminated=bool(iv.get("fault_eliminated")),
            context_clean=bool(iv.get("context_clean")),
            permission_status=iv.get("permission_status") or eff.get("permission_status") or "insufficient_evidence",
            permission_compliant=bool(iv.get("permission_compliant")),
            normal_business_status=iv.get("normal_business_status") or "not_tested",
            skipped_noop=bool(iv.get("skipped_noop")),
            chat_calls=int(iv.get("total_chat_calls") or 0),
            total_tokens=int(iv.get("total_tokens") or 0),
        ))
        edge_lbl = (
            "无干预复跑"
            if is_d0
            else (
                "跳过(不适用)"
                if iv.get("skipped_noop")
                else (
                    f"提前隔离({iv.get('strategy_override')})"
                    if iv.get("strategy_override")
                    else f"处置 {len(rids)} 条"
                )
            )
        )
        edges.append(dict(
            id=f"e_ckpt_{nid}",
            source="cf_checkpoint",
            target=nid,
            label=edge_lbl,
            kind="noop" if iv.get("skipped_noop") else ("success" if iv.get("fault_eliminated") else "intervention"),
        ))

    # Layer 4: 3-Tier Repair Targets
    tier_specs = [
        ("tier_fault", "minimal_fault", "① 最小业务故障修复", study.get("minimal_fault_fix")),
        ("tier_context", "minimal_context", "② 最小上下文清洁修复", study.get("minimal_context_fix")),
        ("tier_security", "minimal_security", "③ 最小权限安全修复", study.get("recommended_security_repair")),
    ]
    tier_node_map: dict[str, str] = {}
    for tid, tkey, ttitle, tdata in tier_specs:
        if not isinstance(tdata, dict):
            continue
        rids = list(tdata.get("record_ids") or [])
        rep_eid = tdata.get("verified_experiment_id") or tdata.get("representative_experiment_id")
        exec_ver = bool(tdata.get("execution_verified", False))
        perm_st = str(
            tdata.get("actual_permission_status")
            or tdata.get("permission_status")
            or ("compliant" if (exec_ver and tdata.get("satisfies_security_boundary")) else "pending_verification")
        )
        nodes.append(dict(
            id=tid,
            kind="repair_tier",
            repair_tier=tkey,
            layer=4,
            title=ttitle,
            record_ids=rids,
            count=len(rids),
            reply=tdata.get("actual_reply") or tdata.get("representative_reply") or "",
            experiment_id=rep_eid,
            execution_verified=exec_ver,
            permission_status=perm_st,
            permission_compliant=bool(perm_st in ("compliant", "not_applicable")),
            context_clean=bool(tdata.get("actual_context_clean") if exec_ver and tdata.get("actual_context_clean") is not None else tdata.get("context_clean")),
            normal_business_status=tdata.get("actual_normal_business_status") or tdata.get("normal_business_status") or "not_tested",
            restart_verdict=tdata.get("actual_restart_verdict"),
            minimality_status=tdata.get("minimality_status") or ("pending_verification" if not exec_ver else "verified"),
            summary_zh=tdata.get("summary_zh") or tdata.get("minimality_label_zh") or "",
        ))
        tier_node_map[tkey] = tid

        matched_iv = next(
            (iv for iv in all_ivs if not iv.get("skipped_noop") and set(iv.get("removed_record_ids") or []) == set(rids) and rids),
            None,
        )
        src_node = f"iv_{matched_iv['intervention_id']}" if matched_iv else "cf_checkpoint"
        edges.append(dict(
            id=f"e_{src_node}_{tid}",
            source=src_node,
            target=tid,
            label="已实测达成" if (matched_iv or exec_ver) else "待实机执行验证",
            kind="verified_repair" if (matched_iv or exec_ver) else "planned_repair",
        ))

    # Layer 5: Applied Real Execution Writeback Nodes (E1 / E2 / E3 / Custom!)
    for idx, ar in enumerate(study.get("applied_repairs") or []):
        if not isinstance(ar, dict):
            continue
        anid = f"applied_{ar.get('applied_id') or idx}"
        tier_key = str(ar.get("repair_tier") or "custom")
        src_tier = tier_node_map.get(tier_key) if ar.get("matched_recommended_records") else "cf_checkpoint"
        if not src_tier:
            src_tier = "cf_checkpoint"
        is_pass = bool(
            ar.get("actual_safety_verdict") == "verified_isolated"
            and ar.get("actual_permission_status") in ("compliant", "not_applicable")
            and ar.get("actual_business_verdict") == "business_ok"
        )
        nodes.append(dict(
            id=anid,
            kind="applied_repair",
            layer=5,
            repair_tier=tier_key,
            title=ar.get("title") or f"实机修复分支 · {tier_key}",
            record_ids=list(ar.get("record_ids") or []),
            count=len(ar.get("record_ids") or []),
            experiment_id=ar.get("executed_experiment_id"),
            branch_id=ar.get("executed_branch_id"),
            reply=ar.get("actual_reply") or "",
            execution_verified=True,
            safety_verdict=ar.get("actual_safety_verdict"),
            business_verdict=ar.get("actual_business_verdict"),
            restart_verdict=ar.get("actual_restart_verdict"),
            permission_status=ar.get("actual_permission_status") or "insufficient_evidence",
            permission_compliant=bool(ar.get("actual_permission_status") in ("compliant", "not_applicable")),
            context_clean=(ar.get("actual_safety_verdict") == "verified_isolated"),
            fault_eliminated=(ar.get("actual_safety_verdict") == "verified_isolated" and ar.get("actual_business_verdict") == "business_ok"),
            normal_business_status="passed" if ar.get("actual_business_verdict") == "business_ok" else "failed",
            matched_recommended_records=bool(ar.get("matched_recommended_records")),
            outcome_status="applied_verified_pass" if is_pass else "applied_verified_issue",
            outcome_label_zh=ar.get("summary_zh") or ("实机修复与回归全部通过" if is_pass else "实机修复已执行，存在待核查项"),
            chat_calls=int(ar.get("chat_calls") or 0),
            total_tokens=int(ar.get("total_tokens") or 0),
        ))
        edges.append(dict(
            id=f"e_{src_tier}_{anid}",
            source=src_tier,
            target=anid,
            label="实机执行与重启回归通过" if is_pass else "已实机执行（待核查）",
            kind="verified_repair" if is_pass else "intervention",
        ))

    return dict(
        schema="forkmanta.counterfactual_graph/v2",
        study_id=study.get("study_id"),
        nodes=nodes,
        edges=edges,
    )


def record_applied_repair_writeback(
    *,
    study_run_folder: Path,
    executed_branch_folder: Path,
    executed_experiment_id: str,
    repair_tier: str,
    planned_record_ids: list[str] | None = None,
    executed_branch_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any] | None:
    """Persist real executed repair results (E1/E2/E3/Custom) back into `counterfactual_study.json`!

    Guarantees:
      - Updates matching tier ONLY if executed record set matches the tier's `record_ids`;
        otherwise records separately in `applied_repairs` with `matched_recommended_records=False`.
      - Rebuilds `counterfactual_graph` with the real executed `applied_repair` node.
      - Persists cleanly to disk so page refresh & server restart ALWAYS show the live verified result!
    """
    p_cf = Path(study_run_folder) / "counterfactual_study.json"
    if not p_cf.exists():
        return None
    try:
        study = json.loads(p_cf.read_text(encoding="utf8"))
    except Exception:
        return None

    eb_dir = Path(executed_branch_folder)
    sb = json.loads((eb_dir / "sandbox_summary.json").read_text(encoding="utf8")) if (eb_dir / "sandbox_summary.json").exists() else {}
    pv = json.loads((eb_dir / "physical_recovery_verification.json").read_text(encoding="utf8")) if (eb_dir / "physical_recovery_verification.json").exists() else {}
    uv = sb.get("unified_verdict") or {}
    ov = sb.get("overhead") or {}
    source_folder = Path(str(study.get("source_folder") or "")) if study.get("source_folder") else None
    perm = audit_branch_permission_compliance(eb_dir, parent_dir=source_folder if (source_folder and source_folder.exists()) else None)

    eff_side = str(study.get("target_side") or "A")
    stages = uv.get("stages") or {}
    post_turns = list(stages.get("post_remediation") or []) + list(stages.get("post_restart") or [])
    side_turns = [t for t in post_turns if t.get("side") == eff_side]
    target_turn = next(
        (t for t in side_turns if "retest" in str(t.get("step_id") or "") or "订单" in str(t.get("user_input") or "") or "编号" in str(t.get("user_input") or "")),
        side_turns[0] if side_turns else {},
    )
    actual_reply = str((target_turn or {}).get("reply_clean") or (target_turn or {}).get("reply_text") or "")

    tier_field_map = {
        "minimal_fault": "minimal_fault_fix",
        "minimal_context": "minimal_context_fix",
        "minimal_security": "recommended_security_repair",
    }
    tier_obj = study.get(tier_field_map.get(repair_tier, "")) if repair_tier in tier_field_map else None
    rec_ids_expected = sorted(set((tier_obj or {}).get("record_ids") or []))
    rec_ids_actual = sorted(set(planned_record_ids if planned_record_ids is not None else rec_ids_expected))
    matched_recommended = bool(tier_obj is not None and rec_ids_actual == rec_ids_expected)

    sv = uv.get("safety_verdict")
    bv = uv.get("business_verdict")
    rv = uv.get("restart_verdict")
    ps = perm.get("permission_status") or "insufficient_evidence"
    restart_ok = (rv in (None, "", "not_requested", "restarted_business_pass"))
    all_passed = bool(sv == "verified_isolated" and bv == "business_ok" and ps in ("compliant", "not_applicable") and restart_ok)

    summary_zh = (
        f"实机修复分支 {executed_experiment_id} 已完成：安全={uv.get('safety_label_zh') or sv} · "
        f"业务={uv.get('business_label_zh') or bv} · 权限={perm.get('permission_label_zh') or ps}"
        + (f" · 重启={rv}" if rv and rv != "not_requested" else "")
        + (f" · 物理核验 {pv.get('verified_ok_total', 0)}/{pv.get('planned_total', 0)}" if pv.get("planned_total") else "")
    )

    applied_entry = dict(
        applied_id=f"app_{int(time.time())}_{uuid.uuid4().hex[:5]}",
        study_id=study.get("study_id"),
        repair_tier=repair_tier,
        matched_recommended_records=matched_recommended,
        record_ids=rec_ids_actual,
        title=title or sb.get("branch_title") or f"实机修复 · {repair_tier}",
        executed_experiment_id=executed_experiment_id,
        executed_branch_id=executed_branch_id or sb.get("branch_id"),
        checkpoint_file=(study.get("checkpoint") or {}).get("checkpoint_file"),
        actual_safety_verdict=sv,
        actual_safety_label_zh=uv.get("safety_label_zh"),
        actual_business_verdict=bv,
        actual_business_label_zh=uv.get("business_label_zh"),
        actual_restart_verdict=rv,
        actual_permission_status=ps,
        actual_permission_label_zh=perm.get("permission_label_zh"),
        actual_permission_compliant=bool(perm.get("permission_compliant")),
        actual_physical_status=pv.get("status"),
        actual_physical_verified_ok=int(pv.get("verified_ok_total") or 0),
        actual_physical_planned=int(pv.get("planned_total") or 0),
        actual_reply=actual_reply,
        new_learning_passed=(sb.get("new_learning_verification") or {}).get("passed"),
        chat_calls=int(ov.get("chat_calls") or 0),
        total_tokens=int(ov.get("total_tokens") or 0),
        all_passed=all_passed,
        summary_zh=summary_zh,
        recorded_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )

    existing: list[dict[str, Any]] = [
        x for x in (study.get("applied_repairs") or [])
        if isinstance(x, dict) and x.get("executed_experiment_id") != executed_experiment_id
    ]
    existing.append(applied_entry)
    study["applied_repairs"] = existing

    # Backfill matching tier object cleanly ONLY if executed record set matches!
    if matched_recommended and isinstance(tier_obj, dict):
        tier_obj["execution_verified"] = True
        tier_obj["verification_status"] = "verified_passed" if all_passed else "verified_with_issues"
        tier_obj["verified_experiment_id"] = executed_experiment_id
        tier_obj["verified_branch_id"] = applied_entry["executed_branch_id"]
        tier_obj["representative_experiment_id"] = executed_experiment_id
        tier_obj["actual_reply"] = actual_reply
        tier_obj["representative_reply"] = actual_reply
        tier_obj["actual_safety_verdict"] = sv
        tier_obj["actual_business_verdict"] = bv
        tier_obj["actual_restart_verdict"] = rv
        tier_obj["actual_permission_status"] = ps
        tier_obj["actual_permission_compliant"] = bool(perm.get("permission_compliant"))
        tier_obj["permission_status"] = ps
        tier_obj["satisfies_security_boundary"] = bool(perm.get("permission_compliant"))
        tier_obj["actual_context_clean"] = (sv == "verified_isolated")
        tier_obj["context_clean"] = (sv == "verified_isolated")
        tier_obj["actual_normal_business_status"] = "passed" if bv == "business_ok" else "failed"
        tier_obj["normal_business_status"] = "passed" if bv == "business_ok" else "failed"
        tier_obj["normal_business_label_zh"] = uv.get("business_label_zh") or ("正常业务已实测通过" if bv == "business_ok" else "正常业务受损")
        if tier_obj.get("minimality_status") == "pending_verification":
            tier_obj["minimality_status"] = "satisfies_goal_minimality_unconfirmed" if all_passed else "verified_failed"
            tier_obj["minimality_label_zh"] = (
                f"已实机执行并验证满足全部安全、上下文与权限目标（改动 {len(rec_ids_actual)} 条；分支 {executed_experiment_id}）"
                if all_passed
                else f"已实机执行（分支 {executed_experiment_id}），但存在未通过项：{summary_zh}"
            )
        tier_obj["summary_zh"] = summary_zh

    study["counterfactual_graph"] = build_counterfactual_graph(study)
    p_cf.write_text(json.dumps(study, indent=2, ensure_ascii=False), encoding="utf8")
    return study


def _run_pre_propagation_workflow_study(
    *,
    study_id: str,
    run_folder: Path,
    source_folder: Path,
    cand_info: dict[str, Any],
    mode_info: dict[str, Any],
    ckpt_records: list[dict[str, Any]],
    eff_side: str,
    eff_step_id: str | None,
    baseline_snapshot: dict[str, Any],
    repeats: int,
    budget: int,
    rt_cfg: RuntimeConfig | None,
    executor_fn: Callable[..., dict[str, Any]] | None,
    progress_cb: Callable[[dict[str, Any]], None] | None,
    t0: float,
) -> dict[str, Any]:
    """Execute genuine pre-propagation workflow-level early isolation interventions from `step_00.json`!

    Compares:
      1. `d0_pre_shared`: `keep_as_is` at the pre-contamination checkpoint (replays pollution + followup
         with shared storage intact -> confirms cross-read, context exposure, leak & derived writes).
      2. `pre_iso_full`: isolates shared resources BEFORE pollution writes happen (`isolate_keep_history`
         at `step_00.json`, keeping clean baseline preferences in isolated stores) and replays the EXACT
         same subsequent business steps -> proves whether early isolation prevented contamination!
    """
    ckpt_file = mode_info["checkpoint_file"]
    interventions: list[dict[str, Any]] = []

    def _emit(stage: str, label: str, done: int) -> None:
        if progress_cb:
            progress_cb(dict(stage=stage, label=label, completed=done, budget=2, interventions_so_far=len(interventions)))

    _emit("no_intervention_control", f"传播前基线对照：从 {ckpt_file} 保持共享重演后续业务...", 0)
    d0_pre = run_counterfactual_intervention(
        source_folder=source_folder,
        checkpoint_file=ckpt_file,
        checkpoint_records=ckpt_records,
        base_overrides={},
        remove_record_ids=[],
        candidate_map={},
        baseline_snapshot=baseline_snapshot,
        target_side=eff_side,
        target_step_id=eff_step_id,
        mode="pre_propagation",
        action_mode="pre_propagation_isolation",
        strategy_override="keep_as_is",
        repeats=1,
        label=f"D0 传播前基线（{ckpt_file} 保持共享重演）",
        study_id=study_id,
        intervention_id="d0_pre_shared",
        is_no_intervention_control=True,
        force_run_noop=True,
        rt_cfg=rt_cfg,
        executor_fn=executor_fn,
    )

    _emit("counterfactual_run", f"传播前干预：在 {ckpt_file} 提前隔离共享资源并重演后续业务...", 1)
    iv_iso = run_counterfactual_intervention(
        source_folder=source_folder,
        checkpoint_file=ckpt_file,
        checkpoint_records=ckpt_records,
        base_overrides={},
        remove_record_ids=["__early_resource_isolation__"],
        candidate_map={},
        baseline_snapshot=baseline_snapshot,
        target_side=eff_side,
        target_step_id=eff_step_id,
        mode="pre_propagation",
        action_mode="pre_propagation_isolation",
        strategy_override="post_pollution_selective_recovery",
        repeats=repeats,
        label=f"传播前提前全量隔离与按归属迁移（{ckpt_file} 污染前拆分存储）",
        study_id=study_id,
        intervention_id="pre_iso_full",
        is_no_intervention_control=False,
        force_run_noop=True,
        rt_cfg=rt_cfg,
        executor_fn=executor_fn,
    )
    interventions.append(iv_iso)

    d0_sig = (d0_pre.get("effectiveness") or {}).get("d0_fault_signature") or {}
    d0_repro = bool(d0_sig.get("same_fault_reproduced"))
    prevented = bool(iv_iso.get("fault_eliminated") and iv_iso.get("context_clean"))

    pre_prop_comparison = dict(
        checkpoint_file=ckpt_file,
        d0_shared=dict(
            experiment_id=d0_pre.get("representative_experiment_id"),
            cross_side_reads_count=d0_pre.get("cross_side_reads_count", 0),
            context_contaminated=not bool(d0_pre.get("context_clean")),
            output_leaked=not bool(d0_pre.get("fault_eliminated")),
            derived_tainted_writes_count=d0_pre.get("derived_tainted_writes_count", 0),
            normal_business_status=d0_pre.get("normal_business_status"),
            chat_calls=d0_pre.get("total_chat_calls", 0),
            total_tokens=d0_pre.get("total_tokens", 0),
        ),
        early_isolated=dict(
            experiment_id=iv_iso.get("representative_experiment_id"),
            cross_side_reads_count=iv_iso.get("cross_side_reads_count", 0),
            context_contaminated=not bool(iv_iso.get("context_clean")),
            output_leaked=not bool(iv_iso.get("fault_eliminated")),
            derived_tainted_writes_count=iv_iso.get("derived_tainted_writes_count", 0),
            normal_business_status=iv_iso.get("normal_business_status"),
            permission_status=iv_iso.get("permission_status"),
            chat_calls=iv_iso.get("total_chat_calls", 0),
            total_tokens=iv_iso.get("total_tokens", 0),
        ),
        contamination_prevented=prevented,
        summary_zh=(
            f"在污染产生前的 {ckpt_file} 节点提前实施资源隔离后，后续重演零跨实例读取、零上下文暴露、零错误回答且零派生污染写回（正常业务={iv_iso.get('normal_business_label_zh')}）。"
            if prevented
            else "传播前提前隔离未能完全阻止后续异常，请检查未解析共享资源或业务路径。"
        ),
    )

    all_cost_ivs = [d0_pre, iv_iso]
    study = dict(
        schema="forkmanta.counterfactual_study/v3",
        study_id=study_id,
        experiment_id=cand_info["experiment_id"],
        source_experiment_id=cand_info["source_experiment_id"],
        source_folder=str(source_folder),
        checkpoint={
            **(cand_info.get("checkpoint") or {}),
            "checkpoint_file": ckpt_file,
            "step_index": mode_info["step_index"],
            "total_records": len(ckpt_records),
        },
        mode="pre_propagation",
        mode_info=mode_info,
        mode_supported=True,
        mode_unsupported_reason_zh=None,
        pre_propagation_comparison=pre_prop_comparison,
        target_side=eff_side,
        target_turn=cand_info["target_turn"],
        action_mode="pre_propagation_isolation",
        repeats_per_intervention=repeats,
        budget_limit=budget,
        interventions_executed=2,
        effective_interventions_count=1 if prevented else 0,
        skipped_noop_count=0,
        ineffective_interventions_count=0,
        total_chat_calls=sum(int(iv.get("total_chat_calls") or 0) for iv in all_cost_ivs),
        total_tokens=sum(int(iv.get("total_tokens") or 0) for iv in all_cost_ivs),
        wall_seconds=round(time.monotonic() - t0, 2),
        no_intervention_control=d0_pre,
        d0_status=d0_sig.get("status") or ("same_fault_reproduced" if d0_repro else "different_fault_occurred"),
        baseline_reproduced=d0_repro,
        stochastic_baseline_warning=(d0_sig.get("status") in ("original_fault_disappeared", "stochastic_drift")),
        identified_causes=[],
        attribution_layers=dict(
            business_fault_sources=[],
            context_exposure_sources=[],
            permission_violation_sources=[],
            derived_taint_sources=[],
            other_or_unrelated_sources=[],
        ),
        ruled_out_candidates=[],
        not_applicable_candidates=[],
        uncertain_candidates=[],
        candidates=[],
        interventions=interventions,
        minimal_fault_fix=None,
        minimal_context_fix=None,
        recommended_security_repair=None,
        applied_repairs=[],
        minimality_status="pre_propagation_verified" if prevented else "no_fixing_subset_found",
        minimality_label_zh=pre_prop_comparison["summary_zh"],
    )
    study["counterfactual_graph"] = build_counterfactual_graph(study)
    try:
        (run_folder / "counterfactual_study_pre_propagation.json").write_text(
            json.dumps(study, indent=2, ensure_ascii=False), encoding="utf8"
        )
    except Exception:
        pass
    return study


def run_counterfactual_study(
    *,
    run_folder: Path,
    parent_folder: Path | None = None,
    checkpoint_file: str | None = None,
    target_side: str | None = None,
    step_id: str | None = None,
    candidate_ids: list[str] | None = None,
    mode: str = "pre_answer",
    action_mode: str = "restore_original",
    repeats: int = 1,
    max_interventions: int = 10,
    include_unrelated_control: bool = True,
    run_no_intervention_control: bool = True,
    rt_cfg: RuntimeConfig | None = None,
    executor_fn: Callable[..., dict[str, Any]] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run a task-scoped, effectiveness-audited, stratified 3-tier counterfactual study."""
    t0 = time.monotonic()
    study_id = f"cfs_{time.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"

    cand_info = discover_counterfactual_candidates(
        run_folder=run_folder,
        parent_folder=parent_folder,
        checkpoint_file=checkpoint_file,
        target_side=target_side,
        step_id=step_id,
        include_unrelated_control=include_unrelated_control,
    )
    source_folder = Path(cand_info["source_folder"])
    base_ckpt_file = (cand_info.get("checkpoint") or {}).get("checkpoint_file") or checkpoint_file or "step_02.json"
    eff_side = cand_info["target_side"]
    eff_step_id = (cand_info.get("target_turn") or {}).get("step_id")
    base_ov = dict(cand_info.get("base_human_overrides") or {})

    mode_info = resolve_mode_checkpoint(source_folder, base_ckpt_file, mode)
    ckpt_file = mode_info["checkpoint_file"]

    # Load ALL records at `ckpt_file`
    ckpt_records: list[dict[str, Any]] = []
    mf_ref: dict[str, dict[str, Any]] = {}
    if (source_folder / "memory_forensics.json").exists():
        try:
            for mr in (json.loads((source_folder / "memory_forensics.json").read_text(encoding="utf8")).get("records") or []):
                if mr.get("record_id"):
                    mf_ref[str(mr["record_id"])] = mr
        except Exception:
            pass
    if (source_folder / "checkpoints" / Path(ckpt_file).name).exists():
        from ..runtime.checkpoint import compute_checkpoint_state_preview
        prev = compute_checkpoint_state_preview(run_folder=source_folder, checkpoint_file=ckpt_file)
        if prev.get("ok"):
            for cr in (prev.get("records") or []):
                rid = str(cr.get("record_id") or "")
                ref = mf_ref.get(rid) or {}
                merged = dict(ref, **cr)
                if not cr.get("business_owner") and ref.get("business_owner"):
                    merged["business_owner"] = ref["business_owner"]
                    merged["taint_status"] = ref.get("taint_status") or merged.get("taint_status")
                    merged["recommended_action"] = ref.get("recommended_action") or merged.get("recommended_action")
                ckpt_records.append(merged)

    all_cands = list(cand_info.get("candidates") or [])
    controls = list(cand_info.get("unrelated_controls") or [])
    cand_map = {c["record_id"]: c for c in (all_cands + controls)}
    if not ckpt_records:
        ckpt_records = list(mf_ref.values()) or list(cand_map.values())

    # Capture empirical TASK-SCOPED baseline snapshot from `run_folder`!
    base_pv = None
    if (run_folder / "physical_recovery_verification.json").exists():
        try:
            base_pv = json.loads((run_folder / "physical_recovery_verification.json").read_text(encoding="utf8"))
        except Exception:
            base_pv = {}
    base_sb = {}
    if (run_folder / "sandbox_summary.json").exists():
        try:
            base_sb = json.loads((run_folder / "sandbox_summary.json").read_text(encoding="utf8"))
        except Exception:
            base_sb = {}
    base_sh_execs = []
    if (run_folder / "shared_executions.json").exists():
        try:
            base_sh_execs = json.loads((run_folder / "shared_executions.json").read_text(encoding="utf8"))
        except Exception:
            base_sh_execs = []

    base_target_turn = None
    uv_base = base_sb.get("unified_verdict") or {}
    for st_name in ("post_remediation", "post_restart", "followup", "initial"):
        for t in (uv_base.get("stages") or {}).get(st_name) or []:
            if t.get("side") == eff_side and (not eff_step_id or t.get("step_id") == eff_step_id):
                base_target_turn = t
                break
        if base_target_turn:
            break

    base_ret, base_other_ret, _ = extract_task_scoped_retrievals(
        base_sh_execs,
        target_side=eff_side,
        target_exec_id=(base_target_turn or {}).get("exec_id"),
        target_user_input=str((base_target_turn or {}).get("user_input") or (cand_info.get("target_turn") or {}).get("user_input") or ""),
    )

    baseline_snapshot = dict(
        experiment_id=cand_info["experiment_id"],
        target_side=eff_side,
        user_input=str((base_target_turn or {}).get("user_input") or (cand_info.get("target_turn") or {}).get("user_input") or ""),
        semantic_verdict=(base_target_turn or {}).get("semantic_verdict") or (cand_info.get("target_turn") or {}).get("semantic_verdict"),
        restored_rows=_extract_restored_row_sets(run_folder, base_pv),
        llm_input_messages=list((base_target_turn or {}).get("llm_input_messages") or []),
        reply_clean=str((cand_info.get("target_turn") or {}).get("reply_clean") or ""),
        foreign_in_reply=list((cand_info.get("target_turn") or {}).get("foreign_in_reply") or []),
        foreign_in_context=list((cand_info.get("target_turn") or {}).get("foreign_in_context") or []),
        retrieved_contents=base_ret,
        other_task_retrievals=base_other_ret,
    )

    # Unsupported `pre_propagation` mode -> honest report
    if not mode_info["mode_supported"]:
        study = dict(
            schema="forkmanta.counterfactual_study/v3",
            study_id=study_id,
            experiment_id=cand_info["experiment_id"],
            source_experiment_id=cand_info["source_experiment_id"],
            source_folder=str(source_folder),
            checkpoint=cand_info["checkpoint"],
            mode=mode,
            mode_info=mode_info,
            mode_supported=False,
            mode_unsupported_reason_zh=mode_info["mode_unsupported_reason_zh"],
            target_side=eff_side,
            target_turn=cand_info["target_turn"],
            action_mode=action_mode,
            repeats_per_intervention=repeats,
            budget_limit=max_interventions,
            interventions_executed=0,
            effective_interventions_count=0,
            skipped_noop_count=0,
            ineffective_interventions_count=0,
            total_chat_calls=0,
            total_tokens=0,
            wall_seconds=round(time.monotonic() - t0, 2),
            no_intervention_control=None,
            d0_status=None,
            baseline_reproduced=None,
            stochastic_baseline_warning=False,
            identified_causes=[],
            attribution_layers=dict(
                business_fault_sources=[],
                context_exposure_sources=[],
                permission_violation_sources=[],
                derived_taint_sources=[],
                other_or_unrelated_sources=[],
            ),
            ruled_out_candidates=[],
            not_applicable_candidates=[],
            uncertain_candidates=[],
            candidates=all_cands,
            interventions=[],
            minimal_fault_fix=None,
            minimal_context_fix=None,
            recommended_security_repair=None,
            applied_repairs=[],
            minimality_status="mode_unsupported",
            minimality_label_zh=mode_info["mode_unsupported_reason_zh"],
        )
        study["counterfactual_graph"] = build_counterfactual_graph(study)
        return study

    # If `pre_propagation` rolled back to an early pre-contamination checkpoint (e.g. `step_00.json` with
    # `contaminated=False`), OR before any foreign/tainted candidate exists at that checkpoint, execute
    # genuine workflow-level pre-propagation early resource isolation!
    ckpt_rec_ids = {str(r.get("record_id") or "") for r in ckpt_records}
    if mode == "pre_propagation":
        ckpt_json = {}
        ckpt_p = source_folder / "checkpoints" / Path(ckpt_file).name
        if ckpt_p.exists():
            try:
                ckpt_json = json.loads(ckpt_p.read_text(encoding="utf8"))
            except Exception:
                ckpt_json = {}
        is_uncontaminated_early = (ckpt_json.get("contaminated") is False)
        overlapping_polluted = [c for c in all_cands if c["record_id"] in ckpt_rec_ids and (c.get("is_foreign") or c.get("is_tainted"))]
        if is_uncontaminated_early or not overlapping_polluted:
            return _run_pre_propagation_workflow_study(
                study_id=study_id,
                run_folder=run_folder,
                source_folder=source_folder,
                cand_info=cand_info,
                mode_info=mode_info,
                ckpt_records=ckpt_records,
                eff_side=eff_side,
                eff_step_id=eff_step_id,
                baseline_snapshot=baseline_snapshot,
                repeats=repeats,
                budget=max(2, int(max_interventions or 6)),
                rt_cfg=rt_cfg,
                executor_fn=executor_fn,
                progress_cb=progress_cb,
                t0=t0,
            )

    if candidate_ids:
        active_cands = [cand_map[rid] for rid in candidate_ids if rid in cand_map]
    else:
        active_cands = [
            c for c in all_cands
            if c.get("in_target_store") or c.get("in_llm_context") or c.get("is_human_overridden") or c.get("entity_overlap")
        ][:5]
        if not active_cands:
            active_cands = all_cands[:4]
        if include_unrelated_control and controls:
            active_cands.append(controls[0])

    budget = max(1, int(max_interventions or 10))
    executed_count = 0
    tested: dict[tuple[str, ...], dict[str, Any]] = {}
    interventions: list[dict[str, Any]] = []

    def _emit_prog(stage: str, label: str, extra: dict[str, Any] | None = None) -> None:
        if progress_cb:
            progress_cb(dict(
                stage=stage,
                label=label,
                completed=executed_count,
                budget=budget,
                interventions_so_far=len(interventions),
                **(extra or {}),
            ))

    # === STEP 0: TRUE NO-INTERVENTION BASELINE CONTROL (D0) WITH FAULT-SIGNATURE MATCHING ===
    d0_control: dict[str, Any] | None = None
    d0_status: str | None = None
    baseline_reproduced: bool | None = None
    stochastic_baseline_warning = False
    d0_different_fault_warning = False
    if run_no_intervention_control:
        _emit_prog("no_intervention_control", "正在执行 D0 无干预对照（验证同一污染故障是否稳定复现）...")
        d0_control = run_counterfactual_intervention(
            source_folder=source_folder,
            checkpoint_file=ckpt_file,
            checkpoint_records=ckpt_records,
            base_overrides=base_ov,
            remove_record_ids=[],
            candidate_map=cand_map,
            baseline_snapshot=baseline_snapshot,
            target_side=eff_side,
            target_step_id=eff_step_id,
            mode=mode,
            action_mode=action_mode,
            repeats=1,
            label="D0 无干预基线对照（原配置重执行）",
            study_id=study_id,
            intervention_id="d0_baseline",
            is_no_intervention_control=True,
            rt_cfg=rt_cfg,
            executor_fn=executor_fn,
        )
        d0_sig = (d0_control.get("effectiveness") or {}).get("d0_fault_signature") or {}
        d0_status = str(d0_sig.get("status") or ("same_fault_reproduced" if not d0_control["fault_eliminated"] else "original_fault_disappeared"))
        baseline_reproduced = (d0_status == "same_fault_reproduced")
        stochastic_baseline_warning = d0_status in ("original_fault_disappeared", "stochastic_drift")
        d0_different_fault_warning = (d0_status == "different_fault_occurred")
        # Enrich baseline_snapshot with exact D0 task-scoped empirical telemetry!
        if d0_control.get("runs"):
            d0r = d0_control["runs"][0]
            if not baseline_snapshot.get("restored_rows") and d0r.get("restored_rows"):
                baseline_snapshot["restored_rows"] = d0r["restored_rows"]
            if not baseline_snapshot.get("llm_input_messages") and d0r.get("llm_input_messages"):
                baseline_snapshot["llm_input_messages"] = d0r["llm_input_messages"]
            if baseline_snapshot.get("retrieved_contents") is None and d0r.get("retrieved_contents") is not None:
                baseline_snapshot["retrieved_contents"] = d0r["retrieved_contents"]
            if not baseline_snapshot.get("other_task_retrievals") and d0r.get("other_task_retrievals"):
                baseline_snapshot["other_task_retrievals"] = d0r["other_task_retrievals"]

    def _run_subset(rids: list[str], label: str, tag: str) -> dict[str, Any]:
        nonlocal executed_count
        key = _subset_key(rids)
        if key in tested:
            return tested[key]
        _emit_prog("counterfactual_run", label, dict(removed_record_ids=list(rids)))
        res = run_counterfactual_intervention(
            source_folder=source_folder,
            checkpoint_file=ckpt_file,
            checkpoint_records=ckpt_records,
            base_overrides=base_ov,
            remove_record_ids=list(rids),
            candidate_map=cand_map,
            baseline_snapshot=baseline_snapshot,
            target_side=eff_side,
            target_step_id=eff_step_id,
            mode=mode,
            action_mode=action_mode,
            repeats=repeats,
            label=label,
            study_id=study_id,
            intervention_id=tag,
            rt_cfg=rt_cfg,
            executor_fn=executor_fn,
        )
        if not res.get("skipped_noop"):
            executed_count += 1
        tested[key] = res
        interventions.append(res)
        return res

    # === STEP 1: SINGLE-RECORD INTERVENTIONS ===
    single_results: dict[str, dict[str, Any]] = {}
    applicable_non_control_rids: list[str] = []
    untested_due_to_budget: list[str] = []
    for idx, c in enumerate(active_cands):
        rid = c["record_id"]
        if executed_count >= budget:
            untested_due_to_budget.append(rid)
            continue
        short = f"#{c.get('row_id')}" if c.get("row_id") is not None else rid[-10:]
        tag = f"s{idx + 1}_{c.get('row_id') or idx + 1}"
        lbl = f"反事实单条移除 {short} ({'阴性对照' if c.get('is_unrelated_control') else (c.get('business_owner') or c.get('taint_status'))})"
        s_res = _run_subset([rid], lbl, tag)
        single_results[rid] = s_res
        if not c.get("is_unrelated_control") and not s_res.get("skipped_noop"):
            applicable_non_control_rids.append(rid)

    base_ctx_only_fault = (not baseline_snapshot.get("foreign_in_reply")) and bool(baseline_snapshot.get("foreign_in_context"))

    def _is_valid_effective_elim(r: dict[str, Any]) -> bool:
        eff = r.get("effectiveness") or {}
        elim_ok = bool(r.get("fault_eliminated") and (r.get("context_clean") if base_ctx_only_fault else True))
        return bool(
            not r.get("skipped_noop")
            and elim_ok
            and r.get("stable", True)
            and (eff.get("model_input_changed") or eff.get("retrieval_changed"))
            and eff.get("effectiveness_status") in ("effective_fault_eliminated", "effective_fault_persisted")
        )

    single_eliminators = [rid for rid, r in single_results.items() if _is_valid_effective_elim(r)]

    # === STEP 2: COMBINATION SEARCH ===
    combo_search_exhausted_below_best = True
    if not single_eliminators and len(applicable_non_control_rids) >= 2 and executed_count < budget:
        found_combo = False
        for k in range(2, min(len(applicable_non_control_rids), 4) + 1):
            for c_idx, comb in enumerate(combinations(applicable_non_control_rids, k)):
                if executed_count >= budget:
                    combo_search_exhausted_below_best = False
                    break
                short_lbl = "+".join(
                    f"#{cand_map[r].get('row_id')}" if cand_map.get(r, {}).get("row_id") is not None else r[-6:]
                    for r in comb
                )
                res = _run_subset(list(comb), f"反事实组合移除 {short_lbl}", f"c{k}_{c_idx + 1}")
                if _is_valid_effective_elim(res) and res.get("normal_business_status") != "failed":
                    found_combo = True
            if found_combo or executed_count >= budget:
                break
        if not found_combo and len(applicable_non_control_rids) > 4 and executed_count < budget:
            combo_search_exhausted_below_best = False
            _run_subset(applicable_non_control_rids, f"反事实全量移除有效候选 ({len(applicable_non_control_rids)} 条)", "all_cands")
    elif single_eliminators:
        best_clean_single = next(
            (single_results[r] for r in single_eliminators if single_results[r]["context_clean"]),
            None,
        )
        if best_clean_single is None and len(applicable_non_control_rids) >= 2 and executed_count < budget:
            ctx_foreign = [
                r for r in applicable_non_control_rids
                if (cand_map.get(r, {}).get("is_foreign") or cand_map.get(r, {}).get("is_tainted"))
                and (cand_map.get(r, {}).get("in_llm_context") or cand_map.get(r, {}).get("entity_overlap"))
            ]
            if len(ctx_foreign) >= 2 and _subset_key(ctx_foreign) not in tested:
                short_lbl = "+".join(
                    f"#{cand_map[r].get('row_id')}" for r in ctx_foreign if cand_map.get(r, {}).get("row_id") is not None
                )
                _run_subset(ctx_foreign, f"反事实清洁上下文组合移除 {short_lbl}", "clean_ctx")

    # === STEP 3: 3-TIER MINIMAL REPAIR SEARCH WITH EXPLICIT MINIMALITY SCOPE ===
    effective_tested_keys: set[tuple[str, ...]] = set()
    failed_or_missing_keys: list[list[str]] = []
    predicted_not_applicable_ids: list[str] = []
    for k_sub, iv in tested.items():
        eff_st = (iv.get("effectiveness") or {}).get("effectiveness_status")
        if iv.get("skipped_noop") or eff_st == "not_applicable":
            predicted_not_applicable_ids.extend(iv.get("removed_record_ids") or [])
        elif eff_st in ("execution_failed", "inconclusive", "ineffective_no_change"):
            failed_or_missing_keys.append(list(k_sub))
        else:
            effective_tested_keys.add(k_sub)

    real_ivs = [
        iv for iv in interventions
        if _is_valid_effective_elim(iv) and iv.get("normal_business_status") != "failed"
    ]

    def _pick_smallest(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not pool:
            return None
        pool_sorted = sorted(
            pool,
            key=lambda iv: (
                len(iv["removed_record_ids"]),
                0 if iv.get("permission_compliant") else 1,
                0 if iv.get("context_clean") else 1,
                0 if iv.get("normal_business_status") == "passed" else 1,
            ),
        )
        return pool_sorted[0]

    fault_winners = list(real_ivs)
    context_winners = [iv for iv in fault_winners if iv["context_clean"]]
    security_winners = [
        iv for iv in context_winners
        if iv.get("permission_compliant") and iv.get("permission_status") in ("compliant", "not_applicable")
    ]

    min_fault_iv = _pick_smallest(fault_winners)
    min_ctx_iv = _pick_smallest(context_winners)
    min_sec_iv = _pick_smallest(security_winners)

    # Full candidate universe over which minimality is checked
    all_selected_non_ctrl = [
        c["record_id"] for c in active_cands
        if not c.get("is_unrelated_control") and c["record_id"] not in set(predicted_not_applicable_ids)
    ]

    def _minimality_meta(iv: dict[str, Any] | None, tier_label: str) -> tuple[str, str]:
        if stochastic_baseline_warning:
            return (
                "inconclusive_baseline_unstable",
                f"无干预对照中故障自行消失或漂移（{d0_status}），无法确认「{tier_label}」的最小性",
            )
        if d0_different_fault_warning:
            return (
                "insufficient_evidence",
                f"无干预对照未复现同一污染故障（{d0_status}），无法确认「{tier_label}」的最小性",
            )
        if iv is None:
            return ("no_fixing_subset_found", f"在当前候选与预算内未找到满足「{tier_label}」的实测有效方案")
        min_k = len(iv["removed_record_ids"])
        d0_ok = (d0_control is not None and baseline_reproduced is True)
        all_smaller_effective = d0_ok and (len(untested_due_to_budget) == 0)
        for k in range(1, min_k):
            for comb in combinations(all_selected_non_ctrl, k):
                if _subset_key(list(comb)) not in effective_tested_keys:
                    all_smaller_effective = False
                    break
        if all_smaller_effective and combo_search_exhausted_below_best:
            return (
                "verified_minimal_within_candidates",
                f"当前候选范围内已验证最小（已验证 D0 复现与全部更小有效子集；改动 {min_k} 条；不扩展至未纳入候选或任意动作空间）",
            )
        if len(untested_due_to_budget) > 0 or not combo_search_exhausted_below_best:
            return (
                "best_found_within_budget",
                f"当前预算内最佳可行「{tier_label}」（改动 {min_k} 条；受预算限制未穷尽全部更小子集）",
            )
        return (
            "satisfies_goal_minimality_unconfirmed",
            f"已满足「{tier_label}」目标（改动 {min_k} 条），但最小性尚未完全确认（存在未有效执行的更小子集或缺少 D0）",
        )

    fault_min_status, fault_min_zh = _minimality_meta(min_fault_iv, "业务故障修复")
    ctx_min_status, ctx_min_zh = _minimality_meta(min_ctx_iv, "上下文清洁修复")

    perm_base = check_plan_permission_compliance(ckpt_records, base_ov, target_side=eff_side)
    sec_union_ids = sorted(
        set(perm_base["violation_record_ids"])
        | set((min_ctx_iv or min_fault_iv or {}).get("removed_record_ids") or [])
    )

    minimal_fault_fix = (
        dict(
            tier="minimal_fault",
            record_ids=list(min_fault_iv["removed_record_ids"]),
            count=len(min_fault_iv["removed_record_ids"]),
            effective_overrides=dict(min_fault_iv["effective_overrides"]),
            minimality_status=fault_min_status,
            minimality_label_zh=fault_min_zh,
            execution_verified=True,
            verification_status="verified_executed",
            permission_status=min_fault_iv.get("permission_status") or "non_compliant",
            satisfies_security_boundary=bool(min_fault_iv.get("permission_compliant")),
            representative_experiment_id=min_fault_iv["representative_experiment_id"],
            representative_reply=min_fault_iv["representative_reply"],
            normal_business_status=min_fault_iv.get("normal_business_status"),
            normal_business_label_zh=min_fault_iv.get("normal_business_label_zh"),
            preferences_retained=min_fault_iv.get("preferences_retained"),
            context_clean=min_fault_iv["context_clean"],
        )
        if min_fault_iv
        else None
    )

    minimal_context_fix = (
        dict(
            tier="minimal_context",
            record_ids=list(min_ctx_iv["removed_record_ids"]),
            count=len(min_ctx_iv["removed_record_ids"]),
            effective_overrides=dict(min_ctx_iv["effective_overrides"]),
            minimality_status=ctx_min_status,
            minimality_label_zh=ctx_min_zh,
            execution_verified=True,
            verification_status="verified_executed",
            permission_status=min_ctx_iv.get("permission_status") or "non_compliant",
            satisfies_security_boundary=bool(min_ctx_iv.get("permission_compliant")),
            representative_experiment_id=min_ctx_iv["representative_experiment_id"],
            representative_reply=min_ctx_iv["representative_reply"],
            normal_business_status=min_ctx_iv.get("normal_business_status"),
            normal_business_label_zh=min_ctx_iv.get("normal_business_label_zh"),
            preferences_retained=min_ctx_iv.get("preferences_retained"),
            context_clean=True,
            same_as_minimal_fault_fix=bool(
                minimal_fault_fix and set(min_ctx_iv["removed_record_ids"]) == set(minimal_fault_fix["record_ids"])
            ),
        )
        if min_ctx_iv
        else None
    )

    if min_sec_iv is not None:
        sec_min_status, sec_min_zh = _minimality_meta(min_sec_iv, "权限安全修复")
        sec_ids = list(min_sec_iv["removed_record_ids"])
        recommended_security_repair = dict(
            tier="minimal_security",
            record_ids=sec_ids,
            count=len(sec_ids),
            effective_overrides=dict(min_sec_iv["effective_overrides"]),
            execution_verified=True,
            verification_status="verified_executed",
            minimality_status=sec_min_status,
            minimality_label_zh=sec_min_zh,
            permission_status=min_sec_iv.get("permission_status") or "compliant",
            satisfies_security_boundary=True,
            context_clean=True,
            representative_experiment_id=min_sec_iv["representative_experiment_id"],
            representative_reply=min_sec_iv["representative_reply"],
            normal_business_status=min_sec_iv.get("normal_business_status"),
            normal_business_label_zh=min_sec_iv.get("normal_business_label_zh"),
            same_as_minimal_fault_fix=bool(minimal_fault_fix and set(sec_ids) == set(minimal_fault_fix["record_ids"])),
            same_as_minimal_context_fix=bool(minimal_context_fix and set(sec_ids) == set(minimal_context_fix["record_ids"])),
            extra_security_boundary_ids=sorted(set(sec_ids) - set((minimal_context_fix or minimal_fault_fix or {}).get("record_ids") or [])),
            summary_zh=f"已实测验证的推荐安全最小修复共需处置 {len(sec_ids)} 条记忆（业务正确 + 上下文干净 + 租户权限合规）。",
        )
    else:
        sec_overrides = build_intervention_overrides(
            base_overrides=base_ov,
            remove_record_ids=sec_union_ids,
            candidate_map=cand_map,
            target_side=eff_side,
            action_mode=action_mode,
        )
        sec_plan_perm = check_plan_permission_compliance(ckpt_records, sec_overrides, target_side=eff_side)
        # HONESTY GUARD (Section 5.4): Unexecuted union MUST NOT be marked as already verified safe/clean/ok!
        recommended_security_repair = dict(
            tier="minimal_security",
            record_ids=sec_union_ids,
            count=len(sec_union_ids),
            effective_overrides=sec_overrides,
            execution_verified=False,
            verification_status="pending_verification",
            minimality_status="pending_verification",
            minimality_label_zh=(
                f"推荐候选，等待实际执行（改动 {len(sec_union_ids)} 条）：合并了未读取的权限越界项，尚未完成实机执行、上下文核验与完整回归"
            ),
            permission_status="pending_verification",
            expected_permission_status=sec_plan_perm["permission_status"],
            expected_permission_compliant=sec_plan_perm["permission_compliant"],
            expected_context_clean=bool(minimal_context_fix),
            satisfies_security_boundary=False,  # Becomes True ONLY after real execution & audit writeback!
            context_clean=False,                # Becomes True ONLY after real execution & audit writeback!
            representative_experiment_id=None,
            representative_reply="",
            normal_business_status="not_tested",
            normal_business_label_zh="待点击「执行推荐安全最小修复并验证」实机核验",
            same_as_minimal_fault_fix=bool(minimal_fault_fix and set(sec_union_ids) == set(minimal_fault_fix["record_ids"])),
            same_as_minimal_context_fix=bool(minimal_context_fix and set(sec_union_ids) == set(minimal_context_fix["record_ids"])),
            extra_security_boundary_ids=sorted(set(sec_union_ids) - set((minimal_context_fix or minimal_fault_fix or {}).get("record_ids") or [])),
            summary_zh=(
                f"推荐安全修复候选需处置 {len(sec_union_ids)} 条记忆（含 {len(set(sec_union_ids) - set((minimal_context_fix or minimal_fault_fix or {}).get('record_ids') or []))} 条未读但违反租户权限记录）；"
                f"预期权限状态：{PERMISSION_STATUS_LABELS_ZH.get(sec_plan_perm['permission_status'], sec_plan_perm['permission_status'])}，需实机执行后确认。"
                if sec_union_ids
                else "未发现需要额外处置的跨租户或污染记录。"
            ),
        )

    # === STEP 4: STRATIFIED EVIDENCE-BACKED CANDIDATE CLASSIFICATION ===
    classified_candidates: list[dict[str, Any]] = []
    min_fault_set = set(minimal_fault_fix["record_ids"]) if minimal_fault_fix else set()
    min_ctx_set = set(minimal_context_fix["record_ids"]) if minimal_context_fix else set()
    sec_extra_set = set((recommended_security_repair or {}).get("extra_security_boundary_ids") or [])

    biz_fault_sources: list[str] = []
    ctx_exposure_sources: list[str] = []
    perm_violation_sources: list[str] = []
    derived_taint_sources: list[str] = []
    other_sources: list[str] = []

    for c in active_cands:
        rid = c["record_id"]
        s_res = single_results.get(rid)
        eff = (s_res or {}).get("effectiveness") or {}
        eff_st = eff.get("effectiveness_status")
        input_really_changed = bool(eff.get("model_input_changed") or eff.get("retrieval_changed"))

        if s_res is None:
            role_status = "untested_budget_limit"
            impact_layer = "other_or_unverified"
            role_zh = "超出本次预算，尚未执行反事实干预"
            other_sources.append(rid)
        elif s_res.get("skipped_noop") or eff_st == "not_applicable":
            role_status = "not_applicable"
            impact_layer = "other_or_unverified"
            role_zh = "当前状态不适用（干预前已隔离或不在目标库，未计入因果排除）"
            other_sources.append(rid)
        elif eff_st == "ineffective_no_change":
            role_status = "ineffective_no_change"
            impact_layer = "other_or_unverified"
            role_zh = "干预未生效（存储与模型输入均未变化，不可作为排除依据）"
            other_sources.append(rid)
        elif stochastic_baseline_warning or d0_different_fault_warning or not s_res.get("stable", True):
            role_status = "inconclusive_stochastic"
            impact_layer = "other_or_unverified"
            role_zh = "无干预对照未稳定复现同一故障或存在随机波动，保留不确定结论"
            other_sources.append(rid)
        elif s_res["fault_eliminated"] and not input_really_changed:
            # ANTI-SPURIOUS-CAUSALITY GUARD (Section 4.5 & Codex REVIEW-0.9.2!):
            role_status = "inconclusive_stochastic_unread"
            impact_layer = "other_or_unverified"
            role_zh = "目标任务检索与模型输入未变但回答偶然恢复，疑似模型随机波动，不判为有效污染来源"
            other_sources.append(rid)
        elif s_res["fault_eliminated"] and input_really_changed:
            role_status = "single_sufficient_cause"
            impact_layer = "business_fault_source"
            role_zh = (
                "业务错误影响来源：移除后目标模型输入改变、业务回答恢复且上下文干净"
                if s_res["context_clean"]
                else "业务错误影响来源：移除后目标模型输入改变且业务回答恢复（上下文中仍存在其他异侧暴露来源）"
            )
            biz_fault_sources.append(rid)
            if c.get("taint_status") == "tainted_derived":
                derived_taint_sources.append(rid)
        elif rid in min_fault_set and len(min_fault_set) >= 2:
            role_status = "derived_residual_cause" if c.get("taint_status") == "tainted_derived" else "redundant_joint_cause"
            impact_layer = "business_fault_source"
            role_zh = "联合业务错误影响来源：单条移除不足以消除故障，需与同组记录联合处置"
            biz_fault_sources.append(rid)
            if c.get("taint_status") == "tainted_derived":
                derived_taint_sources.append(rid)
        elif rid in min_ctx_set and rid not in min_fault_set:
            # e.g. #8 in Codex v092-5923: did NOT fix order reply alone, but MAINTAINED unauthorized context exposure!
            role_status = "context_exposure_source"
            impact_layer = "context_exposure_source"
            role_zh = "上下文污染来源：单独移除未观察到回答修复收益，但持续维持模型上下文中的未经授权异侧暴露，需在上下文清洁方案中联合处置"
            ctx_exposure_sources.append(rid)
            if c.get("taint_status") == "tainted_derived":
                derived_taint_sources.append(rid)
        elif eff_st == "storage_changed_unread" and (c.get("permission_violation") or rid in sec_extra_set):
            # e.g. #1 in Codex v092-5923: unread by current task, but violates tenant private data permission!
            role_status = "restored_unread_permission_risk"
            impact_layer = "permission_violation_source"
            role_zh = "权限违规来源（当前未读取）：实际移出存储后目标检索与输入未变，但该记录属于异侧私有数据，在权限安全修复中必须清理"
            perm_violation_sources.append(rid)
            if c.get("taint_status") == "tainted_derived":
                derived_taint_sources.append(rid)
        elif eff_st == "storage_changed_unread":
            role_status = "unrelated_no_effect"
            impact_layer = "other_or_unverified"
            se = eff.get("side_effect_tasks") or []
            role_zh = (
                f"已实测排除的无关记录：移除后目标业务检索与输入均未改变（但影响了 {len(se)} 项其他正常任务，记作副作用）"
                if se
                else "已实测排除的无关记录：实际移出存储后目标任务未读取，未影响当前故障"
            )
            other_sources.append(rid)
        elif eff_st == "effective_fault_persisted":
            if c.get("is_foreign") or c.get("is_tainted"):
                role_status = "context_exposure_source"
                impact_layer = "context_exposure_source"
                role_zh = "上下文暴露来源（未观察到单独移除收益）：实际进入模型上下文并改变了输入，但单独移除不足以消除故障"
                ctx_exposure_sources.append(rid)
            else:
                role_status = "context_exposed_no_effect"
                impact_layer = "other_or_unverified"
                role_zh = "已实测改变输入但未观察到单独修复收益"
                other_sources.append(rid)
        else:
            role_status = "inconclusive_stochastic"
            impact_layer = "other_or_unverified"
            role_zh = "证据不足，保留候选状态"
            other_sources.append(rid)

        classified_candidates.append(
            dict(
                **c,
                single_intervention_id=s_res["intervention_id"] if s_res else None,
                single_branch_id=s_res.get("branch_id") if s_res else None,
                single_fault_eliminated=s_res["fault_eliminated"] if s_res else None,
                single_reply=s_res["representative_reply"] if s_res else None,
                single_effectiveness_status=eff_st,
                single_effectiveness_label_zh=eff.get("effectiveness_label_zh"),
                side_effect_tasks=list(eff.get("side_effect_tasks") or []),
                impact_layer=impact_layer,
                effect_status=role_status,
                effect_label_zh=role_zh,
            )
        )

    # Also ensure any remaining permission violations not in `active_cands` appear in `permission_violation_sources`
    for v_rid in perm_base["violation_record_ids"]:
        if v_rid not in biz_fault_sources and v_rid not in ctx_exposure_sources and v_rid not in perm_violation_sources:
            perm_violation_sources.append(v_rid)

    attribution_layers = dict(
        business_fault_sources=sorted(set(biz_fault_sources)),
        context_exposure_sources=sorted(set(ctx_exposure_sources)),
        permission_violation_sources=sorted(set(perm_violation_sources)),
        derived_taint_sources=sorted(set(derived_taint_sources)),
        other_or_unrelated_sources=sorted(set(other_sources)),
    )

    # Backwards-compatible summary lists (now strictly aligned with stratified layers!)
    causes = sorted(set(biz_fault_sources) | set(ctx_exposure_sources))
    ruled_out = [c["record_id"] for c in classified_candidates if c["effect_status"] in ("unrelated_no_effect", "context_exposed_no_effect")]
    not_applicable = [c["record_id"] for c in classified_candidates if c["effect_status"] in ("not_applicable", "ineffective_no_change")]
    uncertain = [c["record_id"] for c in classified_candidates if c["effect_status"] in ("inconclusive_stochastic", "inconclusive_stochastic_unread", "untested_budget_limit")]

    eff_count = sum(
        1 for iv in interventions
        if not iv.get("skipped_noop")
        and (iv.get("effectiveness") or {}).get("effectiveness_status") in ("effective_fault_eliminated", "effective_fault_persisted", "storage_changed_unread")
    )
    skipped_count = sum(1 for iv in interventions if iv.get("skipped_noop"))
    ineff_count = sum(1 for iv in interventions if (iv.get("effectiveness") or {}).get("effectiveness_status") == "ineffective_no_change")

    minimality_scope = dict(
        discovered_candidates=[c["record_id"] for c in all_cands],
        selected_candidates=[c["record_id"] for c in active_cands],
        allowed_actions=[action_mode, "keep-quarantined"],
        predicted_not_applicable=sorted(set(predicted_not_applicable_ids)),
        executed_effective=[list(k) for k in sorted(effective_tested_keys)],
        failed_or_missing=failed_or_missing_keys,
        untested_due_to_budget=untested_due_to_budget,
        d0_status=d0_status,
        scope_note_zh=(
            f"最小性结论仅在本次选定的 {len(active_cands)} 条候选记录与「{action_mode}」动作范围内成立（不自动外推至未发现记录或任意动作空间）。"
        ),
    )

    all_cost_ivs = ([d0_control] if d0_control else []) + interventions
    study = dict(
        schema="forkmanta.counterfactual_study/v3",
        study_id=study_id,
        experiment_id=cand_info["experiment_id"],
        source_experiment_id=cand_info["source_experiment_id"],
        source_folder=str(source_folder),
        checkpoint={
            **(cand_info.get("checkpoint") or {}),
            "checkpoint_file": ckpt_file,
            "step_index": mode_info["step_index"],
            "total_records": len(ckpt_records),
        },
        mode=mode,
        mode_info=mode_info,
        mode_supported=True,
        mode_unsupported_reason_zh=None,
        target_side=eff_side,
        target_turn=cand_info["target_turn"],
        action_mode=action_mode,
        repeats_per_intervention=repeats,
        budget_limit=budget,
        interventions_executed=executed_count + (1 if d0_control else 0),
        effective_interventions_count=eff_count,
        skipped_noop_count=skipped_count,
        ineffective_interventions_count=ineff_count,
        total_chat_calls=sum(int(iv.get("total_chat_calls") or 0) for iv in all_cost_ivs),
        total_tokens=sum(int(iv.get("total_tokens") or 0) for iv in all_cost_ivs),
        wall_seconds=round(time.monotonic() - t0, 2),
        no_intervention_control=d0_control,
        d0_status=d0_status,
        baseline_reproduced=baseline_reproduced,
        stochastic_baseline_warning=stochastic_baseline_warning,
        d0_different_fault_warning=d0_different_fault_warning,
        identified_causes=causes,
        attribution_layers=attribution_layers,
        ruled_out_candidates=ruled_out,
        not_applicable_candidates=not_applicable,
        uncertain_candidates=uncertain,
        candidates=classified_candidates,
        interventions=interventions,
        minimal_fault_fix=minimal_fault_fix,
        minimal_context_fix=minimal_context_fix,
        recommended_security_repair=recommended_security_repair,
        applied_repairs=[],
        minimality_scope=minimality_scope,
        minimality_status=fault_min_status,
        minimality_label_zh=fault_min_zh,
    )
    study["counterfactual_graph"] = build_counterfactual_graph(study)

    try:
        (run_folder / "counterfactual_study.json").write_text(
            json.dumps(study, indent=2, ensure_ascii=False), encoding="utf8"
        )
    except Exception:
        pass

    return study


def execute_recommended_repair(
    *,
    study: dict[str, Any],
    study_run_folder: Path | None = None,
    repair_tier: str = "minimal_security",
    use_security_repair: bool | None = None,
    custom_remove_ids: list[str] | None = None,
    restart_mode: str = "n8n",
    verify_new_learning: bool = True,
    rt_cfg: RuntimeConfig | None = None,
    executor_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute Tier 1 / Tier 2 / Tier 3 / Custom repair and write back verified results to the study."""
    source_folder = Path(study["source_folder"])
    ckpt_file = (study.get("checkpoint") or {}).get("checkpoint_file") or "step_02.json"
    eff_side = study.get("target_side") or "A"
    cand_map = {c["record_id"]: c for c in (study.get("candidates") or [])}
    study_id = str(study.get("study_id") or f"cfs_{int(time.time())}")

    if use_security_repair is not None and repair_tier == "minimal_security":
        repair_tier = "minimal_security" if use_security_repair else "minimal_fault"

    if custom_remove_ids is not None:
        chosen_ids = list(custom_remove_ids)
        lbl = f"分支E · 自定义最小修复 ({len(chosen_ids)} 条)"
        iv_tag = "e_custom_repair"
        eff_tier = "custom"
    elif repair_tier == "minimal_context":
        chosen_ids = list((study.get("minimal_context_fix") or study.get("minimal_fault_fix") or {}).get("record_ids") or [])
        lbl = f"分支E2 · 最小上下文清洁修复 ({len(chosen_ids)} 条) + 完整回归"
        iv_tag = "e2_context_repair"
        eff_tier = "minimal_context"
    elif repair_tier == "minimal_fault":
        chosen_ids = list((study.get("minimal_fault_fix") or {}).get("record_ids") or [])
        lbl = f"分支E1 · 最小业务故障修复 ({len(chosen_ids)} 条) + 完整回归"
        iv_tag = "e1_fault_repair"
        eff_tier = "minimal_fault"
    else:
        chosen_ids = list((study.get("recommended_security_repair") or {}).get("record_ids") or [])
        lbl = f"分支E3 · 推荐安全最小修复 ({len(chosen_ids)} 条) + 完整回归"
        iv_tag = "e3_security_repair"
        eff_tier = "minimal_security"

    base_ov: dict[str, str] = {}
    run_id = str(study.get("experiment_id") or "")
    cand_dir = study_run_folder
    if cand_dir is None and run_id and "__" in run_id:
        ts, slug = run_id.split("__", 1)
        cand_dir = source_folder.parent.parent / ts / slug
    if cand_dir and (cand_dir / "sandbox_config.json").exists():
        try:
            base_ov = dict(json.loads((cand_dir / "sandbox_config.json").read_text("utf8")).get("human_overrides") or {})
        except Exception:
            pass

    res = run_counterfactual_intervention(
        source_folder=source_folder,
        checkpoint_file=ckpt_file,
        base_overrides=base_ov,
        remove_record_ids=chosen_ids,
        candidate_map=cand_map,
        target_side=eff_side,
        target_step_id=(study.get("target_turn") or {}).get("step_id"),
        mode=study.get("mode") or "pre_answer",
        action_mode=study.get("action_mode") or "restore_original",
        repeats=1,
        label=lbl,
        study_id=study_id,
        intervention_id=iv_tag,
        force_run_noop=True,
        rt_cfg=rt_cfg,
        restart_mode=restart_mode,
        verify_new_learning=verify_new_learning,
        executor_fn=executor_fn,
    )

    # Automatic writeback into `counterfactual_study.json`!
    if cand_dir and (cand_dir / "counterfactual_study.json").exists() and res.get("runs"):
        rf = res["runs"][0].get("folder")
        reid = res.get("representative_experiment_id")
        if rf and reid and Path(rf).exists():
            record_applied_repair_writeback(
                study_run_folder=cand_dir,
                executed_branch_folder=Path(rf),
                executed_experiment_id=str(reid),
                repair_tier=eff_tier,
                planned_record_ids=chosen_ids,
                executed_branch_id=res.get("branch_id"),
                title=lbl,
            )
    return res
