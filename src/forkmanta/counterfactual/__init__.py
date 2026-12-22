"""ForkManta Counterfactual Re-Execution Provenance & 3-Tier Minimal Security Repair Engine (v1.0.0-rc.1)."""
from .attribution import (
    build_counterfactual_graph,
    execute_recommended_repair,
    record_applied_repair_writeback,
    run_counterfactual_study,
)
from .candidates import discover_counterfactual_candidates, select_target_failing_turn
from .effectiveness import (
    D0_STATUS_LABELS_ZH,
    EFFECTIVENESS_LABELS_ZH,
    NORMAL_BUSINESS_LABELS_ZH,
    PERMISSION_STATUS_LABELS_ZH,
    audit_branch_permission_compliance,
    canonical_object_uid,
    check_plan_permission_compliance,
    compute_plan_assignments,
    evaluate_d0_fault_signature,
    evaluate_intervention_effectiveness,
    predict_intervention_applicability,
)
from .replay import (
    build_intervention_overrides,
    extract_task_scoped_retrievals,
    resolve_mode_checkpoint,
    run_counterfactual_intervention,
)

__all__ = [
    "D0_STATUS_LABELS_ZH",
    "EFFECTIVENESS_LABELS_ZH",
    "NORMAL_BUSINESS_LABELS_ZH",
    "PERMISSION_STATUS_LABELS_ZH",
    "audit_branch_permission_compliance",
    "build_counterfactual_graph",
    "build_intervention_overrides",
    "canonical_object_uid",
    "check_plan_permission_compliance",
    "compute_plan_assignments",
    "discover_counterfactual_candidates",
    "evaluate_d0_fault_signature",
    "evaluate_intervention_effectiveness",
    "execute_recommended_repair",
    "extract_task_scoped_retrievals",
    "predict_intervention_applicability",
    "record_applied_repair_writeback",
    "resolve_mode_checkpoint",
    "run_counterfactual_intervention",
    "run_counterfactual_study",
    "select_target_failing_turn",
]
