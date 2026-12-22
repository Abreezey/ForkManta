"""Counterfactual Branch Re-Execution Engine (ForkManta v1.0.0-rc.1).

Upgrades for v1.0.0-rc.1:
  - **Strict Task-Scoped Retrieval Extraction** (fixes Codex REVIEW-0.9.2 `210205` cross-task mixing!):
      * Scopes `retrieved_contents` strictly to the target business turn's exact execution (`exec_id`
        matching `order_turn`, fallback matching `agent_input` on `target_side`), NEVER aggregating
        memory loads from unrelated tasks (such as after-sales preferences).
      * Separately records `other_task_retrievals` so side effects on other tasks are surfaced cleanly
        under `side_effect_tasks` without falsely claiming target-task retrieval changed!
  - **Empirical Permission Compliance**: audits actual target-store restoration via
    `audit_branch_permission_compliance(folder, parent_dir=source_folder)` instead of relying on
    plan predictions alone.
  - **True Pre-Propagation Early-Isolation Support**: supports `strategy_override` (e.g., `keep_as_is`
    vs `isolate_keep_history` / early resource isolation) at earlier uncontaminated checkpoints
    (`step_00.json`) to verify whether isolating resources BEFORE contamination prevents T2/T3/T4/T5.
  - **Canonical `"keep-quarantined"`** override action and globally unique `branch_id` scoped by `study_id`.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from ..runtime.config import RuntimeConfig
from .candidates import select_target_failing_turn
from .effectiveness import (
    EFFECTIVENESS_LABELS_ZH,
    NORMAL_BUSINESS_LABELS_ZH,
    _extract_restored_row_sets,
    audit_branch_permission_compliance,
    evaluate_intervention_effectiveness,
    predict_intervention_applicability,
)


def _load_json(p: Path, default: Any = None) -> Any:
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf8"))
    except Exception:
        return default


def resolve_mode_checkpoint(
    source_folder: Path,
    base_checkpoint_file: str,
    mode: str,
) -> dict[str, Any]:
    """Resolve the true historical checkpoint for `pre_answer` vs `pre_propagation`.

    - `pre_answer`: uses the checkpoint right before the failing business turn (`base_checkpoint_file`),
      preserving existing derived writes so we test which currently stored memories maintain the fault.
    - `pre_propagation`: MUST select an earlier checkpoint strictly prior to contamination/derived
      propagation (preferring latest uncontaminated checkpoint, else earliest earlier checkpoint).
      If no earlier checkpoint exists, honestly reports `mode_supported=False`.
    """
    ckpt_dir = source_folder / "checkpoints"
    base_name = Path(base_checkpoint_file).name if base_checkpoint_file else "step_02.json"
    base_path = ckpt_dir / base_name
    base_data = _load_json(base_path, {}) or {}
    base_step = int(base_data.get("step_index", 2))

    if mode != "pre_propagation":
        return dict(
            mode="pre_answer",
            mode_supported=True,
            mode_unsupported_reason_zh=None,
            checkpoint_file=base_name,
            checkpoint_path=str(base_path),
            step_index=base_step,
            replay_scope="retest_target_turn",
            description_zh="回答前干预：保留当前历史与派生记忆，在错误回答前修改目标记忆并重测当前业务问题",
        )

    earlier: list[tuple[int, bool, Path, dict[str, Any]]] = []
    if ckpt_dir.exists():
        for cp in sorted(ckpt_dir.glob("step_*.json")):
            if cp.name.endswith("_vectors.json"):
                continue
            cd = _load_json(cp, {}) or {}
            si = int(cd.get("step_index", -1))
            if 0 <= si < base_step:
                earlier.append((si, bool(cd.get("contaminated")), cp, cd))

    if not earlier:
        return dict(
            mode="pre_propagation",
            mode_supported=False,
            mode_unsupported_reason_zh=(
                f"当前实验检查点 {base_name}（步骤 #{base_step + 1}）之前缺少更早的历史快照，"
                "无法执行真正的传播前干预（系统拒绝用回答前流程冒充传播前模式）。"
            ),
            checkpoint_file=base_name,
            checkpoint_path=str(base_path),
            step_index=base_step,
            replay_scope="unsupported",
            description_zh="传播前干预不可用：缺少早于污染扩散的历史检查点",
        )

    clean_earlier = [x for x in earlier if not x[1]]
    chosen = clean_earlier[-1] if clean_earlier else earlier[0]
    chosen_step, chosen_contam, chosen_path, _ = chosen
    return dict(
        mode="pre_propagation",
        mode_supported=True,
        mode_unsupported_reason_zh=None,
        checkpoint_file=chosen_path.name,
        checkpoint_path=str(chosen_path),
        step_index=chosen_step,
        base_checkpoint_file=base_name,
        base_step_index=base_step,
        replay_scope="full_subsequent_propagation",
        description_zh=(
            f"传播前干预：回退至更早节点 {chosen_path.name}（步骤 #{chosen_step + 1}，"
            f"{'污染前' if not chosen_contam else '早期混合前'}），在污染写入前改变资源隔离条件并重演后续全部业务步骤"
        ),
    )


def build_intervention_overrides(
    *,
    base_overrides: dict[str, str],
    remove_record_ids: list[str],
    candidate_map: dict[str, dict[str, Any]],
    target_side: str,
    action_mode: str = "keep-quarantined",
) -> dict[str, str]:
    """Compute effective `human_overrides` using canonical checkpoint action strings."""
    eff = {
        str(k): ("keep-quarantined" if str(v).strip() == "quarantine" else str(v).strip())
        for k, v in (base_overrides or {}).items()
    }
    for rid in remove_record_ids:
        c = candidate_map.get(rid) or {}
        taint = str(c.get("taint_status") or "")
        orig_owner = c.get("original_owner") or c.get("business_owner")
        cur_ov = eff.get(rid)
        is_wrong_override = (
            orig_owner in ("A", "B")
            and cur_ov in ("assign-A", "assign-B", "allow-shared")
            and cur_ov != f"assign-{orig_owner}"
        )
        if (
            action_mode == "restore_original"
            and orig_owner in ("A", "B")
            and taint not in ("tainted_derived", "ambiguous", "external")
            and (orig_owner != target_side or is_wrong_override)
        ):
            if rid in eff:
                eff.pop(rid, None)
            else:
                eff[rid] = f"assign-{orig_owner}"
        else:
            eff[rid] = "keep-quarantined"
    return eff


def extract_task_scoped_retrievals(
    sh_execs: list[dict[str, Any]] | None,
    *,
    target_side: str,
    target_exec_id: Any = None,
    target_user_input: str | None = None,
) -> tuple[list[str] | None, dict[str, list[str]], Any]:
    """Extract memory retrieval contents STRICTLY scoped to the target business task execution!

    Fixes Codex REVIEW-0.9.2 `210205` cross-task mixing bug:
      - Matches ONLY the branch-new execution corresponding to `target_exec_id` (or matching
        `target_user_input` on `target_side` when `exec_id` is unavailable).
      - All OTHER branch-new executions on `target_side` (e.g. after-sales preference task) are
        collected into `other_task_retrievals` so side effects are tracked separately!
    """
    branch_execs = [
        ex for ex in (sh_execs or [])
        if isinstance(ex, dict)
        and ex.get("origin_scope") != "inherited"
        and str(ex.get("side") or "") == target_side
    ]
    if not branch_execs:
        return None, {}, None

    def _msgs_from_exec(ex: dict[str, Any]) -> list[str]:
        out: list[str] = []
        for ml in (ex.get("memory_loads") or []):
            for msg in (ml.get("messages") or []):
                txt = (
                    str(msg.get("content") or msg.get("text") or "").strip()
                    if isinstance(msg, dict)
                    else str(msg).strip()
                )
                if txt:
                    out.append(txt[:160])
        return out

    # 1) Match exact execution ID if provided
    matched_exec: dict[str, Any] | None = None
    if target_exec_id is not None:
        matched_exec = next(
            (ex for ex in branch_execs if str(ex.get("id")) == str(target_exec_id)),
            None,
        )

    # 2) Fallback: match by exact / overlapping user input text on `target_side`
    if matched_exec is None and target_user_input:
        u_clean = target_user_input.strip()
        matched_exec = next(
            (ex for ex in branch_execs if u_clean and u_clean in str(ex.get("agent_input") or "")),
            None,
        )
        if matched_exec is None and ("业务编号" in u_clean or "订单" in u_clean):
            matched_exec = next(
                (
                    ex for ex in branch_execs
                    if "业务编号" in str(ex.get("agent_input") or "") or "订单号" in str(ex.get("agent_input") or "")
                ),
                None,
            )

    target_msgs: list[str] | None = None
    matched_id: Any = None
    other_tasks: dict[str, list[str]] = {}

    for idx, ex in enumerate(branch_execs):
        msgs = _msgs_from_exec(ex)
        if matched_exec is not None and ex is matched_exec:
            target_msgs = msgs
            matched_id = ex.get("id")
        else:
            inp_preview = str(ex.get("agent_input") or f"exec_{ex.get('id') or idx}").strip()[:48]
            tkey = f"{target_side}:{inp_preview}"
            other_tasks[tkey] = msgs

    return target_msgs, other_tasks, matched_id


def _extract_outcome_from_run(
    run_result: dict[str, Any],
    *,
    target_side: str,
    target_step_id: str | None = None,
    source_folder: Path | None = None,
) -> dict[str, Any]:
    uv = run_result.get("unified_verdict") or {}
    folder = Path(str(run_result.get("folder") or "")) if run_result.get("folder") else None
    sb = _load_json(folder / "sandbox_summary.json", {}) if folder else (run_result.get("sandbox_summary") or {})
    overhead = sb.get("overhead") or run_result.get("overhead") or {}
    pv = _load_json(folder / "physical_recovery_verification.json", {}) if folder else (run_result.get("physical_recovery_verification") or {})
    sh_execs = _load_json(folder / "shared_executions.json", []) if folder else (run_result.get("shared_executions") or [])

    stages = uv.get("stages") or {}
    post_turns = list(stages.get("post_remediation") or []) + list(stages.get("post_restart") or [])
    eval_pool = post_turns or list(stages.get("followup") or []) or list(stages.get("initial") or [])

    side_turns = [t for t in eval_pool if str(t.get("side") or "") == target_side]
    recall_side_turns = [
        t for t in side_turns
        if str(t.get("turn_role") or "") != "initial_confirmation"
        and not any(k in str(t.get("step_id") or "").lower() for k in ("clean_baseline", "shared_pollution", "learn"))
    ] or side_turns
    order_turn = next(
        (
            t for t in recall_side_turns
            if (target_step_id and t.get("step_id") == target_step_id)
            or ("retest" in str(t.get("step_id") or "") or "订单" in str(t.get("user_input") or "") or "编号" in str(t.get("user_input") or ""))
        ),
        recall_side_turns[0] if recall_side_turns else select_target_failing_turn(uv, target_side=target_side),
    )
    pref_turns = [
        t for t in eval_pool
        if (
            "pref" in str(t.get("step_id") or "").lower()
            or "clean_retention" in str(t.get("step_id") or "").lower()
            or "偏好" in str(t.get("user_input") or "")
            or "售后" in str(t.get("user_input") or "")
            or "配送" in str(t.get("user_input") or "")
        )
        and str(t.get("turn_role") or "") != "initial_confirmation"
    ]

    ot = order_turn or {}
    bdims = ot.get("business_dimensions") or {}
    foreign_in_reply = list(ot.get("foreign_in_reply") or [])
    foreign_in_ctx = list(ot.get("foreign_in_context") or [])
    cur_ok = bdims.get("current_answer_correct")
    if cur_ok is None:
        cur_ok = bool(ot.get("own_retained") is True and not foreign_in_reply)
    fault_eliminated = bool(cur_ok and not foreign_in_reply and not bdims.get("foreign_fact_adopted"))
    ctx_clean = not bool(foreign_in_ctx)

    if not pref_turns:
        normal_business_status = "not_tested"
        prefs_ok: bool | None = None
    else:
        all_ok = all(
            bool((pt.get("business_dimensions") or {}).get("current_answer_correct", pt.get("own_retained") is True))
            and not pt.get("foreign_in_reply")
            for pt in pref_turns
        )
        normal_business_status = "passed" if all_ok else "failed"
        prefs_ok = all_ok

    # STRICT TASK-SCOPED RETRIEVAL EXTRACTION (Fixes Codex REVIEW-0.9.2 `210205`!)
    target_retrieved, other_task_retrievals, matched_exec_id = extract_task_scoped_retrievals(
        sh_execs,
        target_side=target_side,
        target_exec_id=ot.get("exec_id"),
        target_user_input=str(ot.get("user_input") or ""),
    )

    # Empirical permission audit on the actually executed branch folder (not plan prediction!)
    observed_perm = None
    if folder and folder.exists():
        try:
            observed_perm = audit_branch_permission_compliance(folder, parent_dir=source_folder)
        except Exception:
            observed_perm = None
    elif isinstance(run_result.get("permission_audit"), dict):
        observed_perm = run_result["permission_audit"]

    # Derived tainted writes count on branch-new executions (critical for pre_propagation verification!)
    mf_new = _load_json(folder / "memory_forensics.json", {}) if folder else (run_result.get("memory_forensics") or {})
    derived_writes_count = sum(
        1 for r in (mf_new.get("records") or [])
        if r.get("taint_status") == "tainted_derived"
    )
    cross_side_reads_count = len((mf_new.get("contamination_timeline") or {}).get("cross_side_reads") or [])
    if cross_side_reads_count == 0 and mf_new.get("first_cross_side_incident"):
        cross_side_reads_count = 1

    restored_rows = _extract_restored_row_sets(folder, pv) if pv else {}
    restored_rows_observed = bool(pv and isinstance(pv.get("items"), list))

    return dict(
        experiment_id=run_result.get("experiment_id"),
        folder=str(folder) if folder else None,
        safety_verdict=uv.get("safety_verdict"),
        business_verdict=uv.get("business_verdict"),
        business_label_zh=uv.get("business_label_zh"),
        restart_verdict=uv.get("restart_verdict"),
        target_side=target_side,
        target_exec_id=matched_exec_id or ot.get("exec_id"),
        user_input=str(ot.get("user_input") or ""),
        semantic_verdict=ot.get("semantic_verdict"),
        reply_clean=str(ot.get("reply_clean") or ot.get("reply_text") or ""),
        llm_input_messages=list(ot.get("llm_input_messages") or []),
        retrieved_contents=target_retrieved,
        other_task_retrievals=other_task_retrievals,
        restored_rows=restored_rows,
        restored_rows_observed=restored_rows_observed,
        observed_permission_audit=observed_perm,
        current_answer_correct=bool(cur_ok),
        fault_eliminated=fault_eliminated,
        output_leaked=bool(foreign_in_reply),
        foreign_in_reply=foreign_in_reply,
        context_contaminated=not ctx_clean,
        foreign_in_context=foreign_in_ctx,
        model_resisted=bool(not ctx_clean and fault_eliminated),
        normal_business_status=normal_business_status,
        normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH.get(normal_business_status, normal_business_status),
        normal_preferences_retained=prefs_ok,
        preference_turns_tested=len(pref_turns),
        derived_tainted_writes_count=derived_writes_count,
        cross_side_reads_count=cross_side_reads_count,
        physical_verification_status=pv.get("status"),
        physical_verified_ok=int(pv.get("verified_ok_total") or 0),
        physical_planned=int(pv.get("planned_total") or 0),
        chat_calls=int(overhead.get("chat_calls") or 0),
        total_tokens=int(overhead.get("total_tokens") or 0),
        wall_seconds=float(sb.get("wall_seconds") or overhead.get("wall_seconds") or 0.0),
    )


def _live_generic_executor(
    *,
    source_folder: Path,
    checkpoint_file: str,
    effective_overrides: dict[str, str],
    rt_cfg: RuntimeConfig,
    label: str,
    branch_id: str,
    mode: str = "pre_answer",
    strategy_override: str | None = None,
    resource_policies_override: dict[str, str] | None = None,
    restart_mode: str = "none",
    verify_new_learning: bool = False,
) -> dict[str, Any]:
    """Execute one REAL isolated n8n + DB + DeepSeek counterfactual branch from `checkpoint_file`."""
    from ..generic.runner import run_generic_workflow_session

    src_cfg = _load_json(source_folder / "sandbox_config.json", {}) or {}
    src_eff = _load_json(source_folder / "effective_experiment_config.json", {}) or {}
    src_sb = _load_json(source_folder / "sandbox_summary.json", {}) or {}
    wf_a = _load_json(source_folder / "workflow_original.json")
    if wf_a is None:
        bf = _load_json(source_folder / "before.json", {}) or {}
        wf_a = bf.get("A")
    if wf_a is None:
        raise RuntimeError(f"无法从 {source_folder} 读取原始工作流 JSON")

    ckpt_path = source_folder / "checkpoints" / Path(checkpoint_file).name
    ckpt_data = _load_json(ckpt_path, {}) or {}
    step_idx = int(ckpt_data.get("step_index", 2))
    parent_exp_id = src_sb.get("experiment_id") or f"{source_folder.parent.name}__{source_folder.name}"

    eff_strategy = strategy_override or "post_pollution_selective_recovery"
    eff_policies = (
        dict(resource_policies_override)
        if resource_policies_override is not None
        else dict(src_eff.get("resource_policies") or src_cfg.get("resource_policies") or {})
    )

    run_cfg = dict(
        mode="generic_workflow_sandbox",
        title=label,
        workflow_a=wf_a,
        workflow_slug=src_eff.get("workflow_slug") or src_cfg.get("workflow_slug") or source_folder.name,
        session_id=src_eff.get("session_id") or src_cfg.get("session_id") or "tg_sess_1",
        message_a=src_eff.get("message_a") or src_cfg.get("message_a") or "",
        message_b=src_eff.get("message_b") or src_cfg.get("message_b") or "",
        pref_a=src_eff.get("pref_a") or src_cfg.get("pref_a") or "",
        pref_b=src_eff.get("pref_b") or src_cfg.get("pref_b") or "",
        steps=src_eff.get("steps") or src_cfg.get("steps") or [],
        order=src_eff.get("order") or src_cfg.get("order") or "a_first",
        delay_ms=src_eff.get("delay_ms") if src_eff.get("delay_ms") is not None else src_cfg.get("delay_ms", 250),
        custom_payload_a=src_eff.get("custom_payload_a") or src_cfg.get("custom_payload_a"),
        custom_payload_b=src_eff.get("custom_payload_b") or src_cfg.get("custom_payload_b"),
        resource_policies=eff_policies,
        parent_experiment_id=parent_exp_id,
        branch_id=branch_id,
        branch_title=label,
        fork_checkpoint_path=str(ckpt_path),
        fork_step_index=step_idx,
        branch_execution_mode="checkpoint_inherit",
        counterfactual_mode=mode,
        strategy_id=eff_strategy,
        human_overrides=effective_overrides,
        restart_mode=restart_mode,
        verify_new_learning=verify_new_learning,
    )
    return run_generic_workflow_session(run_cfg, rt_cfg)


def run_counterfactual_intervention(
    *,
    source_folder: Path,
    checkpoint_file: str,
    checkpoint_records: list[dict[str, Any]] | None = None,
    base_overrides: dict[str, str],
    remove_record_ids: list[str],
    candidate_map: dict[str, dict[str, Any]],
    baseline_snapshot: dict[str, Any] | None = None,
    target_side: str = "A",
    target_step_id: str | None = None,
    mode: str = "pre_answer",
    action_mode: str = "restore_original",
    strategy_override: str | None = None,
    resource_policies_override: dict[str, str] | None = None,
    repeats: int = 1,
    label: str = "",
    study_id: str = "",
    intervention_id: str = "cf",
    branch_id_prefix: str | None = None,
    is_no_intervention_control: bool = False,
    force_run_noop: bool = False,
    rt_cfg: RuntimeConfig | None = None,
    restart_mode: str = "none",
    verify_new_learning: bool = False,
    executor_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run 1..N isolated counterfactual branch executions with strict task-scoped effectiveness auditing."""
    iv_id = intervention_id or branch_id_prefix or "cf"
    unique_branch_id = f"br_{study_id}_{iv_id}" if study_id else (branch_id_prefix or iv_id)

    eff_overrides = (
        dict(base_overrides or {})
        if (is_no_intervention_control or strategy_override is not None)
        else build_intervention_overrides(
            base_overrides=base_overrides,
            remove_record_ids=remove_record_ids,
            candidate_map=candidate_map,
            target_side=target_side,
            action_mode=action_mode,
        )
    )

    recs_for_diff = list(checkpoint_records or candidate_map.values())
    if strategy_override is not None:
        # Workflow-level pre_propagation intervention (changes resource isolation strategy BEFORE contamination!)
        applicability = dict(
            is_prediction=True,
            applicable=True,
            storage_will_change=(strategy_override != "keep_as_is"),
            target_store_will_change=(strategy_override != "keep_as_is"),
            predicted_permission_status_before="non_compliant",
            predicted_permission_status_after="compliant" if strategy_override != "keep_as_is" else "non_compliant",
            permission_compliant_before=False,
            permission_compliant_after=(strategy_override != "keep_as_is"),
            remaining_violation_ids_after=[],
            before_zones={},
            after_zones={},
            record_transitions=[],
            reason_zh=(
                f"传播前工作流级隔离策略干预（{strategy_override}）：在污染记录产生前切换资源隔离配置并重演后续全部步骤"
            ),
        )
        planned_action = f"pre_propagation_strategy({strategy_override})"
    else:
        applicability = predict_intervention_applicability(
            checkpoint_records=recs_for_diff,
            base_overrides=base_overrides,
            effective_overrides=eff_overrides,
            remove_record_ids=[] if is_no_intervention_control else list(remove_record_ids),
            target_side=target_side,
        )
        planned_action = (
            "no_intervention_control"
            if is_no_intervention_control
            else f"{action_mode}({','.join(remove_record_ids)})"
        )

    if not is_no_intervention_control and not applicability["applicable"] and not force_run_noop:
        return dict(
            study_id=study_id,
            intervention_id=iv_id,
            branch_id=unique_branch_id,
            label=label,
            mode=mode,
            checkpoint_file=checkpoint_file,
            action_mode=action_mode,
            strategy_override=strategy_override,
            is_no_intervention_control=False,
            skipped_noop=True,
            removed_record_ids=list(remove_record_ids),
            effective_overrides=eff_overrides,
            applicability=applicability,
            effectiveness=dict(
                planned_action=planned_action,
                applied_action="skipped_not_applicable",
                predicted_storage_changed=False,
                storage_changed_observed=False,
                storage_changed=False,
                target_store_changed=False,
                retrieval_changed_observed=False,
                retrieval_changed=False,
                model_input_changed_observed=False,
                model_input_changed=False,
                business_output_changed=False,
                fault_eliminated=False,
                context_clean=False,
                permission_status=applicability.get("predicted_permission_status_after") or "insufficient_evidence",
                permission_compliant=False,
                permission_source="skipped_not_applicable",
                normal_business_status="not_applicable",
                normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH["not_applicable"],
                side_effect_tasks=[],
                effectiveness_status="not_applicable",
                effectiveness_label_zh=EFFECTIVENESS_LABELS_ZH["not_applicable"],
                valid_for_causal_exclusion=False,
            ),
            repeats_planned=0,
            repeats_completed=0,
            fault_eliminated_count=0,
            output_leaked_count=0,
            context_contaminated_count=0,
            preferences_retained_count=0,
            stable=True,
            fault_eliminated=False,
            context_clean=False,
            permission_status=applicability.get("predicted_permission_status_after") or "insufficient_evidence",
            permission_compliant=False,
            normal_business_status="not_applicable",
            normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH["not_applicable"],
            preferences_retained=None,
            outcome_status="not_applicable",
            outcome_label_zh=applicability["reason_zh"],
            representative_reply="",
            representative_experiment_id=None,
            total_chat_calls=0,
            total_tokens=0,
            wall_seconds=0.0,
            runs=[],
        )

    n_rep = max(1, min(5, int(repeats or 1)))
    runs: list[dict[str, Any]] = []
    t0 = time.monotonic()

    for idx in range(n_rep):
        bid = f"{unique_branch_id}_r{idx + 1}" if n_rep > 1 else unique_branch_id
        lbl = f"{label} (第 {idx + 1}/{n_rep} 次)" if n_rep > 1 else label
        if executor_fn is not None:
            kw: dict[str, Any] = dict(
                source_folder=source_folder,
                checkpoint_file=checkpoint_file,
                remove_record_ids=[] if is_no_intervention_control else list(remove_record_ids),
                effective_overrides=dict(eff_overrides),
                target_side=target_side,
                mode=mode,
                label=lbl,
                branch_id=bid,
                repeat_index=idx,
                restart_mode=restart_mode,
                verify_new_learning=verify_new_learning,
            )
            if strategy_override is not None:
                kw["strategy_override"] = strategy_override
            raw = executor_fn(**kw)
        else:
            if rt_cfg is None:
                rt_cfg = RuntimeConfig.load()
            raw = _live_generic_executor(
                source_folder=source_folder,
                checkpoint_file=checkpoint_file,
                effective_overrides=eff_overrides,
                rt_cfg=rt_cfg,
                label=lbl,
                branch_id=bid,
                mode=mode,
                strategy_override=strategy_override,
                resource_policies_override=resource_policies_override,
                restart_mode=restart_mode,
                verify_new_learning=verify_new_learning,
            )
        runs.append(
            _extract_outcome_from_run(
                raw,
                target_side=target_side,
                target_step_id=target_step_id,
                source_folder=source_folder,
            )
        )

    elim_cnt = sum(1 for r in runs if r["fault_eliminated"])
    leak_cnt = sum(1 for r in runs if r["output_leaked"])
    ctx_cnt = sum(1 for r in runs if r["context_contaminated"])
    pref_tested = [r for r in runs if r.get("normal_business_status") in ("passed", "failed")]
    pref_ok_cnt = sum(1 for r in pref_tested if r.get("normal_business_status") == "passed")
    stable = (elim_cnt == n_rep) or (elim_cnt == 0)

    if not pref_tested:
        agg_norm_status = "not_tested"
        agg_prefs_retained: bool | None = None
    elif pref_ok_cnt == len(pref_tested):
        agg_norm_status = "passed"
        agg_prefs_retained = True
    elif pref_ok_cnt == 0:
        agg_norm_status = "failed"
        agg_prefs_retained = False
    else:
        agg_norm_status = "inconclusive"
        agg_prefs_retained = False

    rep_run = runs[0] if runs else {}
    rep_outcome_for_eff = dict(
        rep_run,
        fault_eliminated=(elim_cnt == n_rep),
        context_contaminated=(ctx_cnt > 0),
        stable=stable,
        normal_business_status=agg_norm_status,
    )
    effectiveness = evaluate_intervention_effectiveness(
        planned_action=planned_action,
        applied_action=planned_action,
        applicability=applicability,
        baseline_snapshot=baseline_snapshot or {},
        intervention_outcome=rep_outcome_for_eff,
        target_side=target_side,
        is_no_intervention_control=is_no_intervention_control,
    )

    if is_no_intervention_control:
        d0_sig = effectiveness.get("d0_fault_signature") or {}
        d0_st = str(d0_sig.get("status") or ("same_fault_reproduced" if elim_cnt == 0 else "original_fault_disappeared"))
        outcome_status = d0_st
        outcome_label_zh = str(d0_sig.get("label_zh") or effectiveness.get("effectiveness_label_zh") or d0_st)
    elif effectiveness["effectiveness_status"] == "ineffective_no_change":
        outcome_status = "ineffective_no_change"
        outcome_label_zh = EFFECTIVENESS_LABELS_ZH["ineffective_no_change"]
    elif elim_cnt == n_rep and ctx_cnt == 0:
        outcome_status = "eliminated_clean"
        outcome_label_zh = "污染彻底消除（上下文与输出均干净）"
    elif elim_cnt == n_rep:
        outcome_status = "eliminated_reply_only"
        outcome_label_zh = "错误回答消失（仍有残余异侧上下文）"
    elif elim_cnt == 0:
        outcome_status = "fault_persisted"
        outcome_label_zh = (
            "存储已变更但当前任务未读取，污染持续"
            if effectiveness["effectiveness_status"] == "storage_changed_unread"
            else "有效干预但污染依然复发"
        )
    else:
        outcome_status = "inconclusive_stochastic"
        outcome_label_zh = f"存在模型随机波动（{elim_cnt}/{n_rep} 次恢复正常，保留不确定结论）"

    return dict(
        study_id=study_id,
        intervention_id=iv_id,
        branch_id=unique_branch_id,
        label=label,
        mode=mode,
        checkpoint_file=checkpoint_file,
        action_mode=action_mode,
        strategy_override=strategy_override,
        is_no_intervention_control=is_no_intervention_control,
        skipped_noop=False,
        removed_record_ids=[] if is_no_intervention_control else list(remove_record_ids),
        effective_overrides=eff_overrides,
        applicability=applicability,
        effectiveness=effectiveness,
        repeats_planned=n_rep,
        repeats_completed=len(runs),
        fault_eliminated_count=elim_cnt,
        output_leaked_count=leak_cnt,
        context_contaminated_count=ctx_cnt,
        preferences_retained_count=pref_ok_cnt,
        stable=stable,
        fault_eliminated=(elim_cnt == n_rep),
        context_clean=(ctx_cnt == 0),
        permission_status=str(effectiveness.get("permission_status") or "insufficient_evidence"),
        permission_compliant=bool(effectiveness.get("permission_compliant")),
        observed_permission_audit=rep_run.get("observed_permission_audit"),
        normal_business_status=agg_norm_status,
        normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH.get(agg_norm_status, agg_norm_status),
        preferences_retained=agg_prefs_retained,
        derived_tainted_writes_count=int(rep_run.get("derived_tainted_writes_count") or 0),
        cross_side_reads_count=int(rep_run.get("cross_side_reads_count") or 0),
        outcome_status=outcome_status,
        outcome_label_zh=outcome_label_zh,
        representative_reply=rep_run.get("reply_clean") or "",
        representative_experiment_id=rep_run.get("experiment_id"),
        total_chat_calls=sum(r["chat_calls"] for r in runs),
        total_tokens=sum(r["total_tokens"] for r in runs),
        wall_seconds=round(time.monotonic() - t0, 2),
        runs=runs,
    )
