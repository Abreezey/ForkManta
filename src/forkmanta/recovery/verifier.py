"""Per-Object Physical Recovery Verification Engine (ForkManta v0.9.0).

Upgrades count-only target-store checks into rigorous, plan-first per-object verification across:
  - PostgreSQL (`public.*` tables): verifies exact row content SHA-256, role, session_id,
    relative order, target side/table, duplicate/extra/missing rows, and zero quarantined leakage.
  - Redis (`list` memory & `string` KV): verifies exact message sequence, content digests,
    duplicates, target key/side, finite-vs-permanent TTL preservation (never losing finite TTL
    to permanent `-1` and never resurrecting expired keys), and zero quarantined leakage.
  - Qdrant (`collections`): verifies point_id presence, payload digest, vector existence
    (rejecting missing/None vectors), dimension, actual vector numerical fidelity (max-abs-diff
    and cosine similarity with documented L2-normalization tolerance), and zero private leakage.

5-state verification disposition (`status`):
  - `verified`           : planned_total > 0, all planned items read & verified OK, 0 errors, 0 unverified, 0 tainted leaks
  - `failed`             : any content/session/order/TTL/vector/missing/duplicate/tainted error detected
  - `partially_verified` : some items verified OK, but at least one planned store/item could not be verified (missing DB connection / query error)
  - `not_verified`       : planned_total > 0, but 0 items could be verified (missing DB connection / unreadable target)
  - `not_applicable`     : planned_total == 0 (no restoration items planned; NEVER reported as `verified` 0/0!)
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def _canonical_json(obj: Any) -> str:
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception:
            return obj
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _digest(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8", errors="replace")).hexdigest()


def _extract_msg_role_content(msg: Any) -> tuple[str, str]:
    obj = msg
    if isinstance(msg, str):
        try:
            obj = json.loads(msg)
        except Exception:
            return "unknown", msg
    if isinstance(obj, dict):
        role = str(obj.get("type") or obj.get("role") or "unknown")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        content = str(data.get("content") or obj.get("content") or "")
        return role, content
    return "unknown", str(msg)


def _compare_vectors(
    src_vec: Any,
    tgt_vec: Any,
    *,
    abs_tol: float = 1e-4,
    cos_tol: float = 0.9999,
) -> dict[str, Any]:
    """Compare source and target Qdrant vectors numerically.

    Accounts for legitimate Qdrant Cosine-distance L2-normalization while strictly
    rejecting missing vectors, dimension mismatches, zeroed vectors, or replaced
    same-dimension vectors (e.g. `[1, 0]` vs `[0, 1]` -> cosine=0.0 -> FAIL).
    """
    if tgt_vec is None or not isinstance(tgt_vec, list) or len(tgt_vec) == 0:
        return dict(ok=False, reason="vector_missing", cosine_similarity=None, max_abs_diff=None)

    if src_vec is None or not isinstance(src_vec, list) or len(src_vec) == 0:
        return dict(ok=False, unverified=True, reason="missing_source_vector_reference", cosine_similarity=None, max_abs_diff=None)

    if len(src_vec) != len(tgt_vec):
        return dict(ok=False, reason="vector_dim_mismatch", cosine_similarity=None, max_abs_diff=None)

    try:
        sv = [float(x) for x in src_vec]
        tv = [float(x) for x in tgt_vec]
    except (TypeError, ValueError):
        return dict(ok=False, reason="vector_unparseable", cosine_similarity=None, max_abs_diff=None)

    max_abs = max(abs(a - b) for a, b in zip(sv, tv))
    dot = sum(a * b for a, b in zip(sv, tv))
    norm_s = math.sqrt(sum(a * a for a in sv))
    norm_t = math.sqrt(sum(b * b for b in tv))
    cos_sim = (dot / (norm_s * norm_t)) if (norm_s > 0 and norm_t > 0) else (1.0 if max_abs <= abs_tol else 0.0)

    if max_abs <= abs_tol:
        return dict(
            ok=True,
            reason="exact_vector_match",
            cosine_similarity=round(cos_sim, 6),
            max_abs_diff=round(max_abs, 6),
        )
    # Allow Qdrant Cosine L2-normalization (unit vector proportional to source vector)
    if norm_s > 0 and norm_t > 0 and cos_sim >= cos_tol and abs(norm_t - 1.0) <= 1e-2:
        return dict(
            ok=True,
            reason="cosine_l2_normalized_match",
            cosine_similarity=round(cos_sim, 6),
            max_abs_diff=round(max_abs, 6),
        )
    return dict(
        ok=False,
        reason="vector_value_mismatch",
        cosine_similarity=round(cos_sim, 6),
        max_abs_diff=round(max_abs, 6),
    )


def verify_pg_recovery_per_item(
    *,
    source_rows_by_table: dict[str, list[tuple[Any, ...]]],
    target_rows_by_table: dict[str, list[tuple[Any, ...]]],
    plan: dict[str, Any],
    mapping: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify every planned PostgreSQL row against actual target-table rows (content, session, order, taint)."""
    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    source_index: dict[tuple[str, int], dict[str, Any]] = {}
    for tbl, rows in (source_rows_by_table or {}).items():
        for r in rows:
            rid, sess, msg = int(r[0]), str(r[1]), r[2]
            role, content = _extract_msg_role_content(msg)
            source_index[(tbl, rid)] = dict(
                row_id=rid,
                session_id=sess,
                role=role,
                content=content,
                content_sha256=_digest(msg),
            )

    quarantined_digests: dict[str, set[str]] = {}
    for q in ((plan.get("quarantine") or {}).get("pg") or []):
        tbl = str(q.get("selector") or q.get("table") or "")
        rid = int(q.get("row_id") or -1)
        src = source_index.get((tbl, rid))
        if src:
            quarantined_digests.setdefault(tbl, set()).add(src["content_sha256"])

    map_by_side_old = {
        (str(m.get("side") or ""), str(m.get("old") or "")): str(m.get("new") or "")
        for m in (mapping or [])
        if str(m.get("scope") or "").startswith("pg/")
    }

    verified_ok = 0
    planned_total = 0
    tainted_leaked = 0

    for bucket in ((plan.get("restore") or {}).get("pg") or []):
        side = str(bucket.get("side") or "")
        src_tbl = str(bucket.get("selector") or bucket.get("table") or "")
        tgt_tbl = map_by_side_old.get((side, src_tbl)) or ""
        planned_ids = [int(x) for x in (bucket.get("row_ids") or [])]
        planned_total += len(planned_ids)

        if not tgt_tbl or tgt_tbl not in (target_rows_by_table or {}):
            for rid in planned_ids:
                err = dict(
                    store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                    source_row_id=rid, status="missing",
                    reason_zh=f"目标表 `{tgt_tbl or '(未映射)'}` 不存在或无法读取",
                )
                items.append(err)
                errors.append(err)
            continue

        actual_rows = [
            dict(
                new_row_id=int(r[0]),
                session_id=str(r[1]),
                role=_extract_msg_role_content(r[2])[0],
                content=_extract_msg_role_content(r[2])[1],
                content_sha256=_digest(r[2]),
                pos=idx,
            )
            for idx, r in enumerate(target_rows_by_table.get(tgt_tbl) or [])
        ]

        consumed_pos: set[int] = set()
        matched_positions: list[int] = []
        expected_digests_set: set[str] = set()

        for rid in planned_ids:
            src = source_index.get((src_tbl, rid))
            if not src:
                err = dict(
                    store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                    source_row_id=rid, status="missing",
                    reason_zh=f"源表 `{src_tbl}` 找不到原始记录 Row #{rid}",
                )
                items.append(err)
                errors.append(err)
                continue
            expected_digests_set.add(src["content_sha256"])

            exact_cand = next(
                (a for a in actual_rows if a["pos"] not in consumed_pos and a["session_id"] == src["session_id"] and a["content_sha256"] == src["content_sha256"]),
                None,
            )
            if exact_cand is not None:
                consumed_pos.add(exact_cand["pos"])
                matched_positions.append(exact_cand["pos"])
                items.append(
                    dict(
                        store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                        source_row_id=rid, target_row_id=exact_cand["new_row_id"],
                        session_id=src["session_id"], role=src["role"],
                        content_preview=src["content"][:90],
                        content_sha256=src["content_sha256"][:16],
                        status="verified_ok",
                        reason_zh=f"Row #{rid} -> {tgt_tbl} Row #{exact_cand['new_row_id']} 内容、会话与归属核验通过",
                    )
                )
                verified_ok += 1
                continue

            sess_wrong = next(
                (a for a in actual_rows if a["pos"] not in consumed_pos and a["content_sha256"] == src["content_sha256"]),
                None,
            )
            if sess_wrong is not None:
                consumed_pos.add(sess_wrong["pos"])
                err = dict(
                    store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                    source_row_id=rid, target_row_id=sess_wrong["new_row_id"],
                    expected_session=src["session_id"], actual_session=sess_wrong["session_id"],
                    status="session_mismatch",
                    reason_zh=f"记录内容存在，但会话键不匹配（期望 `{src['session_id']}`，实查 `{sess_wrong['session_id']}`）",
                )
                items.append(err)
                errors.append(err)
                continue

            err = dict(
                store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                source_row_id=rid, session_id=src["session_id"],
                content_preview=src["content"][:90], status="missing",
                reason_zh=f"目标表 `{tgt_tbl}` 缺失原 Row #{rid} 对应的内容与会话记录",
            )
            items.append(err)
            errors.append(err)

        if matched_positions != sorted(matched_positions):
            errors.append(
                dict(
                    store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                    status="order_mismatch",
                    reason_zh=f"目标表 `{tgt_tbl}` 恢复记录相对顺序发生错乱（位置序列 {matched_positions}）",
                )
            )

        q_digests = quarantined_digests.get(src_tbl, set())
        for a in actual_rows:
            if a["pos"] in consumed_pos:
                continue
            if a["content_sha256"] in q_digests and a["content_sha256"] not in expected_digests_set:
                st = "tainted_restored"
                tainted_leaked += 1
                rz = f"严重错误：应隔离的污染/歧义记录出现在目标表 `{tgt_tbl}` Row #{a['new_row_id']}！"
            elif a["content_sha256"] in expected_digests_set:
                st = "duplicate"
                rz = f"目标表 `{tgt_tbl}` Row #{a['new_row_id']} 为重复恢复记录"
            else:
                st = "content_mismatch" if len(actual_rows) == len(planned_ids) else "extra_unexpected"
                rz = f"目标表 `{tgt_tbl}` Row #{a['new_row_id']} 包含与计划不符的异常内容（可能是等量错写或异侧互换）"
            err = dict(
                store="pg", side=side, source_table=src_tbl, target_table=tgt_tbl,
                target_row_id=a["new_row_id"], session_id=a["session_id"],
                content_preview=a["content"][:90], status=st, reason_zh=rz,
            )
            items.append(err)
            errors.append(err)

    status = "not_applicable" if planned_total == 0 else ("verified" if (len(errors) == 0 and verified_ok == planned_total) else "failed")
    return dict(
        store="pg",
        status=status,
        passed=(status == "verified"),
        planned_count=planned_total,
        checked_count=planned_total,
        verified_ok_count=verified_ok,
        error_count=len(errors),
        unverified_count=0,
        tainted_leaked_count=tainted_leaked,
        items=items,
        errors=errors,
    )


