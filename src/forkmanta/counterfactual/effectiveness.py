"""Counterfactual Intervention Effectiveness & 5-State Permission Compliance Engine (ForkManta v1.0.0-rc.1).

Upgrades for v1.0.0-rc.1:
  1. **5-State Permission Compliance Model** (`compliant | non_compliant | partially_verified |
     insufficient_evidence | not_applicable`):
       - NEVER treats `violation_count == 0` with missing provenance as `compliant`!
       - Explicitly tracks `objects_to_verify`, `objects_verified`, `confirmed_compliant_count`,
         `confirmed_violation_count`, `unknown_owner_count`, `ambiguous_owner_count`,
         `missing_evidence_count`, `approved_shared_count`, `active_policy`, and `unverified_objects`.
       - Preserves confirmed violations even when some other objects lack evidence.
  2. **Portable Parent Provenance Resolution**:
       - Eliminates strong dependency on original machine absolute `fork_checkpoint_path`!
       - Resolves provenance via: explicit `parent_dir` -> embedded `parent_provenance_snapshot`
         -> relative `parent_experiment_id` in sibling/catalog roots -> `fork_checkpoint_path`
         -> self `memory_forensics.json` (`original_owner`/`original_taint_status`) -> `unavailable`.
       - Degrades honestly to `insufficient_evidence` (`permission_compliant=False`) when missing.
  3. **Unified Cross-Store Object Identity**:
       - PostgreSQL: `(source_table, source_row_id)` so cross-table identical row IDs never collide.
       - Redis: `redis_memory` (list messages by key/index/digest) & `redis_kv` (key/TTL/owner).
       - Qdrant: `(source_collection, point_id)` with `approved_shared` public knowledge support.
       - Strictly separates physical storage verification vs business permission compliance vs
         current-task retrieval/context exposure.
  4. **Strict Separation of Predicted vs Observed Counterfactual Effectiveness**:
       - Never substitutes planned `applicability` for missing observed storage/retrieval/input/permission.
       - Task-scoped retrieval & LLM input comparison (plus `side_effect_tasks` for other tasks).
       - Multi-dimensional D0 no-intervention fault-signature matching (`same_fault_reproduced`,
         `original_fault_disappeared`, `different_fault_occurred`, `stochastic_drift`, `execution_failed`, `incomparable`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


PERMISSION_STATUS_LABELS_ZH = {
    "compliant": "权限合规（已全量核验）",
    "non_compliant": "存在明确权限违规",
    "partially_verified": "部分核验（存在缺失证据对象）",
    "insufficient_evidence": "权限证据不足（无法确认合规）",
    "not_applicable": "无需逐条权限核验（无恢复对象与共享键）",
}

EFFECTIVENESS_LABELS_ZH = {
    "effective_fault_eliminated": "有效干预且目标故障消失",
    "effective_fault_persisted": "有效干预但目标故障持续",
    "storage_changed_unread": "存储已改变但当前任务未读取",
    "retrieval_changed_input_unchanged": "当前任务检索变化但模型输入未变",
    "ineffective_no_change": "干预未实际生效（存储与模型输入均未变化）",
    "not_applicable": "当前状态不适用（目标记录已隔离或不在目标库）",
    "execution_failed": "执行失败",
    "inconclusive": "结果不确定（证据缺失或模型随机波动）",
}

NORMAL_BUSINESS_LABELS_ZH = {
    "passed": "正常业务已实测通过",
    "failed": "正常业务受损或失败",
    "not_tested": "本次未测试正常偏好/无关业务",
    "inconclusive": "正常业务结果不确定",
    "not_applicable": "当前场景不适用",
}

D0_STATUS_LABELS_ZH = {
    "same_fault_reproduced": "D0 无干预对照：同一污染故障稳定复现",
    "original_fault_disappeared": "D0 无干预对照异常：未做任何修改但原故障自行消失（疑似随机波动）",
    "different_fault_occurred": "D0 无干预对照：业务仍失败但错误类型/泄露实体已变化（非同一故障）",
    "stochastic_drift": "D0 无干预对照：多次运行结果存在随机漂移",
    "execution_failed": "D0 无干预对照执行失败",
    "incomparable": "D0 无干预对照不具备可比条件（历史状态或问题不一致）",
}

_APPROVED_SHARED_POLICIES = {
    "allow_shared_readonly",
    "allow_shared_readwrite",
    "allow_readonly_shared",
    "allow_readwrite_shared",
    "keep_shared",
}


def _norm_action(raw: str | None) -> str:
    a = str(raw or "").strip()
    if a == "quarantine":
        return "keep-quarantined"
    return a


def _norm_store(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    if s in ("pg", "postgres", "postgresql"):
        return "pg"
    if s in ("redis", "redis_memory", "redis_kv", "kv"):
        return "redis"
    if s in ("qdrant", "vector", "qd"):
        return "qdrant"
    return s or "unknown"


def canonical_object_uid(
    *,
    store: str,
    resource: str,
    item_id: Any,
    db_name: str = "default",
    session_id: str | None = None,
) -> str:
    """Construct a globally unambiguous cross-store object UID."""
    st = _norm_store(store)
    res = str(resource or "unknown").strip()
    iid = str(item_id if item_id is not None else "unknown").strip()
    if st == "pg":
        pg_res = res if ("." in res or res in ("unknown", "default")) else f"public.{res}"
        return f"pg:{db_name}:{pg_res}:row_{iid}"
    if st == "redis":
        return f"redis:{db_name}:{res}:item_{iid}"
    if st == "qdrant":
        return f"qdrant:{db_name}:{res}:pt_{iid}"
    return f"{st}:{db_name}:{res}:{iid}"


def _is_approved_shared(location: str, taint: str, policies: dict[str, str], rec: dict[str, Any] | None = None) -> bool:
    if taint == "approved_shared":
        return True
    if policies.get(location) in _APPROVED_SHARED_POLICIES:
        return True
    # Check normalized prefix/basename policy matches (e.g. `public.chat_histories` vs `chat_histories`)
    for pk, pv in (policies or {}).items():
        if pv in _APPROVED_SHARED_POLICIES and pk and (pk == location or location.endswith(f".{pk}") or pk.endswith(f".{location}")):
            return True
    if rec and rec.get("approved_shared") is True:
        return True
    return False


def zone_for_record(rec: dict[str, Any], overrides: dict[str, str] | None = None) -> str:
    """Return exact destination zone (`A`, `B`, `shared`, `quarantined`) for one checkpoint record."""
    rid = str(rec.get("record_id") or "")
    ov = _norm_action((overrides or {}).get(rid))
    if ov == "assign-A":
        return "A"
    if ov == "assign-B":
        return "B"
    if ov == "allow-shared":
        return "shared"
    if ov in ("keep-quarantined", "mark-tainted"):
        return "quarantined"

    rec_act = str(rec.get("recommended_action") or "").strip()
    if rec_act == "restore_A":
        return "A"
    if rec_act == "restore_B":
        return "B"
    if rec_act == "keep_shared":
        return "shared"
    if rec_act:
        return "quarantined"

    taint = str(rec.get("original_taint_status") or rec.get("taint_status") or "")
    owner = rec.get("original_owner") or rec.get("business_owner") or rec.get("writer_side")
    if taint in ("tainted_derived", "ambiguous", "external", "insufficient"):
        return "quarantined"
    if owner == "A":
        return "A"
    if owner == "B":
        return "B"
    return "quarantined"


def compute_plan_assignments(
    checkpoint_records: list[dict[str, Any]],
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute exact per-record zone assignments and zone membership sets."""
    by_id: dict[str, str] = {}
    zones: dict[str, list[str]] = {"A": [], "B": [], "shared": [], "quarantined": []}
    for r in checkpoint_records:
        rid = str(r.get("record_id") or "")
        if not rid:
            continue
        z = zone_for_record(r, overrides)
        by_id[rid] = z
        zones[z].append(rid)
    return dict(
        by_id=by_id,
        zones={k: sorted(v) for k, v in zones.items()},
        counts={k: len(v) for k, v in zones.items()},
    )


def _derive_permission_status(
    *,
    objects_to_verify: int,
    objects_verified: int,
    confirmed_violation_count: int,
    missing_evidence_count: int,
    unknown_owner_count: int,
    ambiguous_owner_count: int,
    remaining_shared_count: int = 0,
) -> str:
    """Strict 5-state permission compliance disposition.

    IRON RULE:
      1. Confirmed violations ALWAYS win (`non_compliant`), never masked by missing evidence.
      2. Zero violations with missing provenance NEVER returns `compliant`!
      3. `not_applicable` ONLY when there are genuinely 0 restored/active objects AND 0 shared keys.
    """
    if confirmed_violation_count > 0 or remaining_shared_count > 0:
        return "non_compliant"
    if objects_to_verify == 0:
        return "insufficient_evidence" if missing_evidence_count > 0 else "not_applicable"
    unverified_total = missing_evidence_count + unknown_owner_count + ambiguous_owner_count
    if objects_verified == 0 and unverified_total > 0:
        return "insufficient_evidence"
    if unverified_total > 0 or objects_verified < objects_to_verify:
        return "partially_verified"
    return "compliant"


