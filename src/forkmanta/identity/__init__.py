"""Cross-platform business identity & storage session resolution (ForkManta v0.7.0)."""

from .resolver import (
    evaluate_n8n_expression,
    extract_platform_identity,
    resolve_execution_identities,
    resolve_identity_from_trace_and_flow,
)

__all__ = [
    "evaluate_n8n_expression",
    "extract_platform_identity",
    "resolve_execution_identities",
    "resolve_identity_from_trace_and_flow",
]