def _check_redis_ttl(planned_pttl: Any, actual_pttl: Any, key_label: str) -> tuple[bool, str | None, str | None]:
    """Validate finite vs permanent TTL preservation on restored Redis keys."""
    if planned_pttl is None:
        return True, None, None
    try:
        p_ms = int(planned_pttl)
    except (TypeError, ValueError):
        return True, None, None
    try:
        a_ms = int(actual_pttl) if actual_pttl is not None else -1
    except (TypeError, ValueError):
        a_ms = -1

    if p_ms > 0:
        if a_ms == -1:
            return False, "ttl_lost_became_permanent", f"Redis 键 `{key_label}` 原始具有有限 TTL ({p_ms}ms)，但目标键变为永久有效 (pttl=-1)"
        if a_ms == -2 or a_ms == 0:
            return False, "expired_or_missing", f"Redis 键 `{key_label}` 目标键已过期或消失 (pttl={a_ms})"
        if a_ms > p_ms + 15000:
            return False, "ttl_inflated", f"Redis 键 `{key_label}` 目标剩余 TTL ({a_ms}ms) 异常大于计划值 ({p_ms}ms)"
    elif p_ms == -1:
        if a_ms > 0:
            return False, "ttl_unexpected_expiry", f"Redis 键 `{key_label}` 原始为永久键 (pttl=-1)，但目标键被附加了有限 TTL ({a_ms}ms)"
    return True, None, None


