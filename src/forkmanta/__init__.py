"""ForkManta SDK: interactive contamination analysis, semantic business verification, per-object recovery verification, and remediation sandbox."""

__version__ = "1.0.0"

from .core.verdict import (
    evaluate_lifecycle_verdict,
    extract_business_facts,
    strip_markdown_decorations,
)
from .discovery.auto_discovery import (
    analyze_expression,
    analyze_workflow_pair,
    discover_runtime_resources,
    explain_recovery_plan,
    synthesize_regression_tasks,
)
from .discovery.resources import discover as discover_backend_resources
from .export.packager import build_repaired_workflow_diff, export_deliverable_package
from .export.reimport_verifier import verify_exported_workflow_reimport
from .generic.analyzer import analyze_uploaded_workflows as analyze_workflow
from .generic.analyzer import build_effective_steps as generate_test_scenario
from .generic.coverage import analyze_execution_coverage
from .generic.input_engine import (
    build_structured_event_payload,
    infer_workflow_input_schema as infer_input_schema,
)
from .generic.runner import run_generic_workflow_session as run_isolated_experiment
from .graph.exporter import export_causal_graph
from .identity.resolver import (
    evaluate_n8n_expression,
    extract_platform_identity,
    resolve_execution_identities,
    resolve_identity_from_trace_and_flow,
)
from .isolation.planner import generate_remediation_options
from .provenance.engine import ProvenanceEngine
from .provenance.forensics import build_memory_forensics
from .counterfactual import (
    build_intervention_overrides,
    discover_counterfactual_candidates,
    execute_recommended_repair,
    run_counterfactual_intervention,
    run_counterfactual_study,
)
from .provenance.recurrence import analyze_recurrence_attribution
from .provenance.timeline import build_real_event_timeline
from .recovery.selective import apply_recovery_plan, record_resolution
from .recovery.verifier import (
    verify_pg_recovery_per_item,
    verify_physical_recovery_per_item,
    verify_qdrant_recovery_per_item,
    verify_redis_recovery_per_item,
)
from .verification.independent import (
    build_independent_ground_truth,
    evaluate_provenance_independent,
)
from .verification.semantic import (
    clean_reply_text,
    extract_structured_fact,
    match_identifier_strict,
    track_fact_evolution,
    verify_semantic_fact,
)
from .verification.verifier import verify_experiment_dir

__all__ = [
    "__version__",
    "ProvenanceEngine",
    "analyze_execution_coverage",
    "analyze_expression",
    "analyze_workflow",
    "analyze_workflow_pair",
    "apply_recovery_plan",
    "build_independent_ground_truth",
    "build_memory_forensics",
    "build_real_event_timeline",
    "analyze_recurrence_attribution",
    "build_repaired_workflow_diff",
    "build_structured_event_payload",
    "clean_reply_text",
    "discover_backend_resources",
    "discover_runtime_resources",
    "evaluate_lifecycle_verdict",
    "evaluate_n8n_expression",
    "evaluate_provenance_independent",
    "explain_recovery_plan",
    "export_causal_graph",
    "export_deliverable_package",
    "extract_business_facts",
    "extract_platform_identity",
    "extract_structured_fact",
    "generate_remediation_options",
    "generate_test_scenario",
    "infer_input_schema",
    "match_identifier_strict",
    "record_resolution",
    "resolve_execution_identities",
    "resolve_identity_from_trace_and_flow",
    "run_isolated_experiment",
    "strip_markdown_decorations",
    "synthesize_regression_tasks",
    "track_fact_evolution",
    "verify_experiment_dir",
    "verify_exported_workflow_reimport",
    "verify_pg_recovery_per_item",
    "verify_physical_recovery_per_item",
    "verify_qdrant_recovery_per_item",
    "verify_redis_recovery_per_item",
    "verify_semantic_fact",
]