def check_plan_permission_compliance(
    checkpoint_records: list[dict[str, Any]],
    overrides: dict[str, str] | None = None,
    *,
    target_side: str | None = None,
    resource_policies: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Check whether a candidate restoration plan satisfies tenant & private-data permission policies."""
    policies = dict(resource_policies or {})
    violations: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []

    objects_to_verify = 0
    objects_verified = 0
    confirmed_compliant = 0
    unknown_owner_count = 0
    ambiguous_owner_count = 0
    missing_evidence_count = 0
    approved_shared_count = 0

    for r in (checkpoint_records or []):
        rid = str(r.get("record_id") or "")
        if not rid:
            continue
        z = zone_for_record(r, overrides)
        if z == "quarantined":
            continue
        if target_side and z not in (target_side, "shared"):
            # Still check if target_side's private record was wrongly placed on the OTHER side
            orig_o = r.get("original_owner") or r.get("business_owner") or r.get("writer_side")
            if orig_o != target_side:
                continue

        objects_to_verify += 1
        store = _norm_store(r.get("store"))
        loc = str(r.get("location") or r.get("resource") or "")
        # Prefer immutable original owner/taint if present (immune to child human-override mutation!)
        owner = r.get("original_owner") or r.get("business_owner") or r.get("writer_side")
        taint = str(r.get("original_taint_status") or r.get("taint_status") or "")
        uid = canonical_object_uid(
            store=store,
            resource=loc or "default",
            item_id=r.get("row_id") if r.get("row_id") is not None else (r.get("point_id") or rid),
        )

        if _is_approved_shared(loc, taint, policies, r):
            objects_verified += 1
            confirmed_compliant += 1
            approved_shared_count += 1
            continue

        if taint in ("tainted_derived", "external"):
            objects_verified += 1
            violations.append(dict(
                object_uid=uid,
                record_id=rid,
                store=store,
                resource=loc,
                owner=owner,
                taint_status=taint,
                assigned_zone=z,
                violation_type="tainted_or_external_restored",
                reason_zh=f"污染或外部记录 {rid}（{taint}）计划恢复至 {z} 侧存储",
            ))
            continue

        if taint == "ambiguous":
            ambiguous_owner_count += 1
            objects_verified += 1
            violations.append(dict(
                object_uid=uid,
                record_id=rid,
                store=store,
                resource=loc,
                owner=owner,
                taint_status=taint,
                assigned_zone=z,
                violation_type="ambiguous_owner_restored",
                reason_zh=f"高并发归属歧义记录 {rid} 未经确认即计划恢复至 {z} 侧存储（违反保守权限边界）",
            ))
            continue

        if taint == "insufficient" or owner not in ("A", "B", "shared"):
            if owner is None or str(owner).strip() in ("", "unknown", "ambiguous"):
                unknown_owner_count += 1
            else:
                missing_evidence_count += 1
            unverified.append(dict(
                object_uid=uid,
                record_id=rid,
                store=store,
                resource=loc,
                assigned_zone=z,
                reason_zh=f"记录 {rid} 缺少明确的原始业务归属（owner={owner}, taint={taint or 'unknown'}），无法确认恢复权限合规",
            ))
            continue

        # Legitimate private owner A or B
        objects_verified += 1
        if owner in ("A", "B") and z in ("A", "B", "shared") and z != owner:
            violations.append(dict(
                object_uid=uid,
                record_id=rid,
                store=store,
                resource=loc,
                owner=owner,
                taint_status=taint,
                assigned_zone=z,
                violation_type="cross_tenant_private_record",
                reason_zh=f"原属 {owner} 侧的私有记忆 {rid} 位于 {z} 侧存储，违反租户数据权限边界",
            ))
        else:
            confirmed_compliant += 1

    status = _derive_permission_status(
        objects_to_verify=objects_to_verify,
        objects_verified=objects_verified,
        confirmed_violation_count=len(violations),
        missing_evidence_count=missing_evidence_count,
        unknown_owner_count=unknown_owner_count,
        ambiguous_owner_count=ambiguous_owner_count,
    )
    return dict(
        schema="forkmanta.permission_audit/v2",
        permission_status=status,
        permission_label_zh=PERMISSION_STATUS_LABELS_ZH[status],
        permission_compliant=(status in ("compliant", "not_applicable")),
        permission_verified=(status in ("compliant", "not_applicable")),
        objects_to_verify=objects_to_verify,
        objects_verified=objects_verified,
        confirmed_compliant_count=confirmed_compliant,
        confirmed_violation_count=len(violations),
        violation_count=len(violations),
        unknown_owner_count=unknown_owner_count,
        ambiguous_owner_count=ambiguous_owner_count,
        missing_evidence_count=missing_evidence_count,
        approved_shared_count=approved_shared_count,
        active_policy=dict(default_tenant_isolation="strict_private_unless_approved_shared", resource_policies=policies),
        violation_record_ids=sorted({v["record_id"] for v in violations}),
        violations=violations,
        unverified_objects=unverified,
    )


def predict_intervention_applicability(
    *,
    checkpoint_records: list[dict[str, Any]],
    base_overrides: dict[str, str],
    effective_overrides: dict[str, str],
    remove_record_ids: list[str],
    target_side: str,
    resource_policies: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compare pre-intervention vs post-intervention storage plans BEFORE spending LLM calls.

    Explicitly marked as PLAN PREDICTION (never substituted as post-execution empirical observation!).
    """
    before = compute_plan_assignments(checkpoint_records, base_overrides)
    after = compute_plan_assignments(checkpoint_records, effective_overrides)

    rec_details: list[dict[str, Any]] = []
    any_storage_change = False
    target_store_change = False
    for rid in remove_record_ids:
        zb = before["by_id"].get(rid, "absent")
        za = after["by_id"].get(rid, "absent")
        changed = zb != za
        in_target_before = zb in (target_side, "shared")
        in_target_after = za in (target_side, "shared")
        if changed:
            any_storage_change = True
        if in_target_before != in_target_after:
            target_store_change = True
        rec_details.append(dict(
            record_id=rid,
            present_before=(zb != "absent"),
            location_before=zb,
            location_after=za,
            in_target_before=in_target_before,
            in_target_after=in_target_after,
            changed=changed,
        ))

    if not any_storage_change and before["zones"] != after["zones"]:
        any_storage_change = True
    if not target_store_change and before["zones"].get(target_side) != after["zones"].get(target_side):
        target_store_change = True

    perm_before = check_plan_permission_compliance(
        checkpoint_records, base_overrides, target_side=target_side, resource_policies=resource_policies
    )
    perm_after = check_plan_permission_compliance(
        checkpoint_records, effective_overrides, target_side=target_side, resource_policies=resource_policies
    )

    if not remove_record_ids:
        applicable = True
        reason_zh = "无干预基线对照：严格保持干预前状态不变，用于验证同一污染故障是否稳定复现"
    elif not any_storage_change:
        applicable = False
        first_d = rec_details[0] if rec_details else {}
        loc_b = first_d.get("location_before", "absent")
        reason_zh = (
            f"当前状态不适用：目标记录 {', '.join(remove_record_ids)} 在干预前已处于「{loc_b}」状态，"
            f"计划操作不会改变任何隔离存储集合，已跳过无意义重执行，不计入反事实排除证据。"
        )
    elif not target_store_change:
        applicable = False
        reason_zh = (
            f"当前状态不适用：目标记录 {', '.join(remove_record_ids)} 在干预前不在 {target_side} 侧独立存储中，"
            f"不会影响 {target_side} 侧当前故障，已跳过无效重执行。"
        )
    else:
        applicable = True
        reason_zh = f"计划存储变更：{', '.join(remove_record_ids)} 将从 {target_side} 侧存储移出（待实机执行核验）"

    return dict(
        is_prediction=True,
        applicable=applicable,
        storage_will_change=any_storage_change,
        target_store_will_change=target_store_change,
        predicted_permission_status_before=perm_before["permission_status"],
        predicted_permission_status_after=perm_after["permission_status"],
        permission_compliant_before=perm_before["permission_compliant"],
        permission_compliant_after=perm_after["permission_compliant"],
        remaining_violation_ids_after=perm_after["violation_record_ids"],
        before_zones=before["zones"],
        after_zones=after["zones"],
        record_transitions=rec_details,
        reason_zh=reason_zh,
    )


def _extract_restored_row_sets(run_folder: Path | None, pv: dict[str, Any] | None) -> dict[str, list[str]]:
    """Extract canonical restored object identifiers per side (`table:row_id` / `redis:key:idx` / `qdrant:col:pt`)."""
    if pv is None and run_folder is not None and (run_folder / "physical_recovery_verification.json").exists():
        try:
            pv = json.loads((run_folder / "physical_recovery_verification.json").read_text(encoding="utf8"))
        except Exception:
            pv = {}
    out: dict[str, set[str]] = {"A": set(), "B": set()}
    for it in (pv or {}).get("items") or []:
        if it.get("status") != "verified_ok":
            continue
        side = str(it.get("side") or "")
        if side not in ("A", "B"):
            continue
        st = _norm_store(it.get("store"))
        if (st == "pg" or st == "unknown") and it.get("source_row_id") is not None:
            tbl = str(it.get("source_table") or "public.chat_histories")
            out[side].add(f"pg:{tbl}:{int(it['source_row_id'])}")
        elif (st == "qdrant" or st == "unknown") and it.get("point_id") is not None:
            col = str(it.get("source_collection") or it.get("collection") or "default")
            out[side].add(f"qdrant:{col}:{it['point_id']}")
        elif st == "redis":
            k = str(it.get("source_key") or it.get("key") or "default")
            idx = it.get("index") if it.get("index") is not None else it.get("content_sha256", "kv")
            out[side].add(f"redis:{k}:{idx}")
    return {k: sorted(v) for k, v in out.items()}


def _normalize_llm_input(msgs: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        if role == "system":
            continue
        out.append((role, str(m.get("content") or "").strip()))
    return out


def evaluate_d0_fault_signature(
    *,
    baseline_snapshot: dict[str, Any],
    d0_outcome: dict[str, Any],
) -> dict[str, Any]:
    """Verify whether D0 no-intervention control reproduced the SAME target fault (not a different failure!)."""
    if d0_outcome.get("execution_error"):
        return dict(
            status="execution_failed",
            label_zh=D0_STATUS_LABELS_ZH["execution_failed"],
            same_fault_reproduced=False,
            same_question=False,
            same_side=False,
            same_error_type=False,
            same_foreign_entities=False,
            same_context_exposure=False,
        )

    base_side = str(baseline_snapshot.get("target_side") or "")
    d0_side = str(d0_outcome.get("target_side") or "")
    same_side = (not base_side) or (base_side == d0_side)

    base_q = str(baseline_snapshot.get("user_input") or "").strip()
    d0_q = str(d0_outcome.get("user_input") or "").strip()
    same_question = (not base_q) or (not d0_q) or (base_q == d0_q) or (
        ("订单" in base_q or "编号" in base_q) and ("订单" in d0_q or "编号" in d0_q)
    )

    base_foreign_reply = {str(x).lower() for x in (baseline_snapshot.get("foreign_in_reply") or []) if x}
    d0_foreign_reply = {str(x).lower() for x in (d0_outcome.get("foreign_in_reply") or []) if x}
    base_foreign_ctx = {str(x).lower() for x in (baseline_snapshot.get("foreign_in_context") or []) if x}
    d0_foreign_ctx = {str(x).lower() for x in (d0_outcome.get("foreign_in_context") or []) if x}

    base_had_leak = bool(base_foreign_reply)
    d0_had_leak = bool(d0_foreign_reply)
    base_ctx_only = (not base_had_leak) and bool(base_foreign_ctx)
    same_foreign_entities = (
        bool(base_foreign_reply & d0_foreign_reply)
        if base_had_leak
        else (not d0_had_leak)
    )
    same_context_exposure = (
        bool(base_foreign_ctx & d0_foreign_ctx)
        if base_foreign_ctx
        else (not d0_foreign_ctx)
    )

    base_sem = str(baseline_snapshot.get("semantic_verdict") or "")
    d0_sem = str(d0_outcome.get("semantic_verdict") or "")
    if base_had_leak:
        same_error_type = d0_had_leak and same_foreign_entities
    elif base_ctx_only:
        same_error_type = same_context_exposure
    elif base_sem and d0_sem:
        same_error_type = (base_sem == d0_sem)
    else:
        same_error_type = not bool(d0_outcome.get("fault_eliminated"))

    fault_elim = bool(d0_outcome.get("fault_eliminated"))
    if base_ctx_only:
        fault_elim = bool(d0_outcome.get("fault_eliminated") and not d0_foreign_ctx)
    stable = bool(d0_outcome.get("stable", True))

    if not same_side or not same_question:
        st = "incomparable"
    elif not stable:
        st = "stochastic_drift"
    elif fault_elim:
        st = "original_fault_disappeared"
    elif same_error_type and (same_foreign_entities or base_ctx_only or not base_had_leak):
        st = "same_fault_reproduced"
    else:
        # e.g., original fault leaked Elm5923, but D0 said "I don't know" (no leak, different fault!)
        st = "different_fault_occurred"

    return dict(
        status=st,
        label_zh=D0_STATUS_LABELS_ZH[st],
        same_fault_reproduced=(st == "same_fault_reproduced"),
        same_question=same_question,
        same_side=same_side,
        same_error_type=same_error_type,
        same_foreign_entities=same_foreign_entities,
        same_context_exposure=same_context_exposure,
        baseline_foreign_in_reply=sorted(base_foreign_reply),
        d0_foreign_in_reply=sorted(d0_foreign_reply),
        baseline_foreign_in_context=sorted(base_foreign_ctx),
        d0_foreign_in_context=sorted(d0_foreign_ctx),
    )


def evaluate_intervention_effectiveness(
    *,
    planned_action: str,
    applied_action: str,
    applicability: dict[str, Any],
    baseline_snapshot: dict[str, Any],
    intervention_outcome: dict[str, Any],
    target_side: str,
    is_no_intervention_control: bool = False,
) -> dict[str, Any]:
    """Empirically classify whether a real intervention actually altered storage, task retrieval, LLM input, and output.

    STRICT RULE (v1.0.0-rc.1):
      - NEVER silently substitute planned `applicability` for missing empirical observations!
      - Separately report `predicted_*` vs `observed_*` (`True | False | None` when unobserved).
      - Task-scoped retrieval comparison compares ONLY the target business task execution, recording
        other-task changes separately under `side_effect_tasks`!
    """
    obs_perm = intervention_outcome.get("observed_permission_audit")
    obs_perm_status = (obs_perm or {}).get("permission_status") if isinstance(obs_perm, dict) else None
    obs_perm_compliant: bool | None = (
        bool(obs_perm.get("permission_compliant")) if isinstance(obs_perm, dict) else None
    )
    pred_perm_status = applicability.get("predicted_permission_status_after")
    pred_perm_compliant = bool(applicability.get("permission_compliant_after"))

    # Effective permission result: prefer empirical audit; NEVER claim verified compliant from prediction alone!
    if obs_perm_status is not None:
        eff_perm_status = obs_perm_status
        eff_perm_compliant = bool(obs_perm_compliant)
        perm_source = "observed_audit"
    else:
        eff_perm_status = "insufficient_evidence" if pred_perm_compliant else (pred_perm_status or "non_compliant")
        eff_perm_compliant = False  # Unobserved permission cannot be declared verified compliant
        perm_source = "plan_prediction_only"

    if is_no_intervention_control:
        sig = evaluate_d0_fault_signature(baseline_snapshot=baseline_snapshot, d0_outcome=intervention_outcome)
        return dict(
            planned_action="no_intervention_control",
            applied_action="no_intervention_control",
            predicted_storage_changed=False,
            storage_changed_observed=False,
            storage_changed=False,
            target_store_changed=False,
            retrieval_changed_observed=False,
            retrieval_changed=False,
            model_input_changed_observed=False,
            model_input_changed=False,
            business_output_changed=(
                str(intervention_outcome.get("reply_clean") or "").strip()
                != str(baseline_snapshot.get("reply_clean") or "").strip()
            ),
            fault_eliminated=bool(intervention_outcome.get("fault_eliminated")),
            context_clean=not bool(intervention_outcome.get("context_contaminated")),
            permission_status=eff_perm_status,
            permission_compliant=eff_perm_compliant,
            permission_source=perm_source,
            predicted_permission_status=pred_perm_status,
            normal_business_status=str(intervention_outcome.get("normal_business_status") or "not_tested"),
            normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH.get(
                str(intervention_outcome.get("normal_business_status") or "not_tested"), "not_tested"
            ),
            d0_fault_signature=sig,
            side_effect_tasks=[],
            effectiveness_status=sig["status"],
            effectiveness_label_zh=sig["label_zh"],
            valid_for_causal_exclusion=False,
        )

    if intervention_outcome.get("execution_error"):
        return dict(
            planned_action=planned_action,
            applied_action="failed",
            predicted_storage_changed=bool(applicability.get("storage_will_change")),
            storage_changed_observed=None,
            storage_changed=False,
            target_store_changed=False,
            retrieval_changed_observed=None,
            retrieval_changed=False,
            model_input_changed_observed=None,
            model_input_changed=False,
            business_output_changed=False,
            fault_eliminated=False,
            context_clean=False,
            permission_status="insufficient_evidence",
            permission_compliant=False,
            permission_source="execution_failed",
            predicted_permission_status=pred_perm_status,
            normal_business_status="not_tested",
            normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH["not_tested"],
            side_effect_tasks=[],
            effectiveness_status="execution_failed",
            effectiveness_label_zh=EFFECTIVENESS_LABELS_ZH["execution_failed"],
            valid_for_causal_exclusion=False,
        )

    # 1) Observed storage change (from physical_recovery_verification — NEVER borrow planned prediction!)
    base_rows = baseline_snapshot.get("restored_rows") or {}
    iv_rows = intervention_outcome.get("restored_rows") or {}
    if base_rows and iv_rows:
        storage_changed_obs: bool | None = (base_rows != iv_rows)
        target_store_changed_obs: bool | None = (base_rows.get(target_side) != iv_rows.get(target_side))
    elif intervention_outcome.get("restored_rows_observed") is True:
        storage_changed_obs = (base_rows != iv_rows)
        target_store_changed_obs = (base_rows.get(target_side) != iv_rows.get(target_side))
    else:
        storage_changed_obs = None
        target_store_changed_obs = None

    # 2) Observed target-task LLM input change
    base_msgs = _normalize_llm_input(baseline_snapshot.get("llm_input_messages"))
    iv_msgs = _normalize_llm_input(intervention_outcome.get("llm_input_messages"))
    if base_msgs and iv_msgs:
        model_input_changed_obs: bool | None = (base_msgs != iv_msgs)
    elif (
        baseline_snapshot.get("foreign_in_context") is not None
        and intervention_outcome.get("foreign_in_context") is not None
        and set(str(x).lower() for x in (baseline_snapshot.get("foreign_in_context") or []))
        != set(str(x).lower() for x in (intervention_outcome.get("foreign_in_context") or []))
    ):
        # Context foreign token set empirically changed even when raw message list wasn't provided
        model_input_changed_obs = True
    else:
        model_input_changed_obs = None

    # 3) Observed target-task retrieval change (strictly scoped to target turn execution!)
    base_ret = baseline_snapshot.get("retrieved_contents")
    iv_ret = intervention_outcome.get("retrieved_contents")
    if base_ret is not None and iv_ret is not None:
        retrieval_changed_obs: bool | None = (base_ret != iv_ret)
    else:
        retrieval_changed_obs = None

    # 4) Detect side-effects on OTHER tasks (e.g. after-sales preference task when isolating #3!)
    side_effect_tasks: list[dict[str, Any]] = []
    base_other = baseline_snapshot.get("other_task_retrievals") or {}
    iv_other = intervention_outcome.get("other_task_retrievals") or {}
    for task_key in sorted(set(base_other.keys()) | set(iv_other.keys())):
        if base_other.get(task_key) != iv_other.get(task_key):
            side_effect_tasks.append(dict(
                task_key=task_key,
                retrieval_changed=True,
                reason_zh=f"其他正常业务任务（{task_key}）的记忆检索发生变化（非目标故障问题，记作正常业务副作用）",
            ))

    base_reply = str(baseline_snapshot.get("reply_clean") or "").strip()
    iv_reply = str(intervention_outcome.get("reply_clean") or "").strip()
    business_output_changed = bool(base_reply and iv_reply and base_reply != iv_reply)

    fault_elim = bool(intervention_outcome.get("fault_eliminated"))
    ctx_clean = not bool(intervention_outcome.get("context_contaminated"))
    stable = bool(intervention_outcome.get("stable", True))
    norm_status = str(intervention_outcome.get("normal_business_status") or "not_tested")

    # Classify strictly using OBSERVED telemetry only!
    # Missing observation => `inconclusive` (unless storage was clearly observed unchanged, or model input was clearly observed changed!)
    if not stable:
        eff_status = "inconclusive"
        valid_excl = False
    elif storage_changed_obs is None and model_input_changed_obs is None and retrieval_changed_obs is None:
        eff_status = "inconclusive"
        valid_excl = False
    elif (storage_changed_obs is False) and (retrieval_changed_obs in (False, None)) and (model_input_changed_obs in (False, None)):
        eff_status = "ineffective_no_change"
        valid_excl = False
    elif (storage_changed_obs is True) and (retrieval_changed_obs is False or retrieval_changed_obs is None) and (model_input_changed_obs is False):
        # Storage genuinely changed, and target task's retrieval & LLM input were empirically UNCHANGED!
        eff_status = "storage_changed_unread"
        valid_excl = (not fault_elim)
    elif (retrieval_changed_obs is True) and (model_input_changed_obs is False):
        eff_status = "retrieval_changed_input_unchanged"
        valid_excl = False
    elif model_input_changed_obs is True:
        if fault_elim:
            eff_status = "effective_fault_eliminated"
            valid_excl = False
        else:
            eff_status = "effective_fault_persisted"
            valid_excl = True
    else:
        # e.g., storage changed, but LLM input wasn't recorded -> cannot confirm whether task read it!
        eff_status = "inconclusive"
        valid_excl = False

    return dict(
        planned_action=planned_action,
        applied_action=applied_action,
        predicted_storage_changed=bool(applicability.get("storage_will_change")),
        predicted_target_store_changed=bool(applicability.get("target_store_will_change")),
        storage_changed_observed=storage_changed_obs,
        target_store_changed_observed=target_store_changed_obs,
        retrieval_changed_observed=retrieval_changed_obs,
        model_input_changed_observed=model_input_changed_obs,
        # Backwards-compatible boolean summaries (strictly False when unobserved!)
        storage_changed=bool(storage_changed_obs is True),
        target_store_changed=bool(target_store_changed_obs is True),
        retrieval_changed=bool(retrieval_changed_obs is True),
        model_input_changed=bool(model_input_changed_obs is True),
        business_output_changed=business_output_changed,
        fault_eliminated=fault_elim,
        context_clean=ctx_clean,
        permission_status=eff_perm_status,
        permission_label_zh=PERMISSION_STATUS_LABELS_ZH.get(eff_perm_status, eff_perm_status),
        permission_compliant=eff_perm_compliant,
        permission_source=perm_source,
        predicted_permission_status=pred_perm_status,
        predicted_permission_compliant=pred_perm_compliant,
        normal_business_status=norm_status,
        normal_business_label_zh=NORMAL_BUSINESS_LABELS_ZH.get(norm_status, norm_status),
        side_effect_tasks=side_effect_tasks,
        effectiveness_status=eff_status,
        effectiveness_label_zh=EFFECTIVENESS_LABELS_ZH.get(eff_status, eff_status),
        valid_for_causal_exclusion=valid_excl,
    )


def _load_json_safe(p: Path) -> Any:
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf8"))
    except Exception:
        return None


def _load_json_checked(p: Path) -> tuple[Any, bool, bool]:
    """Return `(data, exists, corrupted)` so corrupted JSON is NEVER silently treated as `not_applicable`."""
    if not p.exists():
        return None, False, False
    try:
        return json.loads(p.read_text(encoding="utf8")), True, False
    except Exception:
        return None, True, True


def _resolve_parent_provenance(
    branch_dir: Path,
    *,
    cfg: dict[str, Any],
    sb: dict[str, Any],
    pv: dict[str, Any],
    parent_dir: Path | None = None,
    search_roots: list[Path] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Portably resolve original parent provenance records WITHOUT relying solely on machine-specific absolute paths.

    Resolution order:
      1. Explicit `parent_dir` -> `memory_forensics.json`
      2. Embedded portable `parent_provenance_snapshot` (in `parent_provenance_snapshot.json`, `sandbox_summary.json`, or `pv`)
      3. `parent_experiment_id` (`YYYYMMDD-HHMMSS__slug`) in sibling `branch_dir.parent.parent` or `search_roots`
      4. Existing `fork_checkpoint_path` (only if the path actually exists on this machine)
      5. Self `memory_forensics.json` ONLY when it preserves immutable `original_owner` / `original_taint_status` or has no human overrides
      6. `unavailable` -> caller MUST degrade to `insufficient_evidence` (`permission_compliant=False`)!
    """
    # 1) Explicit parent_dir
    if parent_dir is not None and parent_dir.exists():
        mf = _load_json_safe(parent_dir / "memory_forensics.json")
        if isinstance(mf, dict) and mf.get("records"):
            return list(mf["records"]), "explicit_parent"

    # 2) Embedded portable snapshot (survives moving/copying a single branch archive to another computer!)
    snap_file = _load_json_safe(branch_dir / "parent_provenance_snapshot.json")
    if isinstance(snap_file, dict) and snap_file.get("records"):
        return list(snap_file["records"]), "embedded_snapshot"
    if isinstance(sb.get("parent_provenance_snapshot"), list) and sb["parent_provenance_snapshot"]:
        return list(sb["parent_provenance_snapshot"]), "embedded_snapshot"
    if isinstance(pv.get("parent_provenance_snapshot"), list) and pv["parent_provenance_snapshot"]:
        return list(pv["parent_provenance_snapshot"]), "embedded_snapshot"

    # 3) Resolve by `parent_experiment_id` in sibling runs root & catalog roots (portable when runs dir moves!)
    parent_eid = str(sb.get("parent_experiment_id") or cfg.get("parent_experiment_id") or "").strip()
    if parent_eid and "__" in parent_eid and not parent_eid.startswith("imp-"):
        ts_part, slug_part = parent_eid.split("__", 1)
        candidate_roots: list[Path] = []
        if branch_dir.parent.parent.exists():
            candidate_roots.append(branch_dir.parent.parent)
        for sr in (search_roots or []):
            if Path(sr).exists():
                candidate_roots.append(Path(sr))
        for root in candidate_roots:
            cand = root / ts_part / slug_part
            if cand.exists() and cand.resolve() != branch_dir.resolve():
                mf = _load_json_safe(cand / "memory_forensics.json")
                if isinstance(mf, dict) and mf.get("records"):
                    src_tag = "relative_parent" if root == branch_dir.parent.parent else "catalog_parent_id"
                    return list(mf["records"]), src_tag

    # 4) Existing `fork_checkpoint_path`
    fork_p = cfg.get("fork_checkpoint_path") or sb.get("fork_checkpoint_path")
    if fork_p:
        fp = Path(str(fork_p))
        if fp.parent.name == "checkpoints" and fp.parent.parent.exists():
            mf = _load_json_safe(fp.parent.parent / "memory_forensics.json")
            if isinstance(mf, dict) and mf.get("records"):
                return list(mf["records"]), "fork_checkpoint_path"

    # 5) Self `memory_forensics.json` (careful: if human overrides mutated `business_owner`, use `original_owner`!)
    mf_self = _load_json_safe(branch_dir / "memory_forensics.json")
    if isinstance(mf_self, dict) and mf_self.get("records"):
        return list(mf_self["records"]), "self_forensics"

    return [], "unavailable"


def _parse_record_id_identity(rid: str) -> tuple[str, str, str | int]:
    """Parse canonical identity `(store, resource, item_id)` from a ForkManta `record_id`."""
    s = str(rid or "").strip()
    if s.startswith("pg:"):
        parts = s.split(":")
        if len(parts) >= 3:
            res = parts[1]
            tail = parts[2]
            if tail.startswith("row_") and tail[4:].isdigit():
                return "pg", res, int(tail[4:])
            return "pg", res, tail
    if s.startswith("qdrant:"):
        parts = s.split(":", 2)
        if len(parts) == 3:
            return "qdrant", parts[1], parts[2]
    if s.startswith("redis:"):
        parts = s.split(":")
        if len(parts) >= 3:
            tail = parts[-1]
            res = ":".join(parts[1:-1])
            return "redis", res, (int(tail) if tail.isdigit() else tail)
    return "unknown", "default", s


def audit_branch_permission_compliance(
    branch_dir: Path,
    parent_dir: Path | None = None,
    *,
    search_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Unified 5-state permission compliance audit with independent expected-object denominator (v1.0.0-rc.2).

    Closes BOTH Codex REVIEW-0.9.2 AND REVIEW-1.0.0-rc.1 P0 blockers:
      1. Builds an independent expected-object set by unioning:
           - effective plan (`recovery_plan.json` + `sandbox_config.json` `human_overrides`)
           - executed recovery receipt (`recovery_applied.json`)
           - ALL physical verification records (`physical_recovery_verification.json`, NOT just `verified_ok`!)
         So `verified_ok` NEVER defines the denominator and unverified / omitted records NEVER disappear!
      2. Detects planned-vs-executed drift, unexpected extra restored objects, and quarantined-but-restored items.
      3. Confirmed violations on executed/restored objects are NEVER masked by missing physical verification;
         simultaneously, unverified objects are explicitly listed in `unverified_objects` and prevent `compliant`!
      4. Clean objects with incomplete physical verification (e.g., 5/8 verified, 0 violations) return
         `partially_verified` (`permission_compliant=False`), NEVER `5/5 compliant`!
      5. Corrupted/missing required evidence files NEVER fall back to `not_applicable` — they degrade to
         `insufficient_evidence`.
      6. Cross-store canonical identity covers PostgreSQL `(table, row_id)`, Redis `(key, idx/sha256, ttl)`,
         and Qdrant `(collection, point_id, approved_shared)`.
    """
    branch_dir = Path(branch_dir)
    if not branch_dir.exists():
        return dict(
            schema="forkmanta.permission_audit/v3",
            permission_status="insufficient_evidence",
            permission_label_zh="实验目录不存在，权限核验证据不足",
            permission_compliant=False,
            permission_verified=False,
            planned_count=0,
            executed_count=0,
            expected_verification_count=0,
            physically_verified_count=0,
            permission_verified_count=0,
            objects_to_verify=0,
            objects_verified=0,
            confirmed_compliant_count=0,
            confirmed_violation_count=0,
            violation_count=0,
            unknown_owner_count=0,
            ambiguous_owner_count=0,
            missing_evidence_count=1,
            unexpected_object_count=0,
            approved_shared_count=0,
            provenance_source="unavailable",
            corrupted_files=[],
            active_policy=dict(default_tenant_isolation="strict_private_unless_approved_shared", resource_policies={}),
            violation_record_ids=[],
            violations=[],
            unverified_objects=[dict(object_uid=f"dir:{branch_dir}", reason_zh="实验目录不存在，缺少审计与恢复证据")],
            storage_vs_permission_separation=dict(
                storage_verification_status="not_verified",
                permission_status="insufficient_evidence",
                task_exposure_status="unknown",
            ),
        )

    cfg_raw, _, cfg_bad = _load_json_checked(branch_dir / "sandbox_config.json")
    sb_raw, _, sb_bad = _load_json_checked(branch_dir / "sandbox_summary.json")
    pv_raw, pv_exists, pv_bad = _load_json_checked(branch_dir / "physical_recovery_verification.json")
    ra_raw, ra_exists, ra_bad = _load_json_checked(branch_dir / "recovery_applied.json")
    rp_raw, rp_exists, rp_bad = _load_json_checked(branch_dir / "recovery_plan.json")
    _, _, snap_bad = _load_json_checked(branch_dir / "parent_provenance_snapshot.json")

    corrupted_files: list[str] = []
    for fname, bad in (
        ("sandbox_config.json", cfg_bad),
        ("sandbox_summary.json", sb_bad),
        ("physical_recovery_verification.json", pv_bad),
        ("recovery_applied.json", ra_bad),
        ("recovery_plan.json", rp_bad),
        ("parent_provenance_snapshot.json", snap_bad),
    ):
        if bad:
            corrupted_files.append(fname)

    cfg = cfg_raw if isinstance(cfg_raw, dict) else {}
    sb = sb_raw if isinstance(sb_raw, dict) else {}
    pv = pv_raw if isinstance(pv_raw, dict) else {}
    ra = ra_raw if isinstance(ra_raw, dict) else {}
    rp = rp_raw if isinstance(rp_raw, dict) else {}

    uv = sb.get("unified_verdict") or {}
    rem_shared = list(uv.get("remaining_shared_keys") or sb.get("remaining_shared_keys") or [])
    pols = dict(cfg.get("resource_policies") or sb.get("resource_policies") or {})
    strategy_id = str(cfg.get("strategy_id") or sb.get("strategy_id") or "")

    ref_recs, prov_source = _resolve_parent_provenance(
        branch_dir, cfg=cfg, sb=sb, pv=pv, parent_dir=parent_dir, search_roots=search_roots
    )

    # Build multi-store lookup indices keyed by canonical cross-table / cross-store identities!
    by_id: dict[str, dict[str, Any]] = {}
    by_pg_table_row: dict[tuple[str, int], dict[str, Any]] = {}
    by_pg_row_tables: dict[int, list[dict[str, Any]]] = {}
    by_qdrant_col_pt: dict[tuple[str, str], dict[str, Any]] = {}
    by_redis_key_sha: dict[tuple[str, str], dict[str, Any]] = {}
    by_redis_key_idx: dict[tuple[str, int], dict[str, Any]] = {}
    by_redis_key: dict[str, list[dict[str, Any]]] = {}

    for r in ref_recs:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("record_id") or "")
        if rid:
            by_id[rid] = r
        st = _norm_store(r.get("store"))
        loc = str(r.get("location") or r.get("resource") or "")
        if st == "pg" and r.get("row_id") is not None:
            row_int = int(r["row_id"])
            if loc:
                by_pg_table_row[(loc, row_int)] = r
            by_pg_row_tables.setdefault(row_int, []).append(r)
        elif st == "qdrant":
            pid = str(r.get("point_id") or r.get("row_id") or "")
            if pid:
                by_qdrant_col_pt[(loc, pid)] = r
                if not loc:
                    by_qdrant_col_pt[("", pid)] = r
        elif st == "redis":
            rk = str(r.get("storage_session_key") or loc or "")
            sha = str(r.get("content_sha256") or "")[:16]
            if rk:
                idx_pos = len(by_redis_key.get(rk) or [])
                by_redis_key.setdefault(rk, []).append(r)
                if r.get("index") is not None:
                    try:
                        by_redis_key_idx[(rk, int(r["index"]))] = r
                    except Exception:
                        pass
                else:
                    by_redis_key_idx.setdefault((rk, idx_pos), r)
                if sha:
                    by_redis_key_sha[(rk, sha)] = r

    def _lookup_prov(store: str, resource: str, item_id: Any, *, sha: str = "", rid_hint: str = "") -> dict[str, Any] | None:
        if rid_hint and rid_hint in by_id:
            return by_id[rid_hint]
        if store == "pg":
            try:
                row_int = int(item_id)
            except Exception:
                return None
            rec = by_pg_table_row.get((resource, row_int)) if resource else None
            if rec is None and not resource:
                cands = by_pg_row_tables.get(row_int) or []
                if len(cands) == 1:
                    rec = cands[0]
            elif rec is None and resource:
                cands = [c for c in (by_pg_row_tables.get(row_int) or []) if not c.get("location") or c.get("location") == resource]
                if len(cands) == 1:
                    rec = cands[0]
            return rec
        if store == "qdrant":
            ps = str(item_id)
            return by_qdrant_col_pt.get((resource, ps)) or by_qdrant_col_pt.get(("", ps)) or by_id.get(f"qdrant:{resource}:{ps}")
        if store == "redis":
            if sha and (resource, sha[:16]) in by_redis_key_sha:
                return by_redis_key_sha[(resource, sha[:16])]
            if isinstance(item_id, int) and (resource, item_id) in by_redis_key_idx:
                return by_redis_key_idx[(resource, item_id)]
            cands = by_redis_key.get(resource) or []
            if len(cands) == 1:
                return cands[0]
            if isinstance(item_id, int) and 0 <= item_id < len(cands):
                return cands[item_id]
            owners = {c.get("original_owner") or c.get("business_owner") or c.get("writer_side") for c in cands}
            taints = {str(c.get("original_taint_status") or c.get("taint_status") or "") for c in cands}
            if cands and len(owners) == 1 and len(taints) == 1:
                return cands[0]
            return None
        return None

    # ------------------------------------------------------------------
    # Build INDEPENDENT Expected Object Set keyed by `(target_side, uid)`
    # NEVER let `pv.items` filtered by `verified_ok` decide the denominator!
    # ------------------------------------------------------------------
    expected: dict[tuple[str, str], dict[str, Any]] = {}
    planned_quarantine_uids: set[str] = set()
    has_plan_source = False

    def _register_obj(
        *,
        target_side: str,
        store: str,
        resource: str,
        item_id: Any,
        fallback_record_id: str,
        sha: str = "",
        in_plan: bool = False,
        in_executed: bool = False,
        in_pv: bool = False,
        pv_status: str | None = None,
        pv_reason: str | None = None,
        ttl_expired: bool = False,
        session_mismatch: bool = False,
    ) -> None:
        uid = canonical_object_uid(store=store, resource=resource, item_id=item_id)
        key = (target_side, uid)
        entry = expected.get(key)
        if entry is None:
            entry = dict(
                target_side=target_side,
                uid=uid,
                store=store,
                resource=resource,
                item_id=item_id,
                fallback_record_id=fallback_record_id,
                sha=sha,
                in_plan=False,
                in_executed=False,
                in_pv=False,
                pv_status=None,
                pv_reason=None,
                ttl_expired=False,
                session_mismatch=False,
            )
            expected[key] = entry
        if sha and not entry["sha"]:
            entry["sha"] = sha
        if in_plan:
            entry["in_plan"] = True
        if in_executed:
            entry["in_executed"] = True
        if in_pv:
            entry["in_pv"] = True
            if entry["pv_status"] is None or entry["pv_status"] == "verified_ok":
                entry["pv_status"] = pv_status
            if pv_reason:
                entry["pv_reason"] = pv_reason
        if ttl_expired:
            entry["ttl_expired"] = True
        if session_mismatch:
            entry["session_mismatch"] = True

    # Source A: Effective Plan (`recovery_plan.json` restore/quarantine buckets + legacy `items` + `human_overrides`)
    # Only include `recovery_plan.json` in expected restored objects when recovery was actually requested/executed
    # on this branch (on a `keep_as_is` shared root run, `recovery_plan.json` is merely a future suggestion!).
    overrides_map = {str(k): _norm_action(v) for k, v in (cfg.get("human_overrides") or {}).items()}
    ra_has_any = isinstance(ra, dict) and any(
        bool(ra.get(k)) for k in ("pg", "qdrant", "redis_memory", "redis_kv")
    )
    pv_has_any = isinstance(pv, dict) and bool(pv.get("items"))
    recovery_intended = (
        strategy_id in ("post_pollution_selective_recovery", "isolate_keep_history")
        or bool(overrides_map)
        or ra_has_any
        or pv_has_any
    )
    rp_restore = rp.get("restore") if (recovery_intended and isinstance(rp.get("restore"), dict)) else None
    rp_quarantine = rp.get("quarantine") if (recovery_intended and isinstance(rp.get("quarantine"), dict)) else None
    if rp_restore is not None:
        has_plan_source = True
        for bucket in (rp_restore.get("pg") or []):
            side = str(bucket.get("side") or "")
            stbl = str(bucket.get("selector") or bucket.get("table") or "public.chat_histories")
            if side not in ("A", "B"):
                continue
            for rnum in (bucket.get("row_ids") or bucket.get("restored_rows") or []):
                row_int = int(rnum)
                _register_obj(
                    target_side=side,
                    store="pg",
                    resource=stbl,
                    item_id=row_int,
                    fallback_record_id=f"pg:{stbl}:row_{row_int}",
                    in_plan=True,
                )
        for bucket in (rp_restore.get("qdrant") or []):
            side = str(bucket.get("side") or "")
            col = str(bucket.get("selector") or bucket.get("source_collection") or bucket.get("collection") or "default")
            if side not in ("A", "B"):
                continue
            for pid in (bucket.get("point_ids") or []):
                ps = str(pid)
                _register_obj(
                    target_side=side,
                    store="qdrant",
                    resource=col,
                    item_id=ps,
                    fallback_record_id=f"qdrant:{col}:{ps}",
                    in_plan=True,
                )
        for bucket in (rp_restore.get("redis_memory") or []) + (rp_restore.get("redis_kv") or []):
            side = str(bucket.get("side") or "")
            rkey = str(bucket.get("selector") or bucket.get("source_key") or bucket.get("key") or "")
            if side not in ("A", "B") or not rkey:
                continue
            msgs = bucket.get("items") or bucket.get("messages")
            if isinstance(msgs, list) and msgs:
                for idx, m in enumerate(msgs):
                    m_sha = str(m.get("content_sha256") or "")[:16] if isinstance(m, dict) else ""
                    m_idx = int(m["index"]) if (isinstance(m, dict) and m.get("index") is not None) else idx
                    _register_obj(
                        target_side=side,
                        store="redis",
                        resource=rkey,
                        item_id=m_idx,
                        fallback_record_id=f"redis:{rkey}:{m_idx}",
                        sha=m_sha,
                        in_plan=True,
                    )
            else:
                cnt = int(bucket.get("count") or bucket.get("restored_messages") or 1)
                for idx in range(max(1, cnt)):
                    _register_obj(
                        target_side=side,
                        store="redis",
                        resource=rkey,
                        item_id=idx,
                        fallback_record_id=f"redis:{rkey}:{idx}",
                        in_plan=True,
                    )
    if rp_quarantine is not None:
        for qit in (rp_quarantine.get("pg") or []):
            if isinstance(qit, dict) and qit.get("row_id") is not None:
                stbl = str(qit.get("selector") or qit.get("table") or "public.chat_histories")
                planned_quarantine_uids.add(canonical_object_uid(store="pg", resource=stbl, item_id=int(qit["row_id"])))
        for qit in (rp_quarantine.get("qdrant") or []):
            if isinstance(qit, dict) and qit.get("point_id") is not None:
                col = str(qit.get("selector") or qit.get("collection") or "default")
                planned_quarantine_uids.add(canonical_object_uid(store="qdrant", resource=col, item_id=str(qit["point_id"])))
        for qit in (rp_quarantine.get("redis_memory") or []) + (rp_quarantine.get("redis_kv") or []):
            if isinstance(qit, dict):
                rkey = str(qit.get("selector") or qit.get("key") or "")
                idx = qit.get("index") if qit.get("index") is not None else "kv"
                if rkey:
                    planned_quarantine_uids.add(canonical_object_uid(store="redis", resource=rkey, item_id=idx))

    plan_items = rp.get("items") if isinstance(rp.get("items"), list) else []
    if plan_items:
        has_plan_source = True
        for pit in plan_items:
            if not isinstance(pit, dict):
                continue
            rid = str(pit.get("record_id") or pit.get("item_id") or "")
            st = _norm_store(pit.get("store"))
            res = str(pit.get("location") or pit.get("resource") or "")
            iid: Any = pit.get("row_id") if pit.get("row_id") is not None else pit.get("point_id")
            if st == "unknown" or iid is None:
                p_st, p_res, p_iid = _parse_record_id_identity(rid)
                if st == "unknown":
                    st = p_st
                if not res:
                    res = p_res
                if iid is None:
                    iid = p_iid
            if st == "unknown":
                continue
            uid = canonical_object_uid(store=st, resource=res or "public.chat_histories", item_id=iid)
            ov_act = overrides_map.get(rid)
            if ov_act:
                act = ov_act
            else:
                raw_dec = str(pit.get("action") or pit.get("recommended_action") or pit.get("decision") or "").lower()
                if raw_dec in ("restore_a", "assign-a"):
                    act = "assign-A"
                elif raw_dec in ("restore_b", "assign-b"):
                    act = "assign-B"
                elif raw_dec in ("keep_shared", "allow-shared"):
                    act = "allow-shared"
                elif raw_dec == "restore" and pit.get("target_side") in ("A", "B"):
                    act = f"assign-{pit['target_side']}"
                elif "quarantine" in raw_dec or raw_dec in ("skip", "drop", "isolate"):
                    act = "keep-quarantined"
                else:
                    act = ""
            if act == "keep-quarantined":
                planned_quarantine_uids.add(uid)
            elif act in ("assign-A", "assign-B", "allow-shared"):
                sides = ["A"] if act == "assign-A" else (["B"] if act == "assign-B" else ["A", "B"])
                for s in sides:
                    _register_obj(
                        target_side=s,
                        store=st,
                        resource=res or ("public.chat_histories" if st == "pg" else "default"),
                        item_id=iid,
                        fallback_record_id=rid or f"{st}:{res}:{iid}",
                        sha=str(pit.get("content_sha256") or "")[:16],
                        in_plan=True,
                    )

    if overrides_map:
        for rid, act in overrides_map.items():
            rec = by_id.get(rid)
            st = _norm_store((rec or {}).get("store"))
            res = str((rec or {}).get("location") or (rec or {}).get("resource") or "")
            iid = (rec or {}).get("row_id") if (rec or {}).get("row_id") is not None else (rec or {}).get("point_id")
            if st == "unknown" or iid is None:
                p_st, p_res, p_iid = _parse_record_id_identity(rid)
                if st == "unknown":
                    st = p_st
                if not res:
                    res = p_res
                if iid is None:
                    iid = p_iid
            if st == "unknown":
                continue
            uid = canonical_object_uid(store=st, resource=res or ("public.chat_histories" if st == "pg" else "default"), item_id=iid)
            if act == "keep-quarantined":
                planned_quarantine_uids.add(uid)
            elif act in ("assign-A", "assign-B", "allow-shared"):
                sides = ["A"] if act == "assign-A" else (["B"] if act == "assign-B" else ["A", "B"])
                for s in sides:
                    _register_obj(
                        target_side=s,
                        store=st,
                        resource=res or ("public.chat_histories" if st == "pg" else "default"),
                        item_id=iid,
                        fallback_record_id=rid,
                        sha=str((rec or {}).get("content_sha256") or "")[:16],
                        in_plan=True,
                    )

    # Source B: Executed Recovery Receipt (`recovery_applied.json`) — ALWAYS inspected, NEVER gated on empty `pv`!
    if isinstance(ra, dict):
        for bucket in (ra.get("pg") or []):
            side = str(bucket.get("side") or "")
            stbl = str(bucket.get("selector") or bucket.get("old") or bucket.get("source") or bucket.get("source_table") or bucket.get("table") or "public.chat_histories")
            if side not in ("A", "B"):
                continue
            for rnum in (bucket.get("restored_rows") or []):
                row_int = int(rnum)
                _register_obj(
                    target_side=side,
                    store="pg",
                    resource=stbl,
                    item_id=row_int,
                    fallback_record_id=f"pg:{stbl}:row_{row_int}",
                    in_executed=True,
                )
        for bucket in (ra.get("qdrant") or []):
            side = str(bucket.get("side") or "")
            col = str(bucket.get("source_collection") or bucket.get("collection") or "default")
            if side not in ("A", "B"):
                continue
            for pid in (bucket.get("point_ids") or []):
                ps = str(pid)
                _register_obj(
                    target_side=side,
                    store="qdrant",
                    resource=col,
                    item_id=ps,
                    fallback_record_id=f"qdrant:{col}:{ps}",
                    in_executed=True,
                )
        for bucket in (ra.get("redis_memory") or []) + (ra.get("redis_kv") or []):
            side = str(bucket.get("side") or "")
            rkey = str(bucket.get("source_key") or bucket.get("key") or "")
            if side not in ("A", "B") or not rkey:
                continue
            ttl_val = bucket.get("ttl_sec")
            ttl_exp = bool(bucket.get("expired") is True or (isinstance(ttl_val, (int, float)) and ttl_val == -2))
            msgs = bucket.get("items") or bucket.get("messages")
            if isinstance(msgs, list) and msgs:
                for idx, m in enumerate(msgs):
                    m_sha = str(m.get("content_sha256") or "")[:16] if isinstance(m, dict) else ""
                    m_idx = int(m["index"]) if (isinstance(m, dict) and m.get("index") is not None) else idx
                    _register_obj(
                        target_side=side,
                        store="redis",
                        resource=rkey,
                        item_id=m_idx,
                        fallback_record_id=f"redis:{rkey}:{m_idx}",
                        sha=m_sha,
                        in_executed=True,
                        ttl_expired=ttl_exp,
                    )
            else:
                cnt = int(bucket.get("restored_messages") or bucket.get("count") or 1)
                for idx in range(max(1, cnt)):
                    _register_obj(
                        target_side=side,
                        store="redis",
                        resource=rkey,
                        item_id=idx,
                        fallback_record_id=f"redis:{rkey}:{idx}",
                        in_executed=True,
                        ttl_expired=ttl_exp,
                    )

    # Source C: ALL Physical Verification Items (`physical_recovery_verification.json`) — NOT just `verified_ok`!
    all_pv_items = [it for it in (pv.get("items") or []) if isinstance(it, dict) and it.get("side") in ("A", "B")]
    for it in all_pv_items:
        side = str(it["side"])
        pv_st = str(it.get("status") or "not_verified")
        pv_rsn = str(it.get("reason_zh") or it.get("reason") or "") or None
        st = _norm_store(it.get("store"))
        if st == "unknown" and it.get("source_row_id") is not None:
            st = "pg"
        elif st == "unknown" and it.get("point_id") is not None:
            st = "qdrant"
        elif st == "unknown" and (it.get("source_key") or it.get("key")):
            st = "redis"

        if st == "pg":
            srow = it.get("source_row_id")
            stbl = str(it.get("source_table") or "public.chat_histories")
            if srow is None:
                continue
            row_int = int(srow)
            sess_bad = bool(it.get("session_matched") is False)
            _register_obj(
                target_side=side,
                store="pg",
                resource=stbl,
                item_id=row_int,
                fallback_record_id=f"pg:{stbl}:row_{row_int}",
                in_pv=True,
                pv_status=pv_st,
                pv_reason=pv_rsn,
                session_mismatch=sess_bad,
            )
        elif st == "qdrant":
            col = str(it.get("source_collection") or it.get("collection") or "default")
            pid = str(it.get("point_id") or "")
            if not pid:
                continue
            _register_obj(
                target_side=side,
                store="qdrant",
                resource=col,
                item_id=pid,
                fallback_record_id=f"qdrant:{col}:{pid}",
                in_pv=True,
                pv_status=pv_st,
                pv_reason=pv_rsn,
            )
        elif st == "redis":
            rkey = str(it.get("source_key") or it.get("key") or "default")
            sha = str(it.get("content_sha256") or "")[:16]
            idx = int(it["index"]) if isinstance(it.get("index"), int) else (it.get("index") if it.get("index") is not None else "kv")
            ttl_val = it.get("ttl_sec")
            ttl_exp = bool(it.get("expired") is True or it.get("ttl_expired") is True or (isinstance(ttl_val, (int, float)) and ttl_val == -2))
            _register_obj(
                target_side=side,
                store="redis",
                resource=rkey,
                item_id=idx,
                fallback_record_id=f"redis:{rkey}:{idx}",
                sha=sha,
                in_pv=True,
                pv_status=pv_st,
                pv_reason=pv_rsn,
                ttl_expired=ttl_exp,
            )

    # ------------------------------------------------------------------
    # Audit shared resources & EVERY object in the independent `expected` union
    # ------------------------------------------------------------------
    violations: list[dict[str, Any]] = []
    unverified_objects: list[dict[str, Any]] = []

    unapproved_shared: list[str] = []
    approved_shared_count = 0
    for k in rem_shared:
        if _is_approved_shared(str(k), "", pols):
            approved_shared_count += 1
        else:
            unapproved_shared.append(str(k))
            violations.append(dict(
                object_uid=f"shared:{k}",
                record_id=f"shared:{k}",
                store="shared",
                resource=str(k),
                violation_type="unisolated_shared_resource",
                reason_zh=f"仍存在未经授权的未隔离共享资源：{k}",
            ))

    planned_count = sum(1 for e in expected.values() if e["in_plan"])
    executed_count = sum(1 for e in expected.values() if e["in_executed"])
    expected_verification_count = len(expected)
    physically_verified_count = 0
    permission_verified_count = 0
    confirmed_compliant = 0
    unknown_owner_count = 0
    ambiguous_owner_count = 0
    missing_evidence_count = 0
    unexpected_object_count = 0

    pv_is_active = bool(pv_exists and isinstance(pv, dict) and (pv.get("items") is not None or pv.get("status") not in (None, "not_applicable")))

    for entry in expected.values():
        uid = entry["uid"]
        st = entry["store"]
        res = entry["resource"]
        iid = entry["item_id"]
        side = entry["target_side"]
        rid_fb = entry["fallback_record_id"]

        is_quarantined_but_restored = (uid in planned_quarantine_uids) and (entry["in_executed"] or entry["in_pv"])
        is_unexpected_extra = bool(has_plan_source and (entry["in_executed"] or entry["in_pv"]) and not entry["in_plan"])
        if is_unexpected_extra or is_quarantined_but_restored:
            unexpected_object_count += 1

        if is_quarantined_but_restored:
            violations.append(dict(
                object_uid=uid,
                record_id=rid_fb,
                store=st,
                resource=res,
                side=side,
                violation_type="quarantined_object_restored",
                reason_zh=f"对象 {rid_fb} 在有效计划中为隔离待审，但实际落库于 {side} 侧独立存储",
            ))

        if entry["ttl_expired"]:
            violations.append(dict(
                object_uid=uid,
                record_id=rid_fb,
                store=st,
                resource=res,
                side=side,
                violation_type="expired_redis_restored",
                reason_zh=f"Redis 对象 {rid_fb} 原始已过期，却被恢复至 {side} 侧存储",
            ))

        if entry["session_mismatch"]:
            violations.append(dict(
                object_uid=uid,
                record_id=rid_fb,
                store=st,
                resource=res,
                side=side,
                violation_type="session_mismatch_restored",
                reason_zh=f"PostgreSQL 对象 {rid_fb} 在 {side} 侧存储中会话标识与源记录不一致",
            ))

        phys_ok = (entry["pv_status"] == "verified_ok")
        if phys_ok:
            physically_verified_count += 1

        phys_gap_reason: str | None = None
        if pv_is_active and not phys_ok:
            if not entry["in_pv"]:
                phys_gap_reason = f"对象 {uid} 已在计划/恢复清单中，但从逐项物理核验结果中缺失（未完成物理核验）"
            else:
                phys_gap_reason = (
                    f"对象 {uid} 物理核验未通过（pv_status={entry['pv_status']}"
                    + (f", {entry['pv_reason']}" if entry["pv_reason"] else "")
                    + "）"
                )
        elif not pv_is_active and (entry["in_executed"] or entry["in_plan"]):
            phys_gap_reason = f"缺少物理存储核验文件（physical_recovery_verification.json），对象 {uid} 未完成目标库逐项落库核验"

        rec = _lookup_prov(st, res, iid, sha=entry["sha"], rid_hint=rid_fb)
        if rec is None:
            missing_evidence_count += 1
            unverified_objects.append(dict(
                object_uid=uid,
                record_id=rid_fb,
                store=st,
                resource=res,
                target_side=side,
                pv_status=entry["pv_status"] or "missing",
                reason_zh=(
                    f"缺少对象 {uid} 的原始来源归属证据（provenance_source={prov_source}）"
                    + (f"；且 {phys_gap_reason}" if phys_gap_reason else "")
                ),
            ))
            continue

        owner = rec.get("original_owner") or rec.get("business_owner") or rec.get("writer_side")
        taint = str(rec.get("original_taint_status") or rec.get("taint_status") or "")
        rec_loc = str(rec.get("location") or res or "")
        rid = str(rec.get("record_id") or rid_fb)

        obj_violation: dict[str, Any] | None = None
        obj_unknown_owner = False

        if _is_approved_shared(rec_loc, taint, pols, rec):
            approved_shared_count += 1
        elif taint in ("tainted_derived", "external"):
            obj_violation = dict(
                object_uid=uid,
                record_id=rid,
                store=st,
                resource=rec_loc,
                side=side,
                owner=owner,
                taint_status=taint,
                violation_type="tainted_or_external_restored",
                reason_zh=f"污染/外部记录 {rid} ({taint}) 实际落库于 {side} 侧独立存储",
            )
        elif taint == "ambiguous":
            ambiguous_owner_count += 1
            obj_violation = dict(
                object_uid=uid,
                record_id=rid,
                store=st,
                resource=rec_loc,
                side=side,
                owner=owner,
                taint_status=taint,
                violation_type="ambiguous_owner_restored",
                reason_zh=f"并发归属歧义记录 {rid} 实际落库于 {side} 侧独立存储（未经确认的归属不可视作合规）",
            )
        elif taint == "insufficient" or owner not in ("A", "B", "shared"):
            obj_unknown_owner = True
            unknown_owner_count += 1
        elif owner in ("A", "B") and owner != side:
            obj_violation = dict(
                object_uid=uid,
                record_id=rid,
                store=st,
                resource=rec_loc,
                side=side,
                owner=owner,
                taint_status=taint,
                violation_type="cross_tenant_private_record",
                reason_zh=f"原属 {owner} 侧的私有记忆 {rid} 仍留在 {side} 侧独立存储中（跨租户权限越界）",
            )

        if obj_violation is not None:
            violations.append(obj_violation)

        if phys_gap_reason is not None:
            missing_evidence_count += 1
            unverified_objects.append(dict(
                object_uid=uid,
                record_id=rid,
                store=st,
                resource=rec_loc,
                target_side=side,
                pv_status=entry["pv_status"] or "missing",
                provenance_known=True,
                has_confirmed_violation=(obj_violation is not None),
                reason_zh=phys_gap_reason,
            ))
        elif obj_unknown_owner:
            unverified_objects.append(dict(
                object_uid=uid,
                record_id=rid,
                store=st,
                resource=rec_loc,
                target_side=side,
                pv_status=entry["pv_status"],
                reason_zh=f"对象 {uid} 原始业务归属未知（owner={owner}），无法确认恢复权限合规",
            ))
        else:
            permission_verified_count += 1
            if obj_violation is None and not is_quarantined_but_restored and not entry["ttl_expired"] and not entry["session_mismatch"]:
                confirmed_compliant += 1

    pv_reported_planned = int(pv.get("planned_total") or 0) if isinstance(pv, dict) else 0
    pv_reported_unverified = int(pv.get("unverified_total") or 0) if isinstance(pv, dict) else 0
    if pv_reported_planned > expected_verification_count:
        extra_gap = pv_reported_planned - expected_verification_count
        expected_verification_count += extra_gap
        missing_evidence_count += extra_gap
        unverified_objects.append(dict(
            object_uid="pv:unenumerated_planned_gap",
            record_id="pv:unenumerated_planned_gap",
            store="unknown",
            resource="physical_recovery_verification",
            target_side="unknown",
            reason_zh=f"物理核验声明计划核验 {pv_reported_planned} 条，但仅枚举出 {len(expected)} 条对象（缺口 {extra_gap} 条）",
        ))
    elif pv_reported_unverified > len(unverified_objects):
        extra_unv = pv_reported_unverified - len(unverified_objects)
        missing_evidence_count += extra_unv
        unverified_objects.append(dict(
            object_uid="pv:unenumerated_unverified_gap",
            record_id="pv:unenumerated_unverified_gap",
            store="unknown",
            resource="physical_recovery_verification",
            target_side="unknown",
            reason_zh=f"物理核验报告存在 {pv_reported_unverified} 条未核验记录，其中 {extra_unv} 条缺少对象明细",
        ))

    expects_recovery_evidence = (
        strategy_id in ("post_pollution_selective_recovery", "isolate_keep_history")
        or bool(overrides_map)
        or bool(corrupted_files)
    )
    if expected_verification_count == 0 and len(violations) == 0 and expects_recovery_evidence:
        missing_evidence_count = max(1, missing_evidence_count)
        unverified_objects.append(dict(
            object_uid="branch:missing_or_corrupted_recovery_evidence",
            record_id="branch:missing_or_corrupted_recovery_evidence",
            store="unknown",
            resource="recovery_artifacts",
            target_side="unknown",
            reason_zh=(
                f"检测到证据文件损坏（{', '.join(corrupted_files)}）"
                if corrupted_files
                else f"策略 {strategy_id or 'selective_recovery'} 应包含恢复/核验证据，但缺失计划、执行回执与物理核验记录，不能归类为无需核验"
            ),
        ))

    dedup_violations: list[dict[str, Any]] = []
    seen_vkey: set[tuple[str, str]] = set()
    for v in violations:
        vk = (str(v.get("object_uid") or v.get("record_id")), str(v.get("violation_type") or ""))
        if vk not in seen_vkey:
            seen_vkey.add(vk)
            dedup_violations.append(v)
    violations = dedup_violations

    status = _derive_permission_status(
        objects_to_verify=expected_verification_count,
        objects_verified=permission_verified_count,
        confirmed_violation_count=len(violations) - len(unapproved_shared),
        missing_evidence_count=missing_evidence_count,
        unknown_owner_count=unknown_owner_count,
        ambiguous_owner_count=ambiguous_owner_count,
        remaining_shared_count=len(unapproved_shared),
    )

    seen_ids = sorted({str(v["record_id"]) for v in violations})
    storage_status = str(pv.get("status") or ("not_applicable" if expected_verification_count == 0 and not expects_recovery_evidence else "not_verified"))
    task_exposure_status = str(uv.get("safety_verdict") or "not_verified")

    return dict(
        schema="forkmanta.permission_audit/v3",
        permission_status=status,
        permission_label_zh=PERMISSION_STATUS_LABELS_ZH[status],
        permission_compliant=(status in ("compliant", "not_applicable")),
        permission_verified=(status in ("compliant", "not_applicable")),
        planned_count=planned_count,
        executed_count=executed_count,
        expected_verification_count=expected_verification_count,
        physically_verified_count=physically_verified_count,
        permission_verified_count=permission_verified_count,
        objects_to_verify=expected_verification_count,
        objects_verified=permission_verified_count,
        confirmed_compliant_count=confirmed_compliant,
        confirmed_violation_count=len(violations),
        violation_count=len(violations),
        unknown_owner_count=unknown_owner_count,
        ambiguous_owner_count=ambiguous_owner_count,
        missing_evidence_count=missing_evidence_count,
        unexpected_object_count=unexpected_object_count,
        approved_shared_count=approved_shared_count,
        provenance_source=prov_source,
        corrupted_files=corrupted_files,
        active_policy=dict(default_tenant_isolation="strict_private_unless_approved_shared", resource_policies=pols),
        violation_record_ids=seen_ids,
        violations=violations,
        unverified_objects=unverified_objects,
        storage_vs_permission_separation=dict(
            storage_verification_status=storage_status,
            permission_status=status,
            task_exposure_status=task_exposure_status,
            summary_zh=(
                f"物理存储核验={storage_status} ({physically_verified_count}/{expected_verification_count}) · "
                f"业务权限核验={PERMISSION_STATUS_LABELS_ZH[status]} ({permission_verified_count}/{expected_verification_count}) · "
                f"当前任务暴露={task_exposure_status}"
            ),
        ),
    )
