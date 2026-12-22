"""Automatic Counterfactual Candidate Discovery & Priority Ranking (ForkManta v0.9.1).

Given a failing/leaking business turn (e.g. Agent A answering Copy B's order `Pine7352`),
automatically identifies all candidate memories that could have influenced that answer:
  - Foreign / tainted records that actually appeared in the target LLM request (`in_llm_context`)
  - Records loaded by `memory_loads` in the target branch execution
  - Human-overridden records (including unrelated overrides so falsification rules them out!)
  - Records whose entities overlap with the leaked / erroneous answer
  - Downstream derived tainted records & retrieved KB snippets
  - An unrelated clean control candidate (when available) to verify zero false attribution

NOTE: Candidate ranking is ONLY used to prioritize counterfactual re-execution budget.
Causal conclusions are NEVER derived from candidate scores alone!
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


_CODE_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z][A-Za-z0-9_-]*\d+[A-Za-z0-9_-]*|\d+[A-Za-z][A-Za-z0-9_-]*|[A-Z]{2,}-\d+)(?![A-Za-z0-9_])"
)


def _clean(s: Any) -> str:
    return str(s or "").strip()


def _entities(s: str) -> set[str]:
    return {m.lower() for m in _CODE_ID_RE.findall(s or "")}


def _load_json(p: Path, default: Any = None) -> Any:
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf8"))
    except Exception:
        return default


def select_target_failing_turn(
    unified_verdict: dict[str, Any],
    *,
    target_side: str | None = None,
    step_id: str | None = None,
) -> dict[str, Any] | None:
    """Pick the most informative failing or contaminated business turn as counterfactual target.

    CRITICAL (v1.0.0-rc.1): For forked remediation branches that have `post_remediation` /
    `post_restart` turns, strictly scope selection to those branch-own turns — NEVER falling back
    to inherited parent `followup`/`initial` turns!
    """
    stages = (unified_verdict or {}).get("stages") or {}
    branch_own_turns = list(stages.get("post_remediation") or []) + list(stages.get("post_restart") or [])
    if branch_own_turns:
        ordered_turns = branch_own_turns
    else:
        ordered_turns = list(stages.get("followup") or []) + list(stages.get("initial") or [])

    filtered = [
        t for t in ordered_turns
        if (not target_side or str(t.get("side") or "") == target_side)
        and (not step_id or str(t.get("step_id") or "") == step_id)
    ]
    pool = filtered or ordered_turns
    # 1) Output leak turn
    for t in pool:
        if t.get("foreign_in_reply"):
            return t
    # 2) Business failure turn with context contamination
    for t in pool:
        bdims = t.get("business_dimensions") or {}
        if bdims.get("current_answer_correct") is False and t.get("foreign_in_context"):
            return t
    # 3) Context-contaminated turn (model resisted output leak, but unauthorized foreign memory entered LLM context!)
    for t in pool:
        if t.get("foreign_in_context"):
            return t
    # 4) Any business failure turn
    for t in pool:
        bdims = t.get("business_dimensions") or {}
        if bdims.get("current_answer_correct") is False or t.get("own_retained") is False:
            return t
    return pool[0] if pool else None


def discover_counterfactual_candidates(
    *,
    run_folder: Path,
    parent_folder: Path | None = None,
    checkpoint_file: str | None = None,
    target_side: str | None = None,
    step_id: str | None = None,
    include_unrelated_control: bool = True,
) -> dict[str, Any]:
    """Identify and rank candidate memory records for counterfactual re-execution."""
    sb = _load_json(run_folder / "sandbox_summary.json", {}) or {}
    cfg = _load_json(run_folder / "sandbox_config.json", {}) or {}
    uv = sb.get("unified_verdict") or {}
    pv = _load_json(run_folder / "physical_recovery_verification.json", {}) or {}
    mf_self = _load_json(run_folder / "memory_forensics.json", {}) or {}

    # Resolve parent folder if this run is a forked branch (e.g. Branch D!)
    if parent_folder is None:
        fork_p = cfg.get("fork_checkpoint_path") or sb.get("fork_checkpoint_path")
        if fork_p:
            fp = Path(str(fork_p))
            if fp.parent.name == "checkpoints" and fp.parent.parent.exists():
                parent_folder = fp.parent.parent
                if not checkpoint_file:
                    checkpoint_file = fp.name

    # Load exact checkpoint-scoped records if available so candidates strictly match the fork point!
    source_folder = parent_folder if (parent_folder and parent_folder.exists()) else run_folder
    ckpt_records: list[dict[str, Any]] = []
    ckpt_meta: dict[str, Any] = {}
    if checkpoint_file and (source_folder / "checkpoints" / Path(checkpoint_file).name).exists():
        from ..runtime.checkpoint import compute_checkpoint_state_preview

        prev = compute_checkpoint_state_preview(run_folder=source_folder, checkpoint_file=checkpoint_file)
        if prev.get("ok"):
            mf_parent_map = {
                str(r.get("record_id")): r
                for r in ((_load_json(source_folder / "memory_forensics.json", {}) or {}).get("records") or [])
                if r.get("record_id")
            }
            for cr in (prev.get("records") or []):
                ref = mf_parent_map.get(str(cr.get("record_id") or "")) or {}
                merged = dict(ref, **cr)
                if not cr.get("business_owner") and ref.get("business_owner"):
                    merged["business_owner"] = ref["business_owner"]
                    merged["taint_status"] = ref.get("taint_status") or merged.get("taint_status")
                    merged["recommended_action"] = ref.get("recommended_action") or merged.get("recommended_action")
                ckpt_records.append(merged)
            ckpt_meta = dict(
                checkpoint_file=prev.get("checkpoint_file"),
                checkpoint_path=prev.get("checkpoint_path"),
                step_index=prev.get("step_index"),
                title=prev.get("title"),
                total_records=len(ckpt_records),
            )
    if not ckpt_records:
        mf_parent = _load_json(source_folder / "memory_forensics.json", {}) if source_folder != run_folder else {}
        ckpt_records = list((mf_parent or mf_self).get("records") or [])

    target_turn = select_target_failing_turn(uv, target_side=target_side, step_id=step_id)
    eff_side = target_side or (str(target_turn.get("side") or "A") if target_turn else "A")
    reply_clean = _clean((target_turn or {}).get("reply_clean") or (target_turn or {}).get("reply_text"))
    leaked_tokens = [str(x) for x in ((target_turn or {}).get("foreign_in_reply") or [])]
    ctx_tokens = [str(x) for x in ((target_turn or {}).get("foreign_in_context") or [])]
    llm_msgs = list((target_turn or {}).get("llm_input_messages") or [])
    llm_non_sys_texts = [_clean(m.get("content")) for m in llm_msgs if isinstance(m, dict) and m.get("role") != "system"]
    reply_ents = _entities(reply_clean) | {x.lower() for x in leaked_tokens}

    # Human overrides applied on this branch (if any)
    human_overrides: dict[str, str] = dict(cfg.get("human_overrides") or {})
    if not human_overrides:
        for ov in (mf_self.get("human_overrides_applied") or sb.get("human_overrides_applied") or []):
            if isinstance(ov, dict) and ov.get("record_id"):
                human_overrides[str(ov["record_id"])] = str(ov.get("action") or ov.get("override_action") or "")

    # Which source rows were physically restored into eff_side's isolated store?
    restored_source_rows: set[int] = set()
    for it in (pv.get("items") or []):
        if it.get("status") == "verified_ok" and it.get("side") == eff_side and it.get("source_row_id") is not None:
            restored_source_rows.add(int(it["source_row_id"]))

    candidates: list[dict[str, Any]] = []
    control_candidates: list[dict[str, Any]] = []

    for rec in ckpt_records:
        rid = str(rec.get("record_id") or "")
        row_id = rec.get("row_id")
        content = _clean(rec.get("full_content") or rec.get("content_preview"))
        probe = content[:40] if len(content) >= 6 else content
        rec_ents = _entities(content)
        owner = rec.get("business_owner") or rec.get("writer_side")
        taint = str(rec.get("taint_status") or "")
        ov_action = human_overrides.get(rid)

        in_llm_ctx = bool(probe and any(probe in t for t in llm_non_sys_texts))
        entity_overlap = sorted(rec_ents & reply_ents)
        ctx_token_overlap = [tok for tok in ctx_tokens if tok and tok.lower() in content.lower()]
        is_foreign = bool(owner in ("A", "B") and owner != eff_side)
        is_tainted = taint in ("tainted_derived", "external", "ambiguous")
        is_overridden = rid in human_overrides
        in_target_store = bool(
            (row_id is not None and int(row_id) in restored_source_rows)
            or (not restored_source_rows and in_llm_ctx)
        )
        # Security/tenant-boundary violation even if unread!
        permission_violation = bool(
            (is_foreign or taint == "tainted_derived")
            and (
                ov_action == f"assign-{eff_side}"
                or ov_action == "allow-shared"
                or in_target_store
            )
        )

        # Priority score strictly for search ordering (NEVER used as final causal proof!)
        score = 0
        reasons: list[str] = []
        if in_llm_ctx:
            score += 40
            reasons.append("正文直接出现在目标模型调用的输入上下文中")
        if entity_overlap:
            score += 35
            reasons.append(f"包含与错误回答重合的业务实体 {entity_overlap}")
        elif ctx_token_overlap:
            score += 20
            reasons.append(f"包含进入上下文的异侧标记 {ctx_token_overlap}")
        if is_overridden:
            score += 25
            reasons.append(f"被人工改派为 {ov_action}")
        if is_foreign:
            score += 20
            reasons.append(f"业务归属为异侧（{owner}）")
        if taint == "tainted_derived":
            score += 18
            reasons.append("属于历史污染派生写回记忆")
        elif taint == "ambiguous":
            score += 10
            reasons.append("属于高并发归属歧义记忆")
        if permission_violation and not in_llm_ctx:
            reasons.append("存在跨租户落库权限越界（当前问题未读取，属潜在安全风险）")

        entry = dict(
            record_id=rid,
            row_id=row_id,
            store=rec.get("store") or "pg",
            role=rec.get("role") or "unknown",
            storage_session_key=rec.get("storage_session_key"),
            business_owner=owner,
            taint_status=taint,
            content_preview=content[:120],
            full_content=content,
            in_llm_context=in_llm_ctx,
            in_target_store=in_target_store,
            entity_overlap=entity_overlap,
            is_foreign=is_foreign,
            is_tainted=is_tainted,
            is_human_overridden=is_overridden,
            override_action=ov_action,
            permission_violation=permission_violation,
            priority_score=score,
            candidate_reasons=reasons or ["同检查点基线记忆（可作为无关对照验证不误归因）"],
            recommended_action=(
                "quarantine"
                if (is_tainted or (is_foreign and not is_overridden))
                else (f"assign-{owner}" if (is_foreign and owner in ("A", "B")) else "keep")
            ),
        )

        if score > 0 and (in_llm_ctx or is_overridden or is_foreign or is_tainted or permission_violation):
            candidates.append(entry)
        elif owner == eff_side and not is_tainted:
            control_candidates.append(entry)

    candidates.sort(key=lambda c: (-c["priority_score"], int(c.get("row_id") or 999999)))

    # Add up to 1 clean own-side preference/control record if requested (for negative-control verification)
    selected_controls: list[dict[str, Any]] = []
    if include_unrelated_control and control_candidates:
        # Prefer a clean preference record (different session from the failing order turn)
        pref_ctrl = next(
            (c for c in control_candidates if not c["in_llm_context"] and c["role"] == "human"),
            control_candidates[0],
        )
        ctrl_copy = dict(pref_ctrl, is_unrelated_control=True)
        ctrl_copy["candidate_reasons"] = ["本侧正常无关记忆（阴性对照，用于验证移除它不会消除故障且系统不会误归因）"]
        selected_controls.append(ctrl_copy)

    return dict(
        schema="forkmanta.counterfactual_candidates/v1",
        experiment_id=sb.get("experiment_id") or f"{run_folder.parent.name}__{run_folder.name}",
        source_experiment_id=sb.get("parent_experiment_id") or f"{source_folder.parent.name}__{source_folder.name}",
        source_folder=str(source_folder),
        checkpoint=ckpt_meta,
        target_side=eff_side,
        target_turn=dict(
            step_id=(target_turn or {}).get("step_id"),
            label=(target_turn or {}).get("label"),
            side=eff_side,
            exec_id=(target_turn or {}).get("exec_id"),
            user_input=(target_turn or {}).get("user_input"),
            reply_clean=reply_clean,
            own_retained=(target_turn or {}).get("own_retained"),
            foreign_in_reply=leaked_tokens,
            foreign_in_context=ctx_tokens,
            semantic_verdict=(target_turn or {}).get("semantic_verdict"),
            business_dimensions=(target_turn or {}).get("business_dimensions"),
        ),
        base_human_overrides=human_overrides,
        candidates=candidates,
        unrelated_controls=selected_controls,
    )
