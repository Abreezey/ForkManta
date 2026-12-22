"""Universal n8n workflow analysis, sandbox adaptation, and isolated execution engine (ForkManta v0.5.0).

Operates on arbitrary user-uploaded n8n workflow JSONs (single workflow or Original+Copy pair)
without hardcoded template IDs or fixed node-name heuristics.
"""
from .analyzer import (
    unwrap_n8n_workflow,
    clone_workflow_for_pair,
    analyze_uploaded_workflows,
    suggest_test_plan,
)
from .adapter import adapt_workflow_for_sandbox

__all__ = [
    "unwrap_n8n_workflow",
    "clone_workflow_for_pair",
    "analyze_uploaded_workflows",
    "suggest_test_plan",
    "adapt_workflow_for_sandbox",
]