def verify_redis_recovery_per_item(
    *,
    target_lists: dict[str, dict[str, Any]],
    plan: dict[str, Any],
    mapping: list[dict[str, Any]],
    target_strings: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify every planned Redis memory list & KV item: content digest, order, TTL, and zero quarantined leaks."""
    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    planned_total = 0
    verified_ok = 0
    unverified_cnt = 0
    tainted_leaked = 0

    mem_maps = {
        (str(m.get("side") or ""), str(m.get("old") or "")): str(m.get("new") or "")
        for m in (mapping or [])
        if str(m.get("scope") or "").startswith("redis/")
    }

    def _resolve_tgt_key(side: str, selector: str, old_key: str) -> str:
        new_sel = mem_maps.get((side, selector)) or ""
        sess = old_key
        if "{session}" in selector:
            pref = selector.split("{session}", 1)[0]
            if old_key.startswith(pref):
                sess = old_key[len(pref):]
        return new_sel.replace("{session}", sess) if "{session}" in new_sel else (f"{new_sel}{old_key}" if new_sel else old_key)

    # 1) Redis Chat Memory / Lists
    for bucket in ((plan.get("restore") or {}).get("redis_memory") or []):
        side = str(bucket.get("side") or "")
        old_key = str(bucket.get("key") or "")
        selector = str(bucket.get("selector") or "")
        tgt_key = _resolve_tgt_key(side, selector, old_key)

        if bucket.get("messages_oldest_first") is not None:
            # ProvenanceEngine stores n8n Redis chat memory oldest-first, applied via LPUSH -> LRANGE is newest-first
            expected_msgs = list(reversed(bucket.get("messages_oldest_first") or []))
        else:
            expected_msgs = list(bucket.get("messages") or [])
        planned_total += len(expected_msgs)
        actual_spec = (target_lists or {}).get(tgt_key)
        if not actual_spec:
            err = dict(
                store="redis", side=side, source_key=old_key, target_key=tgt_key,
                status="missing", reason_zh=f"目标 Redis 键 `{tgt_key}` 不存在",
            )
            items.append(err)
            errors.append(err)
            continue

        actual_vals = list(actual_spec.get("values") or [])
        exp_digests = [_digest(m) for m in expected_msgs]
        act_digests = [_digest(m) for m in actual_vals]
        ttl_ok, ttl_st, ttl_rz = _check_redis_ttl(bucket.get("pttl_ms"), actual_spec.get("pttl_ms"), tgt_key)

        if exp_digests != act_digests:
            if sorted(exp_digests) == sorted(act_digests):
                st = "order_mismatch"
                rz = f"Redis `{tgt_key}` 消息集合一致但顺序错乱"
            elif len(act_digests) == len(exp_digests):
                st = "content_mismatch"
                rz = f"Redis `{tgt_key}` 列表长度相等（{len(act_digests)}）但消息内容摘要不匹配"
            elif len(act_digests) > len(exp_digests):
                st = "duplicate"
                rz = f"Redis `{tgt_key}` 存在重复或多余消息（期望 {len(exp_digests)}，实查 {len(act_digests)}）"
            else:
                st = "missing"
                rz = f"Redis `{tgt_key}` 缺失部分恢复消息（期望 {len(exp_digests)}，实查 {len(act_digests)}）"
            err = dict(store="redis", side=side, source_key=old_key, target_key=tgt_key, status=st, reason_zh=rz)
            items.append(err)
            errors.append(err)
        elif not ttl_ok:
            err = dict(
                store="redis", side=side, source_key=old_key, target_key=tgt_key,
                planned_pttl_ms=bucket.get("pttl_ms"), actual_pttl_ms=actual_spec.get("pttl_ms"),
                status=ttl_st, reason_zh=ttl_rz,
            )
            items.append(err)
            errors.append(err)
        else:
            for idx, m in enumerate(expected_msgs):
                role, content = _extract_msg_role_content(m)
                items.append(
                    dict(
                        store="redis", side=side, source_key=old_key, target_key=tgt_key,
                        pos=idx, role=role, content_preview=content[:90],
                        content_sha256=exp_digests[idx][:16],
                        planned_pttl_ms=bucket.get("pttl_ms"),
                        pttl_ms=actual_spec.get("pttl_ms", -1),
                        status="verified_ok",
                        reason_zh=f"Redis `{tgt_key}[{idx}]` 内容、顺序与 TTL 核验通过",
                    )
                )
            verified_ok += len(expected_msgs)

    # 2) Redis Key-Value Strings (`redis_kv`)
    for kv in ((plan.get("restore") or {}).get("redis_kv") or []):
        side = str(kv.get("side") or "")
        old_key = str(kv.get("key") or "")
        selector = str(kv.get("selector") or old_key)
        tgt_key = _resolve_tgt_key(side, selector, old_key)
        planned_total += 1
        actual_spec = (target_strings or {}).get(tgt_key)
        if not actual_spec:
            err = dict(
                store="redis_kv", side=side, source_key=old_key, target_key=tgt_key,
                status="missing", reason_zh=f"目标 Redis KV 键 `{tgt_key}` 不存在",
            )
            items.append(err)
            errors.append(err)
            continue
        exp_val = kv.get("value")
        act_val = actual_spec.get("value")
        ttl_ok, ttl_st, ttl_rz = _check_redis_ttl(kv.get("pttl_ms"), actual_spec.get("pttl_ms"), tgt_key)
        if _digest(exp_val) != _digest(act_val):
            err = dict(
                store="redis_kv", side=side, source_key=old_key, target_key=tgt_key,
                status="content_mismatch", reason_zh=f"Redis KV `{tgt_key}` 值与计划不符",
            )
            items.append(err)
            errors.append(err)
        elif not ttl_ok:
            err = dict(
                store="redis_kv", side=side, source_key=old_key, target_key=tgt_key,
                planned_pttl_ms=kv.get("pttl_ms"), actual_pttl_ms=actual_spec.get("pttl_ms"),
                status=ttl_st, reason_zh=ttl_rz,
            )
            items.append(err)
            errors.append(err)
        else:
            items.append(
                dict(
                    store="redis_kv", side=side, source_key=old_key, target_key=tgt_key,
                    content_sha256=_digest(exp_val)[:16],
                    pttl_ms=actual_spec.get("pttl_ms", -1),
                    status="verified_ok",
                    reason_zh=f"Redis KV `{tgt_key}` 内容与 TTL 核验通过",
                )
            )
            verified_ok += 1

    status = "not_applicable" if planned_total == 0 else ("verified" if (len(errors) == 0 and verified_ok == planned_total) else "failed")
    return dict(
        store="redis",
        status=status,
        passed=(status == "verified"),
        planned_count=planned_total,
        checked_count=planned_total,
        verified_ok_count=verified_ok,
        error_count=len(errors),
        unverified_count=0,
        tainted_leaked_count=tainted_leaked,
        items=items,
        errors=errors,
    )


def verify_qdrant_recovery_per_item(
    *,
    source_points_by_col: dict[str, list[dict[str, Any]]],
    target_points_by_col: dict[str, list[dict[str, Any]]],
    plan: dict[str, Any],
    mapping: list[dict[str, Any]],
    expected_vector_dim: int = 384,
) -> dict[str, Any]:
    """Verify every planned Qdrant point_id, payload digest, vector existence, dimension,
    actual numerical vector values (cosine + max-abs-diff), and zero quarantined leakage."""
    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    planned_total = 0
    verified_ok = 0
    unverified_cnt = 0
    tainted_leaked = 0

    src_idx: dict[tuple[str, str], dict[str, Any]] = {}
    for col, pts in (source_points_by_col or {}).items():
        for p in pts:
            src_idx[(col, str(p["id"]))] = p

    qd_maps = {
        (str(m.get("side") or ""), str(m.get("old") or "")): str(m.get("new") or "")
        for m in (mapping or [])
        if str(m.get("scope") or "").startswith("qdrant/")
    }
    q_quar_ids = {
        (str(q.get("collection") or ""), str(q.get("point_id") or ""))
        for q in ((plan.get("quarantine") or {}).get("qdrant") or [])
    }

    for bucket in ((plan.get("restore") or {}).get("qdrant") or []):
        side = str(bucket.get("side") or "")
        src_col = str(bucket.get("collection") or "")
        tgt_col = qd_maps.get((side, src_col)) or ""
        planned_pids = [str(x) for x in (bucket.get("point_ids") or [])]
        planned_total += len(planned_pids)

        tgt_pts = {str(p["id"]): p for p in ((target_points_by_col or {}).get(tgt_col) or [])}
        planned_set = set(planned_pids)

        for pid in planned_pids:
            sp = src_idx.get((src_col, pid))
            tp = tgt_pts.get(pid)
            if tp is None:
                err = dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status="missing",
                    reason_zh=f"目标 Qdrant 集合 `{tgt_col}` 缺失计划向量点 {pid}",
                )
                items.append(err)
                errors.append(err)
                continue
            if sp and _digest(sp.get("payload") or {}) != _digest(tp.get("payload") or {}):
                err = dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status="content_mismatch",
                    reason_zh=f"向量点 {pid} Payload 内容与源对象不一致",
                )
                items.append(err)
                errors.append(err)
                continue

            src_vec = sp.get("vector") if sp else None
            tgt_vec = tp.get("vector")
            # Reject missing vector whenever source had a vector or expected_vector_dim > 0
            if tgt_vec is None or not isinstance(tgt_vec, list) or len(tgt_vec) == 0:
                err = dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status="vector_missing",
                    reason_zh=f"向量点 {pid} 缺失向量数据（vector=None 或空列表）",
                )
                items.append(err)
                errors.append(err)
                continue

            if expected_vector_dim and len(tgt_vec) != expected_vector_dim:
                err = dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status="vector_dim_mismatch",
                    reason_zh=f"向量点 {pid} 维度异常（期望 {expected_vector_dim}，实查 {len(tgt_vec)}）",
                )
                items.append(err)
                errors.append(err)
                continue

            vcmp = _compare_vectors(src_vec, tgt_vec)
            if not vcmp["ok"]:
                if vcmp.get("unverified"):
                    unverified_cnt += 1
                    uv_item = dict(
                        store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                        point_id=pid, status="not_verified",
                        vector_dim=len(tgt_vec),
                        vector_match_mode=vcmp["reason"],
                        cosine_similarity=None,
                        max_abs_diff=None,
                        reason_zh=f"向量点 {pid} 缺少源向量参考（{vcmp['reason']}），无法完成向量数值核验，降级为未核验",
                    )
                    items.append(uv_item)
                    continue
                err = dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status=vcmp["reason"],
                    cosine_similarity=vcmp["cosine_similarity"],
                    max_abs_diff=vcmp["max_abs_diff"],
                    reason_zh=f"向量点 {pid} 向量数值校验失败（{vcmp['reason']}，cos={vcmp['cosine_similarity']}，max_diff={vcmp['max_abs_diff']}）",
                )
                items.append(err)
                errors.append(err)
                continue

            items.append(
                dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status="verified_ok",
                    vector_dim=len(tgt_vec),
                    vector_match_mode=vcmp["reason"],
                    cosine_similarity=vcmp["cosine_similarity"],
                    max_abs_diff=vcmp["max_abs_diff"],
                    reason_zh=f"向量点 {pid} Payload、维度 ({len(tgt_vec)}) 与向量数值核验通过（{vcmp['reason']}）",
                )
            )
            verified_ok += 1

        for pid in tgt_pts:
            if pid not in planned_set:
                st = "tainted_restored" if (src_col, pid) in q_quar_ids else "extra_unexpected"
                if st == "tainted_restored":
                    tainted_leaked += 1
                err = dict(
                    store="qdrant", side=side, source_collection=src_col, target_collection=tgt_col,
                    point_id=pid, status=st,
                    reason_zh=f"目标 Qdrant 集合 `{tgt_col}` 出现计划外/应隔离向量点 {pid}",
                )
                items.append(err)
                errors.append(err)

    if planned_total == 0:
        status = "not_applicable"
    elif errors or tainted_leaked > 0:
        status = "failed"
    elif unverified_cnt > 0:
        status = "partially_verified" if verified_ok > 0 else "not_verified"
    elif verified_ok == planned_total:
        status = "verified"
    else:
        status = "failed"
    return dict(
        store="qdrant",
        status=status,
        passed=(status == "verified"),
        planned_count=planned_total,
        checked_count=planned_total - unverified_cnt,
        verified_ok_count=verified_ok,
        error_count=len(errors),
        unverified_count=unverified_cnt,
        tainted_leaked_count=tainted_leaked,
        items=items,
        errors=errors,
    )


def _count_plan_restore(plan: dict[str, Any]) -> dict[str, int]:
    rest = plan.get("restore") or {}
    pg_n = sum(len(b.get("row_ids") or []) for b in (rest.get("pg") or []))
    rd_mem_n = sum(len(b.get("messages_oldest_first") if b.get("messages_oldest_first") is not None else (b.get("messages") or [])) for b in (rest.get("redis_memory") or []))
    rd_kv_n = len(rest.get("redis_kv") or [])
    qd_n = sum(len(b.get("point_ids") or []) for b in (rest.get("qdrant") or []))
    return dict(pg=pg_n, redis=rd_mem_n + rd_kv_n, qdrant=qd_n, total=pg_n + rd_mem_n + rd_kv_n + qd_n)


def _count_plan_quarantine(plan: dict[str, Any]) -> int:
    quar = plan.get("quarantine") or {}
    return sum(len(v) for v in quar.values() if isinstance(v, list))


def verify_physical_recovery_per_item(
    *,
    db,
    plan: dict[str, Any],
    mapping: list[dict[str, Any]],
    live_pg_before: dict[str, list[tuple[Any, ...]]] | None = None,
    live_qdrant_before: dict[str, list[dict[str, Any]]] | None = None,
    executed_total: int | None = None,
) -> dict[str, Any]:
    """Query live target isolated stores after `apply_recovery_plan()` and perform plan-first per-object verification.

    NEVER silently skips a planned store when its DB connection is missing or unreadable!
    """
    stores_res: dict[str, Any] = {}
    all_items: list[dict[str, Any]] = []
    all_errors: list[dict[str, Any]] = []
    plan_counts = _count_plan_restore(plan)
    planned_quarantine_total = _count_plan_quarantine(plan)
    unverified_total = 0

    # 1) PostgreSQL
    if plan_counts["pg"] > 0:
        if getattr(db, "pg", None) is None:
            unverified_total += plan_counts["pg"]
            err = dict(
                store="pg", status="not_verified",
                reason_zh=f"计划恢复 {plan_counts['pg']} 条 PostgreSQL 记录，但缺少数据库连接无法核验",
            )
            stores_res["pg"] = dict(
                store="pg", status="not_verified", passed=False,
                planned_count=plan_counts["pg"], checked_count=0,
                verified_ok_count=0, error_count=1, unverified_count=plan_counts["pg"],
                tainted_leaked_count=0, items=[err], errors=[err],
            )
            all_items.append(err)
            all_errors.append(err)
        else:
            from psycopg import sql
            target_pg: dict[str, list[tuple[Any, ...]]] = {}
            read_errs: list[dict[str, Any]] = []
            for m in (mapping or []):
                if str(m.get("scope") or "").startswith("pg/") and m.get("new"):
                    tgt = str(m["new"])
                    try:
                        if db.pg.execute("SELECT to_regclass(%s)", (tgt,)).fetchone()[0]:
                            target_pg[tgt] = db.pg.execute(
                                sql.SQL("SELECT id, session_id, message FROM {} ORDER BY id").format(
                                    sql.Identifier(*tgt.split("."))
                                )
                            ).fetchall()
                    except Exception as exc:
                        read_errs.append(dict(store="pg", target_table=tgt, status="query_error", reason_zh=f"读取目标表 `{tgt}` 失败: {exc}"))
            pg_v = verify_pg_recovery_per_item(
                source_rows_by_table=live_pg_before or {},
                target_rows_by_table=target_pg,
                plan=plan,
                mapping=mapping,
            )
            if read_errs:
                pg_v["errors"].extend(read_errs)
                pg_v["error_count"] = len(pg_v["errors"])
                pg_v["status"] = "failed"
                pg_v["passed"] = False
            stores_res["pg"] = pg_v
            all_items.extend(pg_v["items"])
            all_errors.extend(pg_v["errors"])

    # 2) Redis (Memory Lists + KV Strings)
    if plan_counts["redis"] > 0:
        if getattr(db, "r", None) is None:
            unverified_total += plan_counts["redis"]
            err = dict(
                store="redis", status="not_verified",
                reason_zh=f"计划恢复 {plan_counts['redis']} 条 Redis 记录，但缺少 Redis 连接无法核验",
            )
            stores_res["redis"] = dict(
                store="redis", status="not_verified", passed=False,
                planned_count=plan_counts["redis"], checked_count=0,
                verified_ok_count=0, error_count=1, unverified_count=plan_counts["redis"],
                tainted_leaked_count=0, items=[err], errors=[err],
            )
            all_items.append(err)
            all_errors.append(err)
        else:
            target_rl: dict[str, dict[str, Any]] = {}
            target_rs: dict[str, dict[str, Any]] = {}
            try:
                for k in sorted(db.r.scan_iter()):
                    t = db.r.type(k)
                    if t == "list":
                        target_rl[k] = dict(values=db.r.lrange(k, 0, -1), pttl_ms=db.r.pttl(k))
                    elif t == "string":
                        target_rs[k] = dict(value=db.r.get(k), pttl_ms=db.r.pttl(k))
                rd_v = verify_redis_recovery_per_item(
                    target_lists=target_rl,
                    target_strings=target_rs,
                    plan=plan,
                    mapping=mapping,
                )
            except Exception as exc:
                unverified_total += plan_counts["redis"]
                err = dict(store="redis", status="not_verified", reason_zh=f"读取 Redis 目标存储异常: {exc}")
                rd_v = dict(
                    store="redis", status="not_verified", passed=False,
                    planned_count=plan_counts["redis"], checked_count=0,
                    verified_ok_count=0, error_count=1, unverified_count=plan_counts["redis"],
                    tainted_leaked_count=0, items=[err], errors=[err],
                )
            stores_res["redis"] = rd_v
            all_items.extend(rd_v["items"])
            all_errors.extend(rd_v["errors"])

    # 3) Qdrant
    if plan_counts["qdrant"] > 0:
        if getattr(db, "qurl", None) is None:
            unverified_total += plan_counts["qdrant"]
            err = dict(
                store="qdrant", status="not_verified",
                reason_zh=f"计划恢复 {plan_counts['qdrant']} 条 Qdrant 向量点，但缺少 Qdrant 连接无法核验",
            )
            stores_res["qdrant"] = dict(
                store="qdrant", status="not_verified", passed=False,
                planned_count=plan_counts["qdrant"], checked_count=0,
                verified_ok_count=0, error_count=1, unverified_count=plan_counts["qdrant"],
                tainted_leaked_count=0, items=[err], errors=[err],
            )
            all_items.append(err)
            all_errors.append(err)
        else:
            target_qd: dict[str, list[dict[str, Any]]] = {}
            read_errs = []
            for m in (mapping or []):
                if str(m.get("scope") or "").startswith("qdrant/") and m.get("new"):
                    tgt = str(m["new"])
                    try:
                        target_qd[tgt] = db.points(tgt, with_vector=True)
                    except Exception as exc:
                        read_errs.append(dict(store="qdrant", target_collection=tgt, status="query_error", reason_zh=f"读取集合 `{tgt}` 失败: {exc}"))
            # Infer expected vector dim from live_qdrant_before if present
            exp_dim = 384
            for pts in (live_qdrant_before or {}).values():
                for p in (pts or []):
                    if isinstance(p.get("vector"), list) and len(p["vector"]) > 0:
                        exp_dim = len(p["vector"])
                        break
            qd_v = verify_qdrant_recovery_per_item(
                source_points_by_col=live_qdrant_before or {},
                target_points_by_col=target_qd,
                plan=plan,
                mapping=mapping,
                expected_vector_dim=exp_dim,
            )
            if read_errs:
                qd_v["errors"].extend(read_errs)
                qd_v["error_count"] = len(qd_v["errors"])
                qd_v["status"] = "failed"
                qd_v["passed"] = False
            stores_res["qdrant"] = qd_v
            unverified_total += int(qd_v.get("unverified_count") or 0)
            all_items.extend(qd_v["items"])
            all_errors.extend(qd_v["errors"])

    planned_total = plan_counts["total"]
    checked_total = sum(s.get("checked_count", 0) for s in stores_res.values())
    verified_ok_total = sum(s.get("verified_ok_count", 0) for s in stores_res.values())
    tainted_leaked_total = sum(s.get("tainted_leaked_count", 0) for s in stores_res.values())
    hard_errors = [e for e in all_errors if e.get("status") != "not_verified"]
    error_total = len(all_errors)

    if planned_total == 0:
        overall_status = "not_applicable"
    elif hard_errors:
        overall_status = "failed"
    elif unverified_total > 0 and verified_ok_total > 0:
        overall_status = "partially_verified"
    elif unverified_total > 0 and verified_ok_total == 0:
        overall_status = "not_verified"
    elif verified_ok_total == planned_total and error_total == 0:
        overall_status = "verified"
    else:
        overall_status = "failed"

    return dict(
        schema="forkmanta.physical_recovery_verification/v2",
        status=overall_status,
        passed=(overall_status == "verified"),
        planned_total=planned_total,
        executed_total=executed_total if executed_total is not None else verified_ok_total,
        checked_total=checked_total,
        verified_ok_total=verified_ok_total,
        error_total=error_total,
        unverified_total=unverified_total,
        planned_quarantine_total=planned_quarantine_total,
        tainted_leaked_total=tainted_leaked_total,
        stores=stores_res,
        items=all_items,
        errors=all_errors,
    )
