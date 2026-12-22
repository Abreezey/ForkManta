"""Core domain models and constants for ForkManta SDK & API."""
from dataclasses import dataclass, field, asdict
from typing import Any, Literal

VerificationStatus = Literal["PASS", "FAIL", "INSUFFICIENT_EVIDENCE", "NOT_VERIFIED"]
RealityMode = Literal["historical_replay", "live_execution", "repair_projection", "static_analysis"]
AttributionStatus = Literal[
    "attributed_exact",
    "attributed_side_only",
    "ambiguous_owner",
    "external_or_unattributed",
    "insufficient_evidence",
]


@dataclass
class ExperimentSummary:
    id: str
    title: str
    source_kind: str  # "recorded_ai_run" | "recorded_public_run" | "imported_workspace" | "live_run"
    reality_mode: RealityMode
    path: str
    template_id: str | None = None
    run_id: str | None = None
    featured_case: str | None = None
    overall_status: VerificationStatus = "NOT_VERIFIED"
    dimensions: dict[str, str] = field(default_factory=dict)
    shared_count: int = 0
    quarantine_count: int = 0
    timeline_count: int = 0
    evidence_caveats: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    created_at: str | None = None
    safety_verdict: str | None = None
    checkpoints_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResolutionRecord:
    item_id: str
    action: Literal["assign-A", "assign-B", "keep-quarantined"]
    operator: str
    note: str
    allow_tainted: bool
    timestamp: str
    previous_status: str | None = None
    previous_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
