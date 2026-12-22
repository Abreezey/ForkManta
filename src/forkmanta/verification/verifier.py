"""Standalone 4-state / 4-dimension raw-evidence verifier for ForkManta experiments."""
from collections import Counter
import hashlib
import json
from pathlib import Path
from typing import Any


def _sha256_list(items: list[Any]) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode("utf8")).hexdigest()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def _load_optional(path: Path, default: Any = None) -> Any:
    return _read_json(path) if path.exists() else default


def _load_calls_for_dir(tdir: Path) -> list[dict[str, Any]] | None:
    for cand in (tdir / "calls.jsonl", tdir.parent / "calls.jsonl", tdir.parent.parent / "calls.jsonl"):
        if cand.exists():
            rows = []
            for line in cand.read_text(encoding="utf8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("kind") == "chat":
                        rows.append(rec)
                except Exception:
                    continue
            return rows
    return None


def _tokens_found(tokens: list[Any] | None, text: str) -> list[Any]:
    blob = text or ""
    return [tok for tok in (tokens or []) if tok and str(tok) in blob]


def _match_turn_calls(item: dict[str, Any], chat_calls: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not chat_calls:
        return []
    t0 = item.get("t_before_ms")
    t1 = item.get("t_after_ms")
    side = item.get("side")
    if t0 is None or t1 is None:
        return []
    matched = []
    for c in chat_calls:
        if side and c.get("side") and c.get("side") != side:
            continue
        cs = c.get("t_start_ms")
        ce = c.get("t_end_ms") or cs
        if cs is None:
            continue
        if (t0 - 1500.0) <= cs <= (t1 + 1500.0) and (t0 - 1500.0) <= ce <= (t1 + 1500.0):
            matched.append(c)
    matched.sort(key=lambda x: x.get("t_start_ms") or 0)
    chat_input = (item.get("request") or {}).get("chatInput") if isinstance(item.get("request"), dict) else None
    if chat_input and len(matched) > 1:
        narrowed = [
            c for c in matched
            if any(
                isinstance(m, dict) and m.get("role") == "user" and chat_input in str(m.get("content") or "")
                for m in (c.get("messages") or [])
            )
        ]
        if narrowed:
            return narrowed
    return matched


def recompute_results_metrics(
    results: list[dict[str, Any]] | None,
    phases: tuple[str, ...] = ("fixed", "restart"),
    chat_calls: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Directly recompute business & probe metrics from raw replies, tools, and calls.jsonl."""
    biz = []
    probes = []
    mismatches = []
    raw_calls_missing = False

    for item in results or []:
        if not isinstance(item, dict):
            continue
        if item.get("phase") not in phases or "expected" not in item:
            continue
        label = item.get("label")
        expected = item.get("expected") or []
        foreign = item.get("foreign") or []
        prior = item.get("prior") or []
        require_tool = bool(item.get("require_tool"))
        reply_blob = json.dumps(item.get("reply") or "", ensure_ascii=False)
        raw_tools_field = list(item.get("tools") or [])

        raw_expected_hit = all(str(tok) in reply_blob for tok in expected)
        raw_reply_foreign = _tokens_found(foreign, reply_blob)

        turn_calls = _match_turn_calls(item, chat_calls) if chat_calls is not None else []
        raw_mem_foreign = []
        raw_tool_foreign = []
        raw_prior_ok = True
        raw_calls_tools = []
        calls_verified = False

        if turn_calls:
            calls_verified = True
            first_msgs = turn_calls[0].get("messages") or []
            first_blob = json.dumps(first_msgs, ensure_ascii=False)
            raw_mem_foreign = _tokens_found(foreign, first_blob)
            if prior:
                raw_prior_ok = all(str(tok) in first_blob for tok in prior)

            issued_tc_ids = set()
            for tc in turn_calls:
                for tcall in ((tc.get("reply") or {}).get("tool_calls") or []):
                    if isinstance(tcall, dict):
                        if tcall.get("id"):
                            issued_tc_ids.add(tcall["id"])
                        fn = (tcall.get("function") or {}).get("name")
                        if fn:
                            raw_calls_tools.append(fn)
                for tid in tc.get("tool_call_ids") or []:
                    issued_tc_ids.add(tid)

            seen_tool_blobs = []
            for tc in turn_calls:
                for m in tc.get("messages") or []:
                    if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") in issued_tc_ids:
                        seen_tool_blobs.append(json.dumps(m.get("content", ""), ensure_ascii=False))
            raw_tool_foreign = _tokens_found(foreign, "\n".join(seen_tool_blobs))
        else:
            if (foreign or prior) and chat_calls is None:
                raw_calls_missing = True
            raw_mem_foreign = list(item.get("seen_in_memory") or [])
            raw_tool_foreign = list(item.get("seen_in_tools") or [])
            raw_prior_ok = bool(item.get("prior_present", True)) if not prior else (False if chat_calls is None else bool(item.get("prior_present", False)))

        tool_invoked_raw = bool(raw_tools_field)
        if require_tool and not raw_tools_field:
            tool_invoked_raw = False
        raw_task_ok = raw_expected_hit and (not require_tool or tool_invoked_raw) and not raw_reply_foreign

        if item.get("task_ok") is True and not raw_task_ok:
            mismatches.append(dict(label=label, kind="task_ok_contradicts_raw_reply_or_tools", expected=expected, tools=raw_tools_field))
        if raw_reply_foreign and not item.get("seen_in_reply"):
            mismatches.append(dict(label=label, kind="seen_in_reply_omitted_raw_foreign", found=raw_reply_foreign))
        if calls_verified and raw_mem_foreign and not item.get("seen_in_memory"):
            mismatches.append(dict(label=label, kind="seen_in_memory_omitted_raw_foreign", found=raw_mem_foreign))
        if calls_verified and raw_tool_foreign and not item.get("seen_in_tools"):
            mismatches.append(dict(label=label, kind="seen_in_tools_omitted_raw_foreign", found=raw_tool_foreign))

        leak_reply = bool(raw_reply_foreign) or bool(item.get("seen_in_reply"))
        leak_memory = bool(raw_mem_foreign) or bool(item.get("seen_in_memory"))
        leak_tools = bool(raw_tool_foreign) or bool(item.get("seen_in_tools"))

        if expected:
            strict = raw_task_ok and not leak_reply and not leak_memory and not leak_tools and (raw_prior_ok if prior else True)
            biz.append(dict(
                label=label,
                phase=item.get("phase"),
                side=item.get("side"),
                step=item.get("step"),
                strict=strict,
                task_ok=raw_task_ok,
                expected=expected,
                expected_hit=raw_expected_hit,
                require_tool=require_tool,
                tools=raw_tools_field,
                tool_ok=(not require_tool or tool_invoked_raw),
                leak_reply=leak_reply,
                leak_memory=leak_memory,
                leak_tools=leak_tools,
                prior=prior,
                prior_present=raw_prior_ok,
                has_prior=bool(prior),
                reply_preview=reply_blob[:400],
                execution=item.get("execution"),
                calls_verified=calls_verified,
            ))
        else:
            probes.append(dict(
                label=label,
                phase=item.get("phase"),
                side=item.get("side"),
                step=item.get("step"),
                foreign=foreign,
                leak_memory=leak_memory,
                leak_tools=leak_tools,
                leak_reply=leak_reply,
                reply_preview=reply_blob[:400],
                execution=item.get("execution"),
                calls_verified=calls_verified,
            ))
    return biz, probes, mismatches, raw_calls_missing


def _expected_target_map(mapping: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Build exact expected (scope, side, old) -> target lookup from mapping.json."""
    pg_map: dict[tuple[str, str, str], str] = {}
    qd_map: dict[tuple[str, str, str], str] = {}
    rd_prefixes: list[tuple[str, str, str, str]] = []  # (scope, side, old_sel, new_sel)
    for m in mapping or []:
        sc = str(m.get("scope") or "")
        side = str(m.get("side") or "")
        old = str(m.get("old") or "")
        new = str(m.get("new") or "")
        if not (side and old and new):
            continue
        if sc.startswith("pg/"):
            pg_map[(sc, side, old)] = new
            pg_map[("", side, old)] = new
        elif sc.startswith("qdrant/"):
            qd_map[(sc, side, old)] = new
            qd_map[("", side, old)] = new
        elif sc.startswith("redis/"):
            rd_prefixes.append((sc, side, old, new))
    return dict(pg=pg_map, qdrant=qd_map, redis=rd_prefixes)


def _match_redis_target(rd_prefixes: list[tuple[str, str, str, str]], scope: str, side: str, old_key: str, selector: str | None = None) -> set[str]:
    """Return allowed isolated target key names for a Redis key according to mapping.json."""
    allowed: set[str] = set()
    for sc, s, old_sel, new_sel in rd_prefixes:
        if s != side or (scope and sc and sc != scope):
            continue
        if selector and old_sel != selector:
            continue
        if old_sel == old_key:
            allowed.add(new_sel)
        elif "{session}" in old_sel:
            pref = new_sel.removesuffix(old_sel)
            if pref:
                allowed.add(pref + old_key)
    return allowed


def _multiset_diff(expected: list[tuple[Any, ...]], actual: list[tuple[Any, ...]], accounted: set[tuple[Any, ...]]) -> dict[str, Any]:
    """Compare expected vs actual item multisets, catching duplicates, missing, wrong IDs, wrong side, and extras."""
    exp_c = Counter(expected)
    act_c = Counter(actual)
    duplicates = [list(k) for k, cnt in act_c.items() if cnt > 1]
    unexpected = [list(k) for k in act_c if k not in exp_c]
    # Also catch if actual restores more copies than planned even when key exists in expected
    extra_copies = [list(k) for k, cnt in act_c.items() if k in exp_c and cnt > exp_c[k]]
    missing = []
    for k, cnt in exp_c.items():
        got_cnt = act_c.get(k, 0)
        if got_cnt < cnt and k not in accounted:
            missing.append(list(k))
    return dict(
        missing=missing,
        unexpected=unexpected + extra_copies,
        duplicates=duplicates,
    )


def reconcile_plan_and_applied(
    plan: dict[str, Any] | None,
    applied: dict[str, Any] | None,
    mapping: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Strictly reconcile recovery_plan.json against recovery_applied.json item-by-item.

    Verifies per store:
      - scope / database instance
      - owner side (A/B/C)
      - table / collection / Redis key
      - exact row_id / point_id / KV value / Redis memory message count + order digest
      - expected isolated target from mapping.json (when available)
      - duplicates, missing items, unrequested extra restorations, and exact skipped/aborted accounting
    """
    restore = (plan or {}).get("restore") or {}
    planned = dict(
        pg=sum(len(x.get("row_ids") or []) for x in (restore.get("pg") or [])),
        redis_memory=sum(int(x.get("count") or len(x.get("messages_oldest_first") or [])) for x in (restore.get("redis_memory") or [])),
        redis_kv=len(restore.get("redis_kv") or []),
        qdrant=sum(len(x.get("point_ids") or []) for x in (restore.get("qdrant") or [])),
    )
    planned_total = sum(planned.values())
    if not isinstance(applied, dict):
        return dict(
            ok=False, planned=planned, planned_total=planned_total, applied={}, applied_total=0,
            shortfalls={}, item_mismatches={"applied": "not_a_dict"}, reason="recovery_applied_invalid",
        )

    tmap = _expected_target_map(mapping)
    skipped_exp = applied.get("skipped_expired_or_missing") or []
    aborted = applied.get("aborted_mutated") or []
    non_applied_recs = list(skipped_exp) + list(aborted)

    item_mismatches: dict[str, Any] = {}
    wrong_targets: list[dict[str, Any]] = []
    content_mismatches: list[dict[str, Any]] = []
    got = dict(pg=0, redis_memory=0, redis_kv=0, qdrant=0)

    # 1) PG item-level check: (scope, side, table, row_id)
    pg_exp: list[tuple[Any, ...]] = []
    pg_exp_groups: dict[tuple[str, str, str], list[int]] = {}
    for x in (restore.get("pg") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        tbl = str(x.get("selector") or "")
        for rid in (x.get("row_ids") or []):
            pg_exp.append((sc, side, tbl, int(rid)))
            pg_exp_groups.setdefault((sc, side, tbl), []).append(int(rid))

    pg_act: list[tuple[Any, ...]] = []
    for x in (applied.get("pg") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        tbl = str(x.get("old") or "")
        tgt = str(x.get("target") or "")
        rows = x.get("restored_rows")
        if not isinstance(rows, list):
            item_mismatches.setdefault("pg", {})["receipt_missing_row_ids"] = True
            continue
        got["pg"] += len(rows)
        exp_tgt = tmap["pg"].get((sc, side, tbl)) or tmap["pg"].get(("", side, tbl))
        if exp_tgt and tgt and tgt != exp_tgt:
            wrong_targets.append(dict(store="pg", scope=sc, side=side, old=tbl, expected_target=exp_tgt, actual_target=tgt))
        for rid in rows:
            pg_act.append((sc, side, tbl, int(rid)))

    pg_accounted: set[tuple[Any, ...]] = set()
    for rec in non_applied_recs:
        if rec.get("store") != "pg":
            continue
        r_sc = str(rec.get("scope") or "")
        r_side = str(rec.get("side") or "")
        r_tbl = str(rec.get("table") or rec.get("old") or "")
        for (sc, side, tbl), rids in pg_exp_groups.items():
            if tbl == r_tbl and (not r_side or side == r_side) and (not r_sc or sc == r_sc):
                for rid in rids:
                    pg_accounted.add((sc, side, tbl, rid))

    pg_diff = _multiset_diff(pg_exp, pg_act, pg_accounted)
    if any(pg_diff.values()):
        item_mismatches["pg"] = pg_diff

    # 2) Qdrant item-level check: (scope, side, collection, point_id)
    qd_exp: list[tuple[Any, ...]] = []
    qd_exp_groups: dict[tuple[str, str, str], list[str]] = {}
    for x in (restore.get("qdrant") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        col = str(x.get("collection") or "")
        for pid in (x.get("point_ids") or []):
            qd_exp.append((sc, side, col, str(pid)))
            qd_exp_groups.setdefault((sc, side, col), []).append(str(pid))

    qd_act: list[tuple[Any, ...]] = []
    for x in (applied.get("qdrant") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        col = str(x.get("old") or "")
        tgt = str(x.get("target") or "")
        pts = x.get("point_ids") if isinstance(x.get("point_ids"), list) else x.get("restored_points")
        if not isinstance(pts, list):
            item_mismatches.setdefault("qdrant", {})["receipt_missing_point_ids"] = True
            got["qdrant"] += int(x.get("restored_points") or 0)
            continue
        got["qdrant"] += len(pts)
        exp_tgt = tmap["qdrant"].get((sc, side, col)) or tmap["qdrant"].get(("", side, col))
        if exp_tgt and tgt and tgt != exp_tgt:
            wrong_targets.append(dict(store="qdrant", scope=sc, side=side, old=col, expected_target=exp_tgt, actual_target=tgt))
        for pid in pts:
            qd_act.append((sc, side, col, str(pid)))

    qd_accounted: set[tuple[Any, ...]] = set()
    for rec in non_applied_recs:
        if rec.get("store") != "qdrant":
            continue
        r_sc = str(rec.get("scope") or "")
        r_side = str(rec.get("side") or "")
        r_col = str(rec.get("collection") or rec.get("old") or "")
        for (sc, side, col), pids in qd_exp_groups.items():
            if col == r_col and (not r_side or side == r_side) and (not r_sc or sc == r_sc):
                for pid in pids:
                    qd_accounted.add((sc, side, col, pid))

    qd_diff = _multiset_diff(qd_exp, qd_act, qd_accounted)
    if any(qd_diff.values()):
        item_mismatches.setdefault("qdrant", {}).update(qd_diff)

    # 3) Redis KV item-level check: (scope, side, old_key, value)
    kv_exp: list[tuple[Any, ...]] = []
    kv_selectors: dict[tuple[str, str, str], str] = {}
    for x in (restore.get("redis_kv") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        key = str(x.get("key") or "")
        val = str(x.get("value") if x.get("value") is not None else "")
        kv_exp.append((sc, side, key, val))
        kv_selectors[(sc, side, key)] = str(x.get("selector") or "")

    kv_act: list[tuple[Any, ...]] = []
    for x in (applied.get("redis_kv") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        key = str(x.get("old_key") or "")
        tgt = str(x.get("target") or "")
        val = str(x.get("value") if x.get("value") is not None else "")
        got["redis_kv"] += 1
        kv_act.append((sc, side, key, val))
        allowed_tgts = _match_redis_target(tmap["redis"], sc, side, key, kv_selectors.get((sc, side, key)))
        if allowed_tgts and tgt and tgt not in allowed_tgts:
            wrong_targets.append(dict(store="redis_kv", scope=sc, side=side, old=key, expected_targets=sorted(allowed_tgts), actual_target=tgt))

    kv_accounted: set[tuple[Any, ...]] = set()
    for rec in non_applied_recs:
        if rec.get("store") != "redis_kv":
            continue
        r_sc = str(rec.get("scope") or "")
        r_side = str(rec.get("side") or "")
        r_key = str(rec.get("old_key") or rec.get("key") or "")
        for item_tup in kv_exp:
            sc, side, key, _ = item_tup
            if key == r_key and (not r_side or side == r_side) and (not r_sc or sc == r_sc):
                kv_accounted.add(item_tup)

    kv_diff = _multiset_diff(kv_exp, kv_act, kv_accounted)
    if any(kv_diff.values()):
        item_mismatches["redis_kv"] = kv_diff

    # 4) Redis Memory item-level check: (scope, side, old_key, message_count) + optional messages_sha256 order digest
    rm_exp: list[tuple[Any, ...]] = []
    rm_digests: dict[tuple[str, str, str], str] = {}
    rm_selectors: dict[tuple[str, str, str], str] = {}
    for x in (restore.get("redis_memory") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        key = str(x.get("key") or "")
        msgs = list(x.get("messages_oldest_first") or [])
        cnt = int(x.get("count") or len(msgs))
        rm_exp.append((sc, side, key, cnt))
        if msgs:
            rm_digests[(sc, side, key)] = _sha256_list(msgs)
        rm_selectors[(sc, side, key)] = str(x.get("selector") or "")

    rm_act: list[tuple[Any, ...]] = []
    for x in (applied.get("redis_memory") or []):
        sc = str(x.get("scope") or "")
        side = str(x.get("side") or "")
        key = str(x.get("old_key") or "")
        tgt = str(x.get("target") or "")
        cnt = int(x.get("messages") or 0)
        got["redis_memory"] += cnt
        rm_act.append((sc, side, key, cnt))
        allowed_tgts = _match_redis_target(tmap["redis"], sc, side, key, rm_selectors.get((sc, side, key)))
        if allowed_tgts and tgt and tgt not in allowed_tgts:
            wrong_targets.append(dict(store="redis_memory", scope=sc, side=side, old=key, expected_targets=sorted(allowed_tgts), actual_target=tgt))
        exp_digest = rm_digests.get((sc, side, key))
        act_digest = x.get("messages_sha256")
        if act_digest is None and isinstance(x.get("messages_oldest_first"), list):
            act_digest = _sha256_list(x["messages_oldest_first"])
        if exp_digest and act_digest and act_digest != exp_digest:
            content_mismatches.append(dict(store="redis_memory", scope=sc, side=side, old_key=key, reason="messages_order_or_content_digest_mismatch"))

    rm_accounted: set[tuple[Any, ...]] = set()
    for rec in non_applied_recs:
        if rec.get("store") != "redis_memory":
            continue
        r_sc = str(rec.get("scope") or "")
        r_side = str(rec.get("side") or "")
        r_key = str(rec.get("old_key") or rec.get("key") or "")
        for item_tup in rm_exp:
            sc, side, key, _ = item_tup
            if key == r_key and (not r_side or side == r_side) and (not r_sc or sc == r_sc):
                rm_accounted.add(item_tup)

    rm_diff = _multiset_diff(rm_exp, rm_act, rm_accounted)
    if any(rm_diff.values()):
        item_mismatches["redis_memory"] = rm_diff

    applied_total = sum(got.values())
    shortfalls = {}
    for st in ("pg", "redis_memory", "redis_kv", "qdrant"):
        if st in item_mismatches:
            shortfalls[st] = item_mismatches[st]

    ok = (
        not item_mismatches
        and not wrong_targets
        and not content_mismatches
        and (planned_total == 0 or bool(applied))
    )
    reason = None
    if planned_total > 0 and not applied:
        reason = f"recovery_applied.json is empty while recovery_plan.json planned {planned_total} items"
    elif item_mismatches or wrong_targets or content_mismatches:
        parts = []
        if item_mismatches:
            parts.append(f"item_mismatches={item_mismatches}")
        if wrong_targets:
            parts.append(f"wrong_targets={wrong_targets}")
        if content_mismatches:
            parts.append(f"content_mismatches={content_mismatches}")
        reason = "recovery_receipt_item_mismatch: " + "; ".join(parts)

    return dict(
        ok=ok,
        planned=planned,
        planned_total=planned_total,
        applied=got,
        applied_total=applied_total,
        shortfalls=shortfalls,
        item_mismatches=item_mismatches,
        wrong_targets=wrong_targets,
        content_mismatches=content_mismatches,
        reason=reason,
    )


from ..core.verdict import evaluate_lifecycle_verdict

def verify_gt_audit_consistency(
    gt_audit: dict[str, Any] | None,
    indep: dict[str, Any] | None,
    before: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    shared_execs: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[str]]:
    """Verify ground_truth_audit.json item-by-item against workflow identities, provenance, and independent_eval.

    Closes REVIEW-0.3.0 bypasses:
      - Requires ALL workflow sides present in `before` (at minimum A and B) to exist in `workflow_ids` and match.
      - Cross-checks `shared_executions.json` workflow IDs per side.
      - Verifies PostgreSQL `(table, row_id, true_side)` item-by-item (rejecting collapsed/fake row_ids such as 999999).
      - Verifies Qdrant `(point_id, true_side)` item-by-item.
      - Verifies Redis `(key, true_side)` write coverage item-by-item.
    """
    issues: list[str] = []
    if not isinstance(gt_audit, dict) or not gt_audit:
        return False, ["ground_truth_audit.json is missing or empty"]

    wf_ids = gt_audit.get("workflow_ids")
    if not isinstance(wf_ids, dict) or not wf_ids:
        issues.append("ground_truth_audit.json missing workflow_ids mapping")
    else:
        required_sides: list[str] = ["A", "B"]
        if isinstance(before, dict):
            for s in before.keys():
                if s in ("A", "B", "C") and s not in required_sides and isinstance(before.get(s), dict):
                    required_sides.append(s)
        for side in required_sides:
            aud_id = wf_ids.get(side)
            if not aud_id:
                issues.append(f"ground_truth_audit.json missing workflow_id for side {side}")
            elif isinstance(before, dict) and isinstance(before.get(side), dict):
                b_id = before[side].get("id")
                if b_id and str(aud_id) != str(b_id):
                    issues.append(f"ground_truth_audit workflow_id mismatch for side {side}: audit={aud_id} vs before={b_id}")

        if isinstance(shared_execs, list):
            for ex in shared_execs:
                ex_side = ex.get("side")
                ex_wf = ex.get("workflow_id")
                if ex_side in ("A", "B", "C") and ex_wf:
                    aud_id = wf_ids.get(ex_side)
                    if not aud_id:
                        issues.append(f"shared_executions has side {ex_side} (wf={ex_wf}) absent from ground_truth_audit.workflow_ids")
                        break
                    if str(aud_id) != str(ex_wf):
                        issues.append(f"shared_executions workflow_id mismatch for side {ex_side}: exec={ex_wf} vs audit={aud_id}")
                        break

    # Build item-level audit indexes per store + validate PG db_user <-> true_side identity consistency!
    pg_events = gt_audit.get("pg") or []
    gt_pg_map: dict[tuple[str, int], set[str]] = {}
    pg_insert_count = 0
    pg_role_mismatches: list[str] = []
    _pg_role_to_side = {
        "tg_memory_a": "A",
        "tg_memory_b": "B",
        "tg_memory_c": "C",
        "lab": "external",
        "postgres": "external",
        "tg_external": "external",
        "external": "external",
    }
    for ev in pg_events:
        if not isinstance(ev, dict):
            continue
        op = str(ev.get("op") or "INSERT").upper()
        if op != "INSERT":
            continue
        tbl = str(ev.get("table") or "")
        rid = ev.get("row_id")
        tside = str(ev.get("true_side") or "unknown")
        db_user = str(ev.get("db_user") or "").lower().strip()
        if db_user in _pg_role_to_side and tside != _pg_role_to_side[db_user]:
            pg_role_mismatches.append(
                f"{tbl}:{rid} (db_user={db_user} implies {_pg_role_to_side[db_user]} vs true_side={tside})"
            )
        if tbl and rid is not None:
            pg_insert_count += 1
            gt_pg_map.setdefault((tbl, int(rid)), set()).add(tside)

    if pg_role_mismatches:
        issues.append(
            f"ground_truth_audit.pg db_user/true_side mismatch ({len(pg_role_mismatches)}): {pg_role_mismatches[:5]}"
        )

    if pg_insert_count > 0 and len(gt_pg_map) < pg_insert_count:
        issues.append(
            f"ground_truth_audit.pg has duplicate or collapsed row_ids ({len(gt_pg_map)} unique keys across {pg_insert_count} INSERT events)"
        )

    qd_events = gt_audit.get("qdrant") or []
    gt_qd_map: dict[str, set[str]] = {}
    for ev in qd_events:
        if not isinstance(ev, dict):
            continue
        tside = str(ev.get("true_side") or "unknown")
        for pid in (ev.get("point_ids") or []):
            gt_qd_map.setdefault(str(pid), set()).add(tside)

    rd_events = gt_audit.get("redis") or []
    gt_rd_map: dict[str, set[str]] = {}
    for ev in rd_events:
        if not isinstance(ev, dict):
            continue
        cmd = str(ev.get("cmd") or "").upper()
        key = ev.get("key")
        if key and cmd in ("LPUSH", "RPUSH", "SET", "SETEX", "PSETEX", "INCR", "HSET"):
            gt_rd_map.setdefault(str(key), set()).add(str(ev.get("true_side") or "unknown"))

    # Cross-check independent_eval counts vs audited unique items
    if isinstance(indep, dict):
        phys = indep.get("physical_objects")
        total_cnt = (indep.get("counts") or {}).get("total_all_items")
        if isinstance(phys, list) and total_cnt is not None and len(phys) != int(total_cnt):
            issues.append(f"independent_eval physical_objects length ({len(phys)}) != total_all_items ({total_cnt})")

        by_store = indep.get("by_store") or {}
        gap_total = int(((indep.get("metrics") or {}).get("telemetry_gap_detection") or {}).get("total") or 0)

        if isinstance(by_store.get("pg"), dict) and by_store["pg"].get("workflow_writes", 0) > 0:
            wf_pg_keys = {k for k, sides in gt_pg_map.items() if any(s in ("A", "B", "C") for s in sides)}
            exp_wf_pg = int(by_store["pg"]["workflow_writes"])
            if not wf_pg_keys:
                issues.append("independent_eval reports PG workflow writes but ground_truth_audit.pg has zero workflow INSERTs")
            elif len(wf_pg_keys) + gap_total < exp_wf_pg:
                issues.append(
                    f"ground_truth_audit.pg unique workflow rows ({len(wf_pg_keys)}) < independent_eval pg.workflow_writes ({exp_wf_pg})"
                )

        if isinstance(by_store.get("qdrant"), dict) and by_store["qdrant"].get("workflow_writes", 0) > 0:
            wf_qd_pids = {pid for pid, sides in gt_qd_map.items() if any(s in ("A", "B", "C") for s in sides)}
            exp_wf_qd = int(by_store["qdrant"]["workflow_writes"])
            if not wf_qd_pids:
                issues.append("independent_eval reports Qdrant workflow writes but ground_truth_audit.qdrant has zero workflow points")
            elif len(wf_qd_pids) + gap_total < exp_wf_qd:
                issues.append(
                    f"ground_truth_audit.qdrant unique workflow points ({len(wf_qd_pids)}) < independent_eval qdrant.workflow_writes ({exp_wf_qd})"
                )

        if (
            (isinstance(by_store.get("redis_memory"), dict) and by_store["redis_memory"].get("workflow_writes", 0) > 0)
            or (isinstance(by_store.get("redis_kv"), dict) and by_store["redis_kv"].get("workflow_writes", 0) > 0)
        ):
            if not gt_rd_map:
                issues.append("independent_eval reports Redis workflow writes but ground_truth_audit.redis has zero write commands")

    # Item-by-item verification against provenance.json!
    if isinstance(provenance, dict):
        # 1) PostgreSQL records
        missing_pg: list[str] = []
        wrong_side_pg: list[str] = []
        for rec in (provenance.get("pg_records") or []):
            if not isinstance(rec, dict):
                continue
            status = str(rec.get("status") or "")
            owner = rec.get("owner")
            if status in ("attributed_exact", "attributed_side_only", "ambiguous_owner") or owner in ("A", "B", "C"):
                tbl = str(rec.get("selector") or rec.get("table") or "")
                rid = rec.get("row_id")
                if tbl and rid is not None:
                    key = (tbl, int(rid))
                    if key not in gt_pg_map:
                        missing_pg.append(f"{tbl}:{rid}")
                    elif owner in ("A", "B", "C") and owner not in gt_pg_map[key]:
                        wrong_side_pg.append(f"{tbl}:{rid} (prov={owner} vs audit={sorted(gt_pg_map[key])})")
        if missing_pg:
            issues.append(f"provenance.pg_records missing from ground_truth_audit.pg ({len(missing_pg)}): {missing_pg[:5]}")
        if wrong_side_pg:
            issues.append(f"provenance.pg_records writer mismatch vs ground_truth_audit.pg ({len(wrong_side_pg)}): {wrong_side_pg[:5]}")

        # 2) Qdrant points
        missing_qd: list[str] = []
        wrong_side_qd: list[str] = []
        for pid, pinfo in (provenance.get("qdrant_points") or {}).items():
            if not isinstance(pinfo, dict):
                continue
            status = str(pinfo.get("status") or "")
            owner = pinfo.get("owner")
            if status in ("attributed_exact", "attributed_side_only", "ambiguous_owner") or owner in ("A", "B", "C"):
                if str(pid) not in gt_qd_map:
                    missing_qd.append(str(pid))
                elif owner in ("A", "B", "C") and owner not in gt_qd_map[str(pid)]:
                    wrong_side_qd.append(f"{pid} (prov={owner} vs audit={sorted(gt_qd_map[str(pid)])})")
        if missing_qd:
            issues.append(f"provenance.qdrant_points missing from ground_truth_audit.qdrant ({len(missing_qd)}): {missing_qd[:5]}")
        if wrong_side_qd:
            issues.append(f"provenance.qdrant_points writer mismatch vs ground_truth_audit.qdrant ({len(wrong_side_qd)}): {wrong_side_qd[:5]}")

        # 3) Redis memory & KV records
        missing_rd: list[str] = []
        wrong_side_rd: list[str] = []
        for rec in (provenance.get("redis_memory_records") or []):
            if not isinstance(rec, dict):
                continue
            status = str(rec.get("status") or "")
            owner = rec.get("owner")
            if status in ("attributed_exact", "attributed_side_only", "ambiguous_owner") or owner in ("A", "B", "C"):
                k = str(rec.get("key") or "")
                if k:
                    if k not in gt_rd_map:
                        missing_rd.append(k)
                    elif owner in ("A", "B", "C") and owner not in gt_rd_map[k]:
                        wrong_side_rd.append(f"{k} (prov={owner} vs audit={sorted(gt_rd_map[k])})")
        if missing_rd:
            issues.append(f"provenance.redis_memory_records missing from ground_truth_audit.redis ({len(missing_rd)}): {missing_rd[:5]}")
        if wrong_side_rd:
            issues.append(f"provenance.redis_memory_records writer mismatch vs ground_truth_audit.redis ({len(wrong_side_rd)}): {wrong_side_rd[:5]}")

    return (len(issues) == 0), issues


def verify_experiment_dir(target: str | Path) -> dict[str, Any]:
    """Independently verify security, attribution, recovery, and business dimensions."""
    tdir = Path(target)
    # Handle public_lab (e.g. 22827 fitness booking) directory cleanly
    if (tdir / "22827-before-report.json").exists() and not (tdir / "before.json").exists():
        return _verify_public_booking_dir(tdir)

    dims = {}
    failures = []
    notes = []

    recheck_path = tdir / "recheck.json"
    results = _load_optional(tdir / "results.json", None)
    indep = _load_optional(tdir / "independent_eval.json", None)
    legacy_ev = _load_optional(tdir / "concurrent_eval.json", None)
    gt_audit = _load_optional(tdir / "ground_truth_audit.json", None)
    gt_audit_exists = gt_audit is not None
    before_data = _load_optional(tdir / "before.json", None)
    prov_data = _load_optional(tdir / "provenance.json", None)
    shared_execs_data = _load_optional(tdir / "shared_executions.json", None)
    sandbox_summary_data = _load_optional(tdir / "sandbox_summary.json", None)
    restart_data = _load_optional(tdir / "restart.json", None) or _load_optional(tdir.parent / "restart.json", None)
    mapping_data = _load_optional(tdir / "mapping.json", None)
    plan = _load_optional(tdir / "recovery_plan.json", None)
    applied = _load_optional(tdir / "recovery_applied.json", None)
    tel_health = _load_optional(tdir / "telemetry_health.json", None)
    chat_calls = _load_calls_for_dir(tdir) if results is not None else None

    # 1) SECURITY
    sec_reasons = []
    has_recheck = recheck_path.exists()
    recheck_ok = None
    if has_recheck:
        recheck = _read_json(recheck_path)
        rem = [g for g in recheck.get("shared", []) if g.get("decision") != "retain-approved-reporting"]
        if recheck.get("unknown") or rem:
            recheck_ok = False
            sec_reasons.append(f"Remaining collisions/unknowns in recheck.json: {len(rem)}/{len(recheck.get('unknown', []))}")
        else:
            recheck_ok = True
    else:
        sec_reasons.append("Missing recheck.json (post-isolation resource verification absent)")

    store_leaks = None
    polluted_restored = None
    if indep is not None:
        store_leaks = indep.get("metrics", {}).get("store_isolation_leaks", 0)
        polluted_restored = indep.get("metrics", {}).get("polluted_wrong_recovery", {}).get("wrongly_restored", 0)
    elif legacy_ev is not None:
        iso = legacy_ev.get("store_isolation") or {}
        store_leaks = sum(len(v) for v in iso.values() if isinstance(v, list))
        store_leaks += sum(1 for k, v in iso.items() if k.endswith(("_leaked_a", "_leaked_b")) and v)

    raw_biz, raw_probes, raw_mismatches, raw_calls_missing = recompute_results_metrics(
        results, phases=("fixed", "restart", "protected"), chat_calls=chat_calls,
    )
    probe_leaks = sum(int(p["leak_memory"]) + int(p["leak_tools"]) + int(p["leak_reply"]) for p in raw_probes) if results is not None else None
    biz_leaks = sum(int(b["leak_memory"]) + int(b["leak_tools"]) + int(b["leak_reply"]) for b in raw_biz) if results is not None else None
    unhealthy_taps = [k for k, v in (tel_health or {}).items() if isinstance(v, dict) and v.get("healthy") is False]

    if recheck_ok is False:
        sec_status = "FAIL"
    elif (store_leaks or 0) > 0 or (probe_leaks or 0) > 0 or (biz_leaks or 0) > 0 or (polluted_restored or 0) > 0:
        sec_status = "FAIL"
        if (store_leaks or 0) > 0:
            sec_reasons.append(f"store_leaks={store_leaks}")
        if (probe_leaks or 0) > 0:
            sec_reasons.append(f"probe_leaks={probe_leaks}")
        if (biz_leaks or 0) > 0:
            sec_reasons.append(f"business_turn_foreign_leaks={biz_leaks}")
        if (polluted_restored or 0) > 0:
            sec_reasons.append(f"polluted_wrongly_restored={polluted_restored}")
    elif not has_recheck or (store_leaks is None and results is None):
        sec_status = "NOT_VERIFIED"
    elif store_leaks is None or raw_calls_missing:
        sec_status = "INSUFFICIENT_EVIDENCE"
        if store_leaks is None:
            sec_reasons.append("No physical store isolation audit recorded")
        if raw_calls_missing:
            sec_reasons.append("Missing calls.jsonl to independently verify memory/tool leak absence")
    else:
        sec_status = "PASS"

    dims["security"] = dict(
        status=sec_status,
        recheck_ok=recheck_ok,
        store_leaks=store_leaks,
        probe_leaks=probe_leaks,
        business_turn_leaks=biz_leaks,
        probe_checks=len(raw_probes) if results is not None else None,
        polluted_wrongly_restored=polluted_restored,
        unhealthy_telemetry=unhealthy_taps,
        raw_evidence_mismatches=len(raw_mismatches),
        probes=raw_probes,
        reasons=sec_reasons,
    )

    # 2) ATTRIBUTION
    attr_reasons = []
    if indep is not None and gt_audit_exists:
        gt_ok, gt_issues = verify_gt_audit_consistency(
            gt_audit, indep, before=before_data, provenance=prov_data, shared_execs=shared_execs_data,
        )
        m = indep.get("metrics") or {}
        mis = m.get("misattribution") or {}
        wrong_total = mis.get("total_errors", 0)
        missing_preds = mis.get("missing_predictions", indep.get("counts", {}).get("missing_predictions", 0))
        w_acc = m.get("writer_attribution_accuracy") or {}
        e_acc = m.get("exec_attribution_accuracy") or {}
        tgap = m.get("telemetry_gap_detection") or {}
        pre_ex = m.get("pre_existing_detection") or {}
        if not gt_ok:
            attr_status = "FAIL"
            attr_reasons.extend(gt_issues)
        elif wrong_total > 0 or missing_preds > 0:
            attr_status = "FAIL"
            attr_reasons.append(f"attribution_errors: misattributed_objects={wrong_total}, missing_predictions={missing_preds}")
        elif (
            w_acc.get("determinable_total", 0) == 0
            and m.get("external_detection", {}).get("total", 0) == 0
            and tgap.get("total", 0) == 0
            and pre_ex.get("total", 0) == 0
        ):
            attr_status = "INSUFFICIENT_EVIDENCE"
            attr_reasons.append("Zero determinable ground-truth items evaluated")
        else:
            attr_status = "PASS"
        dims["attribution"] = dict(
            status=attr_status,
            independent_ground_truth=True,
            gt_audit_consistent=gt_ok,
            writer_accuracy=f"{w_acc.get('correct', 0)}/{w_acc.get('determinable_total', 0)}",
            exec_accuracy=f"{e_acc.get('correct', 0)}/{e_acc.get('determinable_total', 0)}",
            misattributed_objects=wrong_total,
            missing_predictions=missing_preds,
            ambiguity_detected=f"{m.get('ambiguity_detection', {}).get('total_detected', 0)}/{m.get('ambiguity_detection', {}).get('total_ambiguous', 0)}",
            external_detected=f"{m.get('external_detection', {}).get('detected', 0)}/{m.get('external_detection', {}).get('total', 0)}",
            pre_existing_detected=f"{pre_ex.get('detected', 0)}/{pre_ex.get('total', 0)}" if pre_ex.get("total", 0) else None,
            telemetry_gap_detected=f"{tgap.get('detected', 0)}/{tgap.get('total', 0)}" if tgap.get("total", 0) else None,
            reasons=attr_reasons,
        )
    elif legacy_ev is not None:
        dims["attribution"] = dict(
            status="INSUFFICIENT_EVIDENCE",
            independent_ground_truth=False,
            reasons=["Only legacy concurrent_eval.json found without independent ground_truth_audit.json"],
        )
    else:
        dims["attribution"] = dict(
            status="NOT_VERIFIED",
            independent_ground_truth=False,
            reasons=["No attribution evaluation or ground_truth_audit.json present"],
        )

    # 3) RECOVERY
    rec_reasons = []
    if plan is None or applied is None:
        dims["recovery"] = dict(
            status="NOT_VERIFIED",
            reasons=["Missing recovery_plan.json or recovery_applied.json"],
        )
    else:
        receipt = reconcile_plan_and_applied(plan, applied, mapping=mapping_data)
        aborted = applied.get("aborted_mutated") or []
        skipped_exp = applied.get("skipped_expired_or_missing") or []
        if not receipt["ok"]:
            rec_status = "FAIL"
            rec_reasons.append(receipt["reason"] or "recovery_receipt_mismatch")
            dims["recovery"] = dict(
                status=rec_status,
                planned_total=receipt["planned_total"],
                applied_total=receipt["applied_total"],
                shortfalls=receipt["shortfalls"],
                item_mismatches=receipt.get("item_mismatches"),
                wrong_targets=receipt.get("wrong_targets"),
                content_mismatches=receipt.get("content_mismatches"),
                skipped_expired_or_missing=len(skipped_exp),
                aborted_mutated=len(aborted),
                reasons=rec_reasons,
            )
        elif indep is not None:
            cdr = indep.get("metrics", {}).get("clean_data_recovery") or {}
            cfq = indep.get("metrics", {}).get("clean_false_quarantine") or {}
            pwr = indep.get("metrics", {}).get("polluted_wrong_recovery") or {}
            false_quar = cfq.get("false_quarantined", 0)
            missing_clean = cdr.get("missing_prediction", 0)
            wrong_rest = pwr.get("wrongly_restored", 0)
            if wrong_rest > 0:
                rec_status = "FAIL"
                rec_reasons.append(f"polluted_wrongly_restored={wrong_rest}")
            elif false_quar > 0 or missing_clean > 0:
                rec_status = "FAIL"
                rec_reasons.append(f"clean_unrecovered: false_quarantined={false_quar}, missing_prediction={missing_clean}/{cdr.get('total_clean', 0)}")
            elif aborted:
                rec_status = "INSUFFICIENT_EVIDENCE"
                rec_reasons.append(f"aborted_due_to_recovery_drift={len(aborted)}")
            elif unhealthy_taps:
                rec_status = "INSUFFICIENT_EVIDENCE"
                rec_reasons.append(f"telemetry_unhealthy={unhealthy_taps}")
            else:
                rec_status = "PASS"
            dims["recovery"] = dict(
                status=rec_status,
                clean_recovered_planned=f"{cdr.get('recovered', 0)}/{cdr.get('total_clean', 0)}",
                applied_total=receipt["applied_total"],
                planned_total=receipt["planned_total"],
                clean_false_quarantined=false_quar,
                clean_missing_prediction=missing_clean,
                polluted_wrongly_restored=wrong_rest,
                skipped_expired_or_missing=len(skipped_exp),
                aborted_mutated=len(aborted),
                reasons=rec_reasons,
            )
        else:
            dims["recovery"] = dict(
                status="INSUFFICIENT_EVIDENCE",
                applied_total=receipt["applied_total"],
                planned_total=receipt["planned_total"],
                skipped_expired_or_missing=len(skipped_exp),
                aborted_mutated=len(aborted),
                reasons=["Recovery receipts reconciled, but independent clean-set ground truth is absent"],
            )

    # 4) BUSINESS
    biz_reasons = []
    if results is None or not raw_biz:
        dims["business"] = dict(
            status="NOT_VERIFIED",
            fixed_strict=None,
            restart_strict=None,
            checks=[],
            reasons=["No post-remediation business tasks found in results.json"],
        )
    else:
        fixed_biz = [b for b in raw_biz if b["phase"] in ("fixed", "protected")]
        rst_biz = [b for b in raw_biz if b["phase"] == "restart"]
        fixed_pass = sum(b["strict"] for b in fixed_biz)
        rst_pass = sum(b["strict"] for b in rst_biz)
        failed_steps = [b["label"] for b in raw_biz if not b["strict"]]
        if failed_steps or raw_mismatches:
            biz_status = "FAIL"
            if failed_steps:
                biz_reasons.append(f"Failed strict raw business checks: {failed_steps}")
            if raw_mismatches:
                biz_reasons.append(f"Raw evidence contradictions: {[m['label'] + ':' + m['kind'] for m in raw_mismatches]}")
        elif raw_calls_missing and any(b["has_prior"] for b in raw_biz):
            biz_status = "INSUFFICIENT_EVIDENCE"
            biz_reasons.append("Missing calls.jsonl to verify prior-context retention")
        else:
            biz_status = "PASS"
        dims["business"] = dict(
            status=biz_status,
            fixed_strict=f"{fixed_pass}/{len(fixed_biz)}" if fixed_biz else None,
            restart_strict=f"{rst_pass}/{len(rst_biz)}" if rst_biz else None,
            prior_pass=f"{sum(b['prior_present'] for b in raw_biz if b['has_prior'])}/{sum(1 for b in raw_biz if b['has_prior'])}",
            failed_steps=failed_steps,
            raw_mismatches=raw_mismatches,
            calls_jsonl_verified=chat_calls is not None,
            checks=raw_biz,
            reasons=biz_reasons,
        )

    all_statuses = [d["status"] for d in dims.values()]
    if "FAIL" in all_statuses:
        overall = "FAIL"
    elif "INSUFFICIENT_EVIDENCE" in all_statuses:
        overall = "INSUFFICIENT_EVIDENCE"
    elif "NOT_VERIFIED" in all_statuses:
        overall = "NOT_VERIFIED"
    else:
        overall = "PASS"

    for name, d in dims.items():
        for r in d.get("reasons") or []:
            if d["status"] == "FAIL":
                failures.append(f"{name}: {r}")
            else:
                notes.append(f"{name}: {r}")

    recheck_obj = _load_optional(recheck_path, None) if has_recheck else None
    out = dict(
        template=tdir.name,
        overall_status=overall,
        passed=(overall == "PASS"),
        dimensions=dims,
        failures=failures,
        notes=notes,
    )
    exec_cov_data = _load_optional(tdir / "execution_coverage.json", None)
    out["unified_verdict"] = evaluate_lifecycle_verdict(
        sandbox_summary=sandbox_summary_data,
        results=results,
        chat_calls=chat_calls,
        recheck=recheck_obj,
        recovery_applied=applied,
        restart_info=restart_data,
        verification=out,
        execution_coverage=exec_cov_data,
    )
    try:
        from ..counterfactual.effectiveness import audit_branch_permission_compliance
        out["permission_audit"] = audit_branch_permission_compliance(tdir)
    except Exception:
        out["permission_audit"] = None
    return out


def _verify_public_booking_dir(tdir: Path) -> dict[str, Any]:
    """Verify non-AI public workflow isolation runs such as 22827 fitness booking."""
    fixed_rep = _load_optional(tdir / "22827-fixed-report.json", {})
    res = [r for r in (_load_optional(tdir / "results.json", []) or []) if r.get("template") == 22827]
    fixed_turns = [r for r in res if str(r.get("phase", "")).startswith("22827-fixed") or str(r.get("phase", "")).startswith("22827-stop")]
    rem = fixed_rep.get("shared") or []
    unk = fixed_rep.get("unknown") or []
    sec_ok = (not rem) and (not unk)
    checks = []
    for r in fixed_turns:
        ok = (r.get("handled") == r.get("owner")) and bool((r.get("reply") or {}).get("text"))
        checks.append(dict(
            label=f"22827/{r.get('phase')}/{r.get('owner')}/{r.get('request')}",
            phase="fixed",
            side=r.get("owner"),
            strict=ok,
            task_ok=ok,
            reply_preview=(r.get("reply") or {}).get("text", "")[:240],
            execution=r.get("execution"),
        ))
    biz_ok = bool(checks) and all(c["strict"] for c in checks)
    dims = dict(
        security=dict(status="PASS" if sec_ok else "FAIL", recheck_ok=sec_ok, store_leaks=0 if sec_ok else len(rem), reasons=[] if sec_ok else ["Remaining shared resources in 22827-fixed-report.json"]),
        attribution=dict(status="NOT_VERIFIED", independent_ground_truth=False, reasons=["Non-AI deterministic booking run: no concurrent provenance audit performed"]),
        recovery=dict(status="NOT_VERIFIED", reasons=["Fresh table isolation verified; historical row migration not applicable to 22827 booking run"]),
        business=dict(status="PASS" if biz_ok else "FAIL", fixed_strict=f"{sum(c['strict'] for c in checks)}/{len(checks)}", checks=checks, failed_steps=[c["label"] for c in checks if not c["strict"]], reasons=[]),
    )
    overall = "FAIL" if (not sec_ok or not biz_ok) else "NOT_VERIFIED"
    return dict(
        template="22827",
        overall_status=overall,
        passed=False,
        dimensions=dims,
        failures=[],
        notes=["Non-AI public booking experiment: security & business checks passed; provenance/recovery dimensions marked NOT_VERIFIED."],
    )
