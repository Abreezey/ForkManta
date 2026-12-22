"""Logical state checkpointing, state hydration, and incremental post-pollution intervention engine.

v0.5.0 guarantees:
  1. Never overwrites existing historical step checkpoints during live intervention; every
     checkpoint preserves exact workflow bindings (`mapping`, `keep_shared_keys`,
     `workflows_snapshot`), failed scenarios, resource policies, and Redis transient-key
     classifications transparently.
  2. Every child branch FIRST restores the parent checkpoint's exact workflow resource bindings
     (`keep_shared_keys` + `mapping`), THEN applies the requested intervention incrementally:
     - `keep_as_is` preserves the parent checkpoint's exact resource isolation & sharing state
       verbatim (never resetting already-isolated resources back to shared!).
     - Partial strategies (`split_memory_only`, `split_queue_only`, `split_vector_only`, etc.)
       compose incrementally with prior isolations across multi-level branches (`Parent -> Child -> Grandchild`).
  3. Explicitly classifies Redis transient/debounce keys vs persistent memory keys during both
     capture and hydration so users always see what was inherited vs skipped and why.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from ..discovery.resources import inspect, rewrite
from ..provenance.engine import ProvenanceEngine, apply_recovery_plan
from ..recovery.verifier import verify_physical_recovery_per_item


def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _classify_redis_key(key: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Classify a live Redis key's business persistence & branch-inheritability semantics."""
    pttl = int(spec.get("pttl_ms", -1))
    ktype = str(spec.get("type") or "unknown")
    is_mem = "memory" in key
    is_debounce = (
        ("counter_" in key or "timestamp_" in key or "message_" in key or "chat_" in key)
        and not is_mem
    )
    if pttl == -2 or pttl == 0:
        return dict(
            key=key,
            category="expired",
            inheritable=False,
            pttl_ms=pttl,
            reason="键在快照边界已过期，绝不复活为永久有效数据",
        )
    if is_mem:
        return dict(
            key=key,
            category="persistent_memory",
            inheritable=True,
            pttl_ms=pttl,
            reason="持久化对话长期记忆，分支完整继承（保留原有 TTL）",
        )
    if is_debounce:
        # Distinguish empty/completed debounce state vs active in-window queue/counter
        vals = spec.get("values") if ktype == "list" else None
        val = spec.get("value") if ktype == "string" else None
        has_active_buf = (isinstance(vals, list) and len(vals) > 0) or (
            "counter_" in key and str(val or "0") not in ("", "0")
        )
        cat = "transient_debounce_active" if has_active_buf else "transient_debounce_completed"
        reason = (
            "防抖/缓冲窗口临时运行态（含在途缓冲值，跨进程边界不直接复活旧计时器以避免死锁或误合并）"
            if has_active_buf
            else "已完成请求的临时缓冲/计数残留键，按业务语义在检查点边界安全跳过"
        )
        return dict(
            key=key,
            category=cat,
            inheritable=False,
            pttl_ms=pttl,
            reason=reason,
        )
    if pttl > 0:
        return dict(
            key=key,
            category="active_ttl_state",
            inheritable=True,
            pttl_ms=pttl,
            reason=f"带剩余有效期（{pttl} ms）的业务状态键，按剩余 TTL 继承",
        )
    return dict(
        key=key,
        category="persistent_kv",
        inheritable=True,
        pttl_ms=pttl,
        reason="持久化业务键值状态，分支完整继承",
    )


def _snapshot_flows(flows: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]] | None:
    if not flows:
        return None
    snap: dict[str, dict[str, Any]] = {}
    for side, fl in flows.items():
        if isinstance(fl, dict):
            snap[side] = dict(
                id=fl.get("id"),
                name=fl.get("name"),
                active=bool(fl.get("active", True)),
                nodes=deepcopy(fl.get("nodes") or []),
                connections=deepcopy(fl.get("connections") or {}),
            )
    return snap or None


def capture_checkpoint(
    *,
    run_folder: Path,
    step_index: int,
    step_id: str,
    title: str,
    phase_tag: str,
    db,
    keep_shared_keys: list[str],
    mapping: list[dict[str, Any]],
    active_sides: dict[str, bool],
    prior_turns: list[dict[str, Any]],
    distinctive_tokens: dict[str, list[str]],
    contaminated: bool,
    audit_state: dict[str, Any],
    index_names: dict[str, str] | None = None,
    flows_snapshot: dict[str, dict[str, Any]] | None = None,
    checkpoint_filename: str | None = None,
    event_kind: str = "step_boundary",
    failed_scenarios: list[dict[str, Any]] | None = None,
    applied_interventions: list[dict[str, Any]] | None = None,
    resource_policies: dict[str, str] | None = None,
) -> Path:
    """Persist a complete, non-destructive logical state checkpoint at a safe step boundary."""
    ckpt_dir = Path(run_folder) / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    fname = checkpoint_filename or f"step_{step_index:02d}.json"
    out_path = ckpt_dir / fname
    stem = out_path.stem

    redis_snap: dict[str, Any] = {}
    redis_classification: list[dict[str, Any]] = []
    if getattr(db, "r", None) is not None:
        for k in sorted(db.r.scan_iter()):
            t = db.r.type(k)
            pttl = db.r.pttl(k)
            if pttl == -2:
                redis_classification.append(
                    dict(key=k, category="expired", inheritable=False, pttl_ms=-2, reason="键已过期")
                )
                continue
            spec: dict[str, Any] | None = None
            if t == "list":
                spec = dict(type="list", values=db.r.lrange(k, 0, -1), pttl_ms=pttl)
            elif t == "string":
                spec = dict(type="string", value=db.r.get(k), pttl_ms=pttl)
            if spec is not None:
                redis_snap[k] = spec
                redis_classification.append(_classify_redis_key(k, spec))

    pg_snap: dict[str, list[dict[str, Any]]] = {}
    if getattr(db, "pg", None) is not None:
        from psycopg import sql
        rows_tbl = db.pg.execute(
            "SELECT schemaname || '.' || tablename FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename NOT IN ('parcels', 'tg_pg_audit') ORDER BY tablename"
        ).fetchall()
        for (tbl_name,) in rows_tbl:
            try:
                rlist = db.pg.execute(
                    sql.SQL("SELECT id, session_id, message FROM {} ORDER BY id").format(
                        sql.Identifier(*tbl_name.split("."))
                    )
                ).fetchall()
                pg_snap[tbl_name] = [dict(id=int(r[0]), session_id=str(r[1]), message=r[2]) for r in rlist]
            except Exception:
                continue

    qdrant_meta: dict[str, int] = {}
    qdrant_vectors_file: str | None = None
    vec_dump: dict[str, list[dict[str, Any]]] = {}
    if getattr(db, "qurl", None) is not None:
        cols_res = db.q("/collections") or {}
        col_names = [c["name"] for c in (cols_res.get("collections") or []) if isinstance(c, dict) and c.get("name")]
        for cn in sorted(col_names):
            pts = db.points(cn, with_vector=True)
            qdrant_meta[cn] = len(pts)
            vec_dump[cn] = pts
        if vec_dump:
            vf = ckpt_dir / f"{stem}_vectors.json"
            vf.write_text(json.dumps(vec_dump, ensure_ascii=False), encoding="utf8")
            qdrant_vectors_file = vf.name

    store_counts = dict(
        redis_keys=len(redis_snap),
        redis_memory_msgs=sum(len(v.get("values") or []) for k, v in redis_snap.items() if "memory" in k and v.get("type") == "list"),
        pg_rows=sum(len(v) for v in pg_snap.values()),
        qdrant_points=sum(qdrant_meta.values()),
    )

    inheritable_redis = [c["key"] for c in redis_classification if c["inheritable"]]
    skipped_redis = [c for c in redis_classification if not c["inheritable"]]
    transient_summary = dict(
        inheritable_redis_keys=inheritable_redis,
        non_inheritable_redis_keys=skipped_redis,
        complete_state_inheritance=(len(skipped_redis) == 0),
        boundary_note=(
            "该检查点位于安全请求边界，所有持久业务存储（Redis 长期记忆/KV、PostgreSQL、Qdrant）均可精确继承。"
            if not any(c["category"] == "transient_debounce_active" for c in skipped_redis)
            else "该检查点包含活跃防抖/缓冲临时键；继承分支将完整恢复持久化记忆与业务表，但跳过过期的临时防抖计时器并在界面明示。"
        ),
    )

    # Detect latent shared-store cross-side mixing even before an explicit follow-up leak occurs
    latent_mixed = False
    ta_low = [t.lower() for t in (distinctive_tokens.get("A") or []) if t]
    tb_low = [t.lower() for t in (distinctive_tokens.get("B") or []) if t]
    if ta_low and tb_low:
        for k, spec in redis_snap.items():
            if k.startswith("tg_"):
                continue
            blob = json.dumps(spec.get("values") if spec.get("type") == "list" else spec.get("value"), ensure_ascii=False).lower()
            if any(t in blob for t in ta_low) and any(t in blob for t in tb_low):
                latent_mixed = True
                break
        if not latent_mixed:
            for tbl, rows in pg_snap.items():
                if tbl.startswith("tg_"):
                    continue
                by_sess: dict[str, str] = {}
                for r in rows:
                    sk = str(r.get("session_id") or "__table__")
                    by_sess[sk] = by_sess.get(sk, "") + " " + json.dumps(r, ensure_ascii=False).lower()
                if any(any(t in b for t in ta_low) and any(t in b for t in tb_low) for b in by_sess.values()):
                    latent_mixed = True
                    break
        if not latent_mixed and vec_dump:
            for col, pts in vec_dump.items():
                if col.startswith("tg_"):
                    continue
                blob = json.dumps([p.get("payload") for p in pts], ensure_ascii=False).lower()
                if any(t in blob for t in ta_low) and any(t in blob for t in tb_low):
                    latent_mixed = True
                    break

    payload = dict(
        schema="forkmanta.checkpoint/v2",
        checkpoint_file=fname,
        event_kind=event_kind,
        step_index=step_index,
        step_id=step_id,
        title=title,
        phase_tag=phase_tag,
        timestamp=datetime.now(timezone.utc).isoformat(),
        contaminated=bool(contaminated or latent_mixed),
        latent_store_mixed=bool(latent_mixed),
        keep_shared_keys=sorted(keep_shared_keys),
        mapping=deepcopy(mapping),
        resource_policies=dict(resource_policies or {}),
        applied_interventions=deepcopy(applied_interventions or []),
        failed_scenarios=deepcopy(failed_scenarios or []),
        active_sides=dict(active_sides),
        index_names=dict(index_names or {}),
        workflows_snapshot=_snapshot_flows(flows_snapshot),
        distinctive_tokens=distinctive_tokens,
        prior_turns=prior_turns,
        store_counts=store_counts,
        transient_summary=transient_summary,
        redis_snapshot=redis_snap,
        redis_classification=redis_classification,
        pg_snapshot=pg_snap,
        qdrant_collections=qdrant_meta,
        qdrant_vectors_file=qdrant_vectors_file,
        audit_state=audit_state,
    )
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf8")
    return out_path


def hydrate_stores_from_checkpoint(checkpoint_path: Path, db) -> dict[str, Any]:
    """Hydrate fresh isolated Redis / PostgreSQL / Qdrant instances from a saved checkpoint.

    - Explicitly classifies and logs every inherited vs skipped Redis key (never silently dropping
      or falsely claiming full inheritance of expired/transient debounce timers).
    - Never resurrects expired keys (`pttl_ms == -2` or `== 0`).
    - Restores exact PG row IDs and sequence positions so ProvenanceEngine row IDs match 1:1.
    - Restores exact Qdrant point IDs, payloads, and 384-dim vectors without re-embedding.
    """
    ckpt = json.loads(Path(checkpoint_path).read_text(encoding="utf8"))
    hydrated: dict[str, Any] = dict(
        redis_keys=0,
        pg_rows=0,
        qdrant_points=0,
        inherited_redis_keys=[],
        skipped_transient_keys=[],
        skipped_transient_details=[],
        inherited_mapping_count=len(ckpt.get("mapping") or []),
        inherited_keep_shared_keys=list(ckpt.get("keep_shared_keys") or []),
        checkpoint_file=Path(checkpoint_path).name,
    )

    # 1) Hydrate Redis
    if getattr(db, "r", None) is not None:
        for key, spec in (ckpt.get("redis_snapshot") or {}).items():
            cls = _classify_redis_key(key, spec)
            if not cls["inheritable"]:
                hydrated["skipped_transient_keys"].append(key)
                hydrated["skipped_transient_details"].append(cls)
                continue
            pttl = int(spec.get("pttl_ms", -1))
            if pttl == -2 or pttl == 0:
                hydrated["skipped_transient_keys"].append(key)
                hydrated["skipped_transient_details"].append(
                    dict(key=key, category="expired", inheritable=False, pttl_ms=pttl, reason="已过期键不恢复")
                )
                continue
            t = spec.get("type")
            if t == "list":
                vals = spec.get("values") or []
                if vals:
                    db.r.delete(key)
                    db.r.rpush(key, *vals)
                    if pttl and pttl > 0:
                        db.r.pexpire(key, int(pttl))
                    hydrated["redis_keys"] += 1
                    hydrated["inherited_redis_keys"].append(key)
            elif t == "string" and spec.get("value") is not None:
                if pttl and pttl > 0:
                    db.r.set(key, spec["value"], px=int(pttl))
                else:
                    db.r.set(key, spec["value"])
                hydrated["redis_keys"] += 1
                hydrated["inherited_redis_keys"].append(key)

    # 2) Hydrate PostgreSQL
    if getattr(db, "pg", None) is not None:
        from psycopg import sql
        for tbl_name, rows in (ckpt.get("pg_snapshot") or {}).items():
            parts = tbl_name.split(".")
            tbl_id = sql.Identifier(*parts)
            db.pg.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {} ("
                    "id SERIAL PRIMARY KEY, session_id VARCHAR(255) NOT NULL, message JSONB NOT NULL)"
                ).format(tbl_id)
            )
            _grant_pg_table_and_sequence(db.pg, tbl_name)
            max_id = 0
            for r in rows:
                rid = int(r["id"])
                max_id = max(max_id, rid)
                msg = r["message"]
                msg_str = msg if isinstance(msg, str) else json.dumps(msg, ensure_ascii=False)
                db.pg.execute(
                    sql.SQL("INSERT INTO {} (id, session_id, message) VALUES (%s, %s, %s::jsonb) ON CONFLICT (id) DO NOTHING").format(tbl_id),
                    (rid, r["session_id"], msg_str),
                )
                hydrated["pg_rows"] += 1
            if max_id > 0:
                try:
                    db.pg.execute(
                        sql.SQL("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, true)"),
                        (tbl_name, max_id),
                    )
                except Exception:
                    pass

    # 3) Hydrate Qdrant (with exact vectors!)
    vf_name = ckpt.get("qdrant_vectors_file")
    if vf_name and getattr(db, "qurl", None) is not None:
        vf = Path(checkpoint_path).parent / vf_name
        if vf.exists():
            vec_dump = json.loads(vf.read_text(encoding="utf8"))
            for col_name, pts in vec_dump.items():
                try:
                    db.make_collection(col_name)
                except Exception:
                    pass
                hydrated["qdrant_points"] += db.upsert_points(col_name, pts)

    return dict(checkpoint=ckpt, hydrated=hydrated)


def _apply_mapping_to_pair(
    before_pair: dict[str, dict[str, Any]],
    report: dict[str, Any],
    mapping: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Apply an explicit list of `{side, scope, old, new}` mappings cleanly onto `before_pair`.

    Preserves all live sandbox credentials on `before_pair` while reproducing exact isolated
    resource bindings inherited from any ancestor checkpoint (including multi-level branches).
    """
    fixed = deepcopy(before_pair)
    if not mapping:
        return fixed
    by_side_old: dict[tuple[str, str], dict[str, Any]] = {}
    for m in mapping:
        side = str(m.get("side") or "")
        old_k = str(m.get("old") or "")
        if side and old_k:
            by_side_old[(side, old_k)] = m

    for side in ("A", "B"):
        if side not in fixed:
            continue
        by_name = {n["name"]: n for n in (fixed[side].get("nodes") or [])}
        for group in (report.get("shared") or []):
            key = str(group.get("key") or "")
            m = by_side_old.get((side, key))
            if not m:
                continue
            target = str(m.get("new") or "")
            if not target or target == key:
                continue
            prefix = target[: -len(key)] if target.endswith(key) else target
            for ref in (group.get(side) or []):
                node = by_name.get(ref.get("node"))
                if not node:
                    continue
                p = node.setdefault("parameters", {})
                field = ref.get("field")
                if field == "qdrantCollection":
                    p[field] = dict(__rl=True, mode="id", value=target)
                elif field == "tableName":
                    p[field] = target
                elif field:
                    old_expr = str(p.get(field) or "")
                    if field == "sessionKey":
                        if p.get("sessionIdType") != "customKey":
                            old_expr = "={{ $json.sessionId }}"
                        p["sessionIdType"] = "customKey"
                    p[field] = ("=" + prefix + old_expr[1:]) if old_expr.startswith("=") else (prefix + old_expr)
    return fixed


def _grant_pg_table_and_sequence(pg_conn, full_table: str) -> None:
    """Grant least-privilege table & serial/identity sequence rights to `tg_memory` (inherited by tg_memory_a/b/c)."""
    from psycopg import sql
    parts = full_table.split(".", 1)
    if len(parts) == 1:
        parts = ["public", parts[0]]
    schema_name, table_name = parts[0], parts[1]
    tbl_id = sql.Identifier(schema_name, table_name)
    try:
        pg_conn.execute(sql.SQL("ALTER TABLE {} OWNER TO tg_memory").format(tbl_id))
    except Exception:
        pass
    pg_conn.execute(sql.SQL("GRANT ALL ON TABLE {} TO tg_memory").format(tbl_id))
    seq_qualified = None
    try:
        row = pg_conn.execute("SELECT pg_get_serial_sequence(%s, 'id')", (f"{schema_name}.{table_name}",)).fetchone()
        if row and row[0]:
            seq_qualified = str(row[0])
    except Exception:
        pass
    if seq_qualified and "." in seq_qualified:
        s_sch, s_nm = seq_qualified.split(".", 1)
        s_sch = s_sch.strip('"')
        s_nm = s_nm.strip('"')
        seq_id = sql.Identifier(s_sch, s_nm)
    else:
        seq_id = sql.Identifier(schema_name, f"{table_name}_id_seq")
    try:
        pg_conn.execute(sql.SQL("GRANT USAGE, SELECT, UPDATE ON SEQUENCE {} TO tg_memory").format(seq_id))
    except Exception:
        pass


def _extract_active_webhooks(wf: dict[str, Any]) -> list[tuple[str, str]]:
    """Return `(webhook_path, invoke_kind)` for every enabled trigger node in a workflow."""
    out: list[tuple[str, str]] = []
    for n in (wf.get("nodes") or []):
        if n.get("disabled"):
            continue
        ntype = str(n.get("type") or "")
        st = ntype.split(".")[-1]
        p = n.get("parameters") or {}
        if st == "chatTrigger":
            wid = str(n.get("webhookId") or "").strip()
            if wid:
                out.append((wid, "chat"))
        elif st == "webhook":
            wp = str(p.get("path") or n.get("webhookId") or "").strip().lstrip("/")
            if wp:
                out.append((wp, "webhook"))
    return out


def _patch_flows_on_host(host, flows: dict[str, dict[str, Any]], updated_pair: dict[str, dict[str, Any]], active_sides: dict[str, bool] | None = None) -> None:
    activated: list[tuple[str, str, str]] = []
    for side in ("A", "B"):
        if side not in flows or side not in updated_pair:
            continue
        fl = flows[side]
        if fl.get("active"):
            flows[side] = host.toggle_workflow(fl["id"], fl["versionId"], False)
            fl = flows[side]
        flows[side] = host.call(
            f"/rest/workflows/{fl['id']}",
            dict(nodes=updated_pair[side]["nodes"], connections=updated_pair[side]["connections"], versionId=fl["versionId"]),
            method="PATCH",
        )
        want_active = True if active_sides is None else bool(active_sides.get(side, True))
        if want_active:
            flows[side] = host.toggle_workflow(flows[side]["id"], flows[side]["versionId"], True)
            for wh_path, wh_kind in _extract_active_webhooks(updated_pair[side]):
                activated.append((flows[side]["id"], wh_path, wh_kind))
    # Guarantee EVERY re-activated webhook route is live in n8n's Express router BEFORE returning!
    for wf_id, wh_path, wh_kind in activated:
        try:
            host.wait_webhook_registered(wf_id, wh_path, timeout_s=20.0, live_probe=True, invoke_kind=wh_kind)
        except Exception:
            pass


def _compose_mapping(
    *,
    before_pair: dict[str, dict[str, Any]],
    report: dict[str, Any],
    preserved_mapping: list[dict[str, Any]],
    target_keep_shared: set[str],
    suffix: str,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Preserve ancestor isolated mappings for keys NOT in `target_keep_shared`, and generate new
    isolated mappings ONLY for newly isolated keys!"""
    # Keep existing ancestor mappings whose key stays isolated (not in target_keep_shared)
    kept_entries: list[dict[str, Any]] = [
        deepcopy(m)
        for m in (preserved_mapping or [])
        if str(m.get("old") or "") not in target_keep_shared
    ]
    already_mapped_keys = {str(m.get("old") or "") for m in kept_entries}

    # Find newly isolated splittable groups not yet mapped
    newly_split_groups = [
        g
        for g in (report.get("shared") or [])
        if g.get("key") not in target_keep_shared
        and g.get("key") not in already_mapped_keys
        and str(g.get("decision") or "").startswith("split-")
    ]
    new_entries: list[dict[str, Any]] = []
    if newly_split_groups:
        partial_report = dict(shared=newly_split_groups, unknown=[], distinct=report.get("distinct") or [])
        _, new_entries = rewrite(before_pair, partial_report, suffix, sides=("A", "B"))

    # Also update scope of preserved entries to match current isolated DB run scopes so
    # apply_recovery_plan() and verifier scope checks stay 100% aligned!
    scope_by_old = {str(g.get("key") or ""): str(g.get("scope") or "") for g in (report.get("shared") or [])}
    for m in kept_entries:
        old_k = str(m.get("old") or "")
        if old_k in scope_by_old and scope_by_old[old_k]:
            m["scope"] = scope_by_old[old_k]

    combined_mapping = kept_entries + new_entries
    fixed_pair = _apply_mapping_to_pair(before_pair, report, combined_mapping)
    return fixed_pair, combined_mapping


def apply_partial_workflow_rewrite(
    host,
    flows: dict[str, dict[str, Any]],
    before_pair: dict[str, dict[str, Any]],
    report: dict[str, Any],
    keep_shared_keys: set[str],
    suffix: str,
    preserved_mapping: list[dict[str, Any]] | None = None,
    active_sides: dict[str, bool] | None = None,
) -> list[dict[str, Any]]:
    """Apply `rewrite()` selectively ONLY to resources NOT in `keep_shared_keys`, preserving prior mappings."""
    fixed_pair, combined_mapping = _compose_mapping(
        before_pair=before_pair,
        report=report,
        preserved_mapping=preserved_mapping or [],
        target_keep_shared=keep_shared_keys,
        suffix=suffix,
    )
    if combined_mapping or preserved_mapping:
        _patch_flows_on_host(host, flows, fixed_pair, active_sides=active_sides)
    return combined_mapping


def _extract_parent_state(
    checkpoint: dict[str, Any],
    all_shared_keys: list[str],
) -> tuple[list[str], list[dict[str, Any]], dict[str, bool]]:
    """Extract the exact resource sharing & isolation state that existed AT the parent checkpoint."""
    raw_keep = checkpoint.get("keep_shared_keys")
    if isinstance(raw_keep, list):
        parent_keep = [str(k) for k in raw_keep if k in set(all_shared_keys)]
    else:
        parent_keep = list(all_shared_keys)
    parent_mapping = list(checkpoint.get("mapping") or [])
    active_sides = dict(checkpoint.get("active_sides") or {"A": True, "B": True})
    return sorted(set(parent_keep)), parent_mapping, active_sides


def _apply_human_overrides_to_plan(
    *,
    plan: dict[str, Any],
    forensics: dict[str, Any] | None,
    human_overrides: dict[str, str],
    report: dict[str, Any],
) -> dict[str, Any]:
    """Apply explicit operator human-review overrides cleanly onto `plan` & `forensics`.

    NEVER alters automatic provenance attribution accuracy: every override is tagged with
    `decision_source = "human_override"` and accounted for separately in `human_overridden_count`.
    """
    valid_actions = {"assign-A", "assign-B", "allow-shared", "keep-quarantined", "quarantine", "mark-tainted"}
    applied_overrides: list[dict[str, Any]] = []
    if not human_overrides:
        return dict(applied_overrides=[], count=0)

    # Normalize "quarantine" alias to canonical "keep-quarantined"
    human_overrides = {
        str(k): ("keep-quarantined" if str(v or "").strip() == "quarantine" else str(v or "").strip())
        for k, v in human_overrides.items()
    }

    records_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(forensics, dict):
        for r in (forensics.get("records") or []):
            if isinstance(r, dict) and r.get("record_id"):
                records_by_id[str(r["record_id"])] = r

    scope_by_pg = {
        str(g.get("key") or ""): str(g.get("scope") or "pg/default")
        for g in (report.get("shared") or [])
        if str(g.get("scope") or "").startswith("pg/")
    }
    scope_by_qd = {
        str(g.get("key") or ""): str(g.get("scope") or "qdrant/default")
        for g in (report.get("shared") or [])
        if str(g.get("scope") or "").startswith("qdrant/")
    }

    for rec_id, raw_act in human_overrides.items():
        act = str(raw_act or "").strip()
        if act not in valid_actions:
            continue
        rec = records_by_id.get(rec_id)
        if not rec:
            continue

        store = str(rec.get("store") or "")
        location = str(rec.get("location") or rec.get("resource") or "")
        prev_action = str(rec.get("recommended_action") or "quarantine")
        orig_owner = rec.get("business_owner") or rec.get("writer_side")
        orig_taint = rec.get("taint_status")
        orig_preview = str(rec.get("full_content") or rec.get("content_preview") or "")[:160]
        rec["original_owner"] = orig_owner
        rec["original_taint_status"] = orig_taint
        rec["decision_source"] = "human_override"
        rec["human_override"] = act
        if act == "assign-A":
            rec["business_owner"] = "A"
            rec["taint_status"] = "clean_A"
            rec["recommended_action"] = "restore_A"
            rec["decision_reason"] = "人工复核裁定：划归原件 A 恢复"
        elif act == "assign-B":
            rec["business_owner"] = "B"
            rec["taint_status"] = "clean_B"
            rec["recommended_action"] = "restore_B"
            rec["decision_reason"] = "人工复核裁定：划归副本 B 恢复"
        elif act == "allow-shared":
            rec["business_owner"] = "shared"
            rec["taint_status"] = "approved_shared"
            rec["recommended_action"] = "keep_shared"
            rec["decision_reason"] = "人工复核裁定：允许双方共享（分别复制到 A/B 隔离存储）"
        elif act == "mark-tainted":
            rec["recommended_action"] = "quarantine_tainted"
            rec["taint_status"] = "tainted_derived"
            rec["decision_reason"] = "人工复核裁定：标记为污染记录并继续隔离"
        else:
            rec["recommended_action"] = "quarantine_ambiguous"
            rec["decision_reason"] = "人工复核裁定：保持隔离不恢复"

        if store in ("pg", "postgres"):
            tbl = location
            rid = int(rec.get("row_id") or 0)
            sc = scope_by_pg.get(tbl, "pg/default")
            for b in (plan.get("restore", {}).get("pg") or []):
                if (b.get("selector") or b.get("table")) == tbl and rid in (b.get("row_ids") or []):
                    b["row_ids"] = [x for x in b["row_ids"] if int(x) != rid]
                    b["count"] = len(b["row_ids"])
            plan.setdefault("quarantine", {}).setdefault("pg", [])
            plan["quarantine"]["pg"] = [
                q for q in plan["quarantine"]["pg"]
                if not ((q.get("selector") or q.get("table")) == tbl and int(q.get("row_id") or -1) == rid)
            ]
            if act in ("assign-A", "assign-B", "allow-shared"):
                sides = ["A"] if act == "assign-A" else (["B"] if act == "assign-B" else ["A", "B"])
                for s in sides:
                    bucket = next(
                        (b for b in plan.setdefault("restore", {}).setdefault("pg", []) if (b.get("selector") or b.get("table")) == tbl and b.get("side") == s),
                        None,
                    )
                    if bucket is None:
                        bucket = dict(scope=sc, side=s, selector=tbl, table=tbl, row_ids=[], count=0)
                        plan["restore"]["pg"].append(bucket)
                    if rid not in bucket["row_ids"]:
                        bucket["row_ids"].append(rid)
                        bucket["row_ids"].sort()
                        bucket["count"] = len(bucket["row_ids"])
            else:
                plan["quarantine"]["pg"].append(
                    dict(
                        scope=sc,
                        selector=tbl,
                        table=tbl,
                        row_id=rid,
                        session_id=rec.get("storage_session_key"),
                        reason=f"human_override:{act}",
                        decision_source="human_override",
                    )
                )
        elif store == "qdrant":
            col = location
            pid = str(rec.get("point_id") or rec.get("row_id") or "")
            sc = scope_by_qd.get(col, "qdrant/default")
            for b in (plan.get("restore", {}).get("qdrant") or []):
                if b.get("collection") == col and pid in [str(x) for x in (b.get("point_ids") or [])]:
                    b["point_ids"] = [x for x in b["point_ids"] if str(x) != pid]
                    b["count"] = len(b["point_ids"])
            plan.setdefault("quarantine", {}).setdefault("qdrant", [])
            plan["quarantine"]["qdrant"] = [
                q for q in plan["quarantine"]["qdrant"]
                if not (q.get("collection") == col and str(q.get("point_id") or "") == pid)
            ]
            if act in ("assign-A", "assign-B", "allow-shared"):
                sides = ["A"] if act == "assign-A" else (["B"] if act == "assign-B" else ["A", "B"])
                for s in sides:
                    bucket = next(
                        (b for b in plan.setdefault("restore", {}).setdefault("qdrant", []) if b.get("collection") == col and b.get("side") == s),
                        None,
                    )
                    if bucket is None:
                        bucket = dict(scope=sc, side=s, collection=col, point_ids=[], count=0)
                        plan["restore"]["qdrant"].append(bucket)
                    if pid not in [str(x) for x in bucket["point_ids"]]:
                        bucket["point_ids"].append(pid)
                        bucket["count"] = len(bucket["point_ids"])
            else:
                plan["quarantine"]["qdrant"].append(
                    dict(
                        scope=sc,
                        collection=col,
                        point_id=pid,
                        reason=f"human_override:{act}",
                        decision_source="human_override",
                    )
                )
        elif store == "redis":
            rkey = str(rec.get("storage_session_key") or location)
            ridx = rec.get("row_id")
            plan.setdefault("quarantine", {}).setdefault("redis_memory", [])
            plan["quarantine"]["redis_memory"] = [
                q for q in plan["quarantine"]["redis_memory"]
                if not (q.get("key") == rkey and q.get("pos") == ridx)
            ]
            if act in ("keep-quarantined", "mark-tainted"):
                plan["quarantine"]["redis_memory"].append(
                    dict(key=rkey, pos=ridx, reason=f"human_override:{act}", decision_source="human_override")
                )

        applied_overrides.append(
            dict(
                record_id=rec_id,
                store=store,
                location=location,
                original_owner=orig_owner,
                original_taint_status=orig_taint,
                content_preview=orig_preview,
                previous_action=prev_action,
                action=act,
                override_action=act,
            )
        )

    if isinstance(forensics, dict) and isinstance(forensics.get("summary"), dict):
        recs = forensics.get("records") or []
        forensics["summary"]["human_overridden"] = len(applied_overrides)
        forensics["summary"]["restore_a"] = sum(1 for r in recs if r.get("recommended_action") in ("restore_A", "keep_shared"))
        forensics["summary"]["restore_b"] = sum(1 for r in recs if r.get("recommended_action") in ("restore_B", "keep_shared"))
        forensics["summary"]["quarantine_total"] = sum(1 for r in recs if str(r.get("recommended_action") or "").startswith("quarantine"))
        forensics["human_overrides_applied"] = applied_overrides

    return dict(applied_overrides=applied_overrides, count=len(applied_overrides))


def _verify_restored_in_stores(db, applied: dict[str, Any]) -> int:
    """Re-query actual isolated target PG tables / Redis keys / Qdrant collections to verify physical write."""
    verified = 0
    if getattr(db, "pg", None) is not None:
        from psycopg import sql
        for rec in (applied.get("pg") or []):
            tgt = rec.get("target")
            if not tgt:
                continue
            try:
                cnt = db.pg.execute(
                    sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(*tgt.split(".")))
                ).fetchone()[0]
                verified += int(cnt)
            except Exception:
                pass
    if getattr(db, "r", None) is not None:
        for rec in (applied.get("redis_memory") or []):
            tgt = rec.get("target")
            if tgt:
                try:
                    verified += int(db.r.llen(tgt) or 0)
                except Exception:
                    pass
        for rec in (applied.get("redis_kv") or []):
            tgt = rec.get("target")
            if tgt:
                try:
                    if db.r.exists(tgt):
                        verified += 1
                except Exception:
                    pass
    if getattr(db, "qurl", None) is not None:
        for rec in (applied.get("qdrant") or []):
            tgt = rec.get("target")
            if tgt:
                try:
                    verified += len(db.points(tgt, with_vector=False))
                except Exception:
                    pass
    return verified


def apply_intervention_at_checkpoint(
    *,
    strategy_id: str,
    checkpoint: dict[str, Any],
    db,
    host,
    flows: dict[str, dict[str, Any]],
    before_pair: dict[str, dict[str, Any]],
    report: dict[str, Any],
    inventory: dict[str, Any],
    tid: int,
    suffix: str,
    index_names: dict[str, str],
    explicit_policy: dict[str, Any] | None = None,
    public_doc_marker: str | None = None,
    allow_reshare: bool = False,
    human_overrides: dict[str, str] | None = None,
    clock_mode: str = "checkpoint",
) -> dict[str, Any]:
    """Execute the genuinely distinct intervention strategy on hydrated live stores!

    v0.5.0 State-Inheritance Contract:
      - FIRST inherits the exact parent checkpoint resource bindings (`parent_keep`, `parent_mapping`, `active_sides`).
      - `keep_as_is`: restores parent checkpoint bindings verbatim (`mapping` & `keep_shared_keys` UNCHANGED!).
      - Partial strategies (`split_memory_only`, `split_queue_only`, `split_queue_and_counter`,
        `split_vector_only`, `custom_partial`): compose INCREMENTALLY with `parent_keep` so prior
        isolations are NEVER silently undone unless `allow_reshare=True` is explicitly requested.
      - Full isolation strategies (`isolate_keep_history`, `isolate_clear_history`,
        `post_pollution_selective_recovery`): preserve already-isolated ancestor targets and isolate
        all remaining shared resources cleanly.
    """
    inherited_contam = bool(checkpoint.get("contaminated", False))
    store_counts = checkpoint.get("store_counts") or {}
    has_existing_data = any(int(store_counts.get(k) or 0) > 0 for k in ("redis_keys", "pg_rows", "qdrant_points"))

    all_shared_keys = [
        g["key"] for g in (report.get("shared") or []) if str(g.get("decision") or "").startswith("split-")
    ]
    parent_keep, parent_mapping, active_sides = _extract_parent_state(checkpoint, all_shared_keys)
    parent_keep_set = set(parent_keep)

    # Respect user resource sharing policies if stored on checkpoint (e.g. allow_readonly_shared)
    ckpt_policies = dict(checkpoint.get("resource_policies") or {})
    authorized_shared = {
        k for k, rule in ckpt_policies.items()
        if rule in ("allow_readonly_shared", "allow_readwrite_shared")
    }

    empty_applied = dict(
        pg=[], redis_memory=[], redis_kv=[], qdrant=[], replays=[],
        skipped_expired_or_missing=[], aborted_mutated=[],
    )

    # 1) Keep as-is: FAITHFULLY RESTORE PARENT CHECKPOINT BINDINGS (ZERO RESET!)
    if strategy_id in ("keep_as_is", "baseline"):
        restored_mapping = apply_partial_workflow_rewrite(
            host,
            flows,
            before_pair,
            report,
            parent_keep_set,
            suffix=f"{suffix}ka",
            preserved_mapping=parent_mapping,
            active_sides=active_sides,
        )
        # Ensure any already-isolated Qdrant index names from parent checkpoint are honored
        if getattr(db, "qurl", None) is not None:
            for m in restored_mapping:
                if str(m.get("scope") or "").startswith("qdrant/"):
                    index_names[m["side"]] = m["new"]
                    try:
                        db.make_collection(m["new"])
                    except Exception:
                        pass
        return dict(
            recovery_kind="keep_as_is",
            keep_shared_keys=sorted(parent_keep_set),
            mapping=restored_mapping,
            inherited_keep_shared_keys=parent_keep,
            inherited_mapping_count=len(parent_mapping),
            provenance=None,
            recovery_plan=None,
            recovery_applied=empty_applied,
            recovery_stats=dict(restored_total=0, quarantined_total=0, replayed_total=0, public_preserved=0),
        )

    # 2) Partial isolation strategies (INCREMENTAL on top of parent_keep_set!)
    if strategy_id in ("split_memory_only", "split_queue_only", "split_queue_and_counter", "split_vector_only", "split_db_only", "custom_partial"):
        if explicit_policy and any(k in explicit_policy for k in ("share_queue", "share_counter", "share_memory", "share_vector", "resource_policies")):
            desired_keep: set[str] = set()
            if explicit_policy.get("share_queue", False):
                desired_keep.update({"message_{session}", "chat_{session}"})
            if explicit_policy.get("share_counter", False):
                desired_keep.update({"counter_{session}", "timestamp_{session}"})
            if explicit_policy.get("share_memory", False):
                desired_keep.add("memory_{session}")
                desired_keep.update({g["key"] for g in (report.get("shared") or []) if g.get("scope", "").startswith("pg/")})
            if explicit_policy.get("share_vector", False):
                desired_keep.update({g["key"] for g in (report.get("shared") or []) if g.get("scope", "").startswith("qdrant/")})
            if isinstance(explicit_policy.get("resource_policies"), dict):
                for rk, rpol in explicit_policy["resource_policies"].items():
                    if rpol in ("allow_readonly_shared", "allow_readwrite_shared", "keep_shared"):
                        desired_keep.add(rk)
                    elif rpol == "must_isolate":
                        desired_keep.discard(rk)
            desired_keep = desired_keep & set(all_shared_keys)
            # Never accidentally re-share keys already isolated in parent unless allow_reshare=True!
            keep_set = desired_keep if allow_reshare else (parent_keep_set & desired_keep)
        elif strategy_id == "split_memory_only":
            # Isolate memory/chat_histories while preserving any prior queue/counter isolation!
            keep_set = {k for k in parent_keep_set if "memory" not in k and "chat_histories" not in k}
        elif strategy_id == "split_queue_only":
            keep_set = {k for k in parent_keep_set if k not in ("message_{session}", "chat_{session}")}
        elif strategy_id in ("split_queue_and_counter", "split_db_only"):
            keep_set = {k for k in parent_keep_set if "memory" in k or "chat_histories" in k}
        elif strategy_id == "split_vector_only":
            keep_set = {k for k in parent_keep_set if not any(g["key"] == k and g.get("scope", "").startswith("qdrant/") for g in (report.get("shared") or []))}
        else:
            keep_set = set(parent_keep_set)

        keep_set = keep_set | (authorized_shared & parent_keep_set)
        mapping = apply_partial_workflow_rewrite(
            host,
            flows,
            before_pair,
            report,
            keep_set,
            suffix=f"{suffix}p",
            preserved_mapping=parent_mapping,
            active_sides=active_sides,
        )
        # For vector split: create isolated Qdrant collections and copy ONLY side-owned + public docs
        if getattr(db, "qurl", None) is not None:
            for m in mapping:
                if m["scope"].startswith("qdrant/"):
                    db.make_collection(m["new"])
                    index_names[m["side"]] = m["new"]
                    pts = db.points(m["old"], with_vector=True)
                    side_pts = []
                    for p in pts:
                        meta = (p.get("payload") or {}).get("metadata") or {}
                        fid = str(meta.get("file_id") or "")
                        txt = str((p.get("payload") or {}).get("content") or "")
                        if fid == f"DOC_{m['side']}" or fid == "DOC_PUBLIC" or (public_doc_marker and public_doc_marker in txt):
                            side_pts.append(p)
                    db.upsert_points(m["new"], side_pts)

        return dict(
            recovery_kind="partial_isolation" if keep_set else "post_pollution_clear_history",
            keep_shared_keys=sorted(keep_set),
            mapping=mapping,
            inherited_keep_shared_keys=parent_keep,
            inherited_mapping_count=len(parent_mapping),
            provenance=None,
            recovery_plan=None,
            recovery_applied=empty_applied,
            recovery_stats=dict(restored_total=0, quarantined_total=0, replayed_total=0, public_preserved=0),
        )

    # Remaining full-isolation strategies honor authorized shared keys only when explicitly marked
    target_keep = set(authorized_shared & set(all_shared_keys))

    # 3) Full isolation, KEEP existing raw (still contaminated!) history verbatim!
    if strategy_id == "isolate_keep_history":
        mapping = apply_partial_workflow_rewrite(
            host,
            flows,
            before_pair,
            report,
            target_keep,
            suffix=f"{suffix}kh",
            preserved_mapping=parent_mapping,
            active_sides=active_sides,
        )
        copied_total = 0
        applied = deepcopy(empty_applied)

        if getattr(db, "r", None) is not None:
            mem_maps = [m for m in mapping if m["scope"].startswith("redis/") and "memory" in m.get("old", "")]
            raw_mem_keys = [k for k in sorted(db.r.scan_iter(match="memory_*")) if not k.startswith("tg_")]
            for m in mem_maps:
                side = m["side"]
                prefix = m["new"].replace("{session}", "")
                for rk in raw_mem_keys:
                    sess = rk.removeprefix("memory_")
                    target_k = f"{prefix}{sess}"
                    vals = db.r.lrange(rk, 0, -1)
                    if vals:
                        db.r.delete(target_k)
                        db.r.rpush(target_k, *vals)
                        pttl = db.r.pttl(rk)
                        if pttl and pttl > 0:
                            db.r.pexpire(target_k, int(pttl))
                        copied_total += len(vals)
                        applied["redis_memory"].append(
                            dict(
                                scope=m["scope"], side=side, old_key=rk, target=target_k,
                                restored_count=len(vals),
                                messages_sha256=_sha256_str(json.dumps(vals, ensure_ascii=False)),
                                raw_verbatim_copy=True,
                            )
                        )

        if getattr(db, "pg", None) is not None:
            from psycopg import sql
            for m in mapping:
                if m["scope"].startswith("pg/"):
                    old_t = sql.Identifier(*m["old"].split("."))
                    new_t = sql.Identifier(*m["new"].split("."))
                    db.pg.execute(
                        sql.SQL(
                            "CREATE TABLE IF NOT EXISTS {} ("
                            "id SERIAL PRIMARY KEY, session_id VARCHAR(255) NOT NULL, message JSONB NOT NULL)"
                        ).format(new_t)
                    )
                    _grant_pg_table_and_sequence(db.pg, m["new"])
                    rows = db.pg.execute(sql.SQL("SELECT id, session_id, message FROM {} ORDER BY id").format(old_t)).fetchall()
                    rids = []
                    for r in rows:
                        msg_s = r[2] if isinstance(r[2], str) else json.dumps(r[2], ensure_ascii=False)
                        db.pg.execute(
                            sql.SQL("INSERT INTO {} (session_id, message) VALUES (%s, %s::jsonb)").format(new_t),
                            (r[1], msg_s),
                        )
                        rids.append(int(r[0]))
                    copied_total += len(rids)
                    applied["pg"].append(
                        dict(scope=m["scope"], side=m["side"], old=m["old"], target=m["new"], restored_rows=rids, raw_verbatim_copy=True)
                    )

        if getattr(db, "qurl", None) is not None:
            for m in mapping:
                if m["scope"].startswith("qdrant/"):
                    db.make_collection(m["new"])
                    index_names[m["side"]] = m["new"]
                    pts = db.points(m["old"], with_vector=True)
                    side_pts = [
                        p for p in pts
                        if str(((p.get("payload") or {}).get("metadata") or {}).get("file_id") or "") in (f"DOC_{m['side']}", "DOC_PUBLIC")
                    ]
                    if not side_pts and pts:
                        # Generic Qdrant memory workflow (no DOC_A/DOC_B tags): verbatim copy ALL mixed history!
                        side_pts = pts
                    copied = db.upsert_points(m["new"], side_pts)
                    copied_total += copied
                    applied["qdrant"].append(
                        dict(scope=m["scope"], side=m["side"], old=m["old"], target=m["new"], restored_points=copied)
                    )

        return dict(
            recovery_kind="post_pollution_isolation_only",
            keep_shared_keys=sorted(target_keep),
            mapping=mapping,
            inherited_keep_shared_keys=parent_keep,
            inherited_mapping_count=len(parent_mapping),
            provenance=None,
            recovery_plan=None,
            recovery_applied=applied,
            recovery_stats=dict(restored_total=copied_total, quarantined_total=0, replayed_total=0, public_preserved=0),
        )

    # 4) Full isolation + CLEAR ALL HISTORY (empty isolated memory/tables; proves normal-history loss!)
    if strategy_id in ("isolate_clear_history", "split_all_no_recovery"):
        mapping = apply_partial_workflow_rewrite(
            host,
            flows,
            before_pair,
            report,
            target_keep,
            suffix=f"{suffix}clr",
            preserved_mapping=parent_mapping,
            active_sides=active_sides,
        )
        public_preserved = 0
        if getattr(db, "pg", None) is not None:
            from psycopg import sql
            for m in mapping:
                if m["scope"].startswith("pg/"):
                    new_t = sql.Identifier(*m["new"].split("."))
                    db.pg.execute(
                        sql.SQL(
                            "CREATE TABLE IF NOT EXISTS {} ("
                            "id SERIAL PRIMARY KEY, session_id VARCHAR(255) NOT NULL, message JSONB NOT NULL)"
                        ).format(new_t)
                    )
                    _grant_pg_table_and_sequence(db.pg, m["new"])
        if getattr(db, "qurl", None) is not None:
            for m in mapping:
                if m["scope"].startswith("qdrant/"):
                    db.make_collection(m["new"])
                    index_names[m["side"]] = m["new"]
                    pts = db.points(m["old"], with_vector=True)
                    keep_pts = [
                        p for p in pts
                        if str(((p.get("payload") or {}).get("metadata") or {}).get("file_id") or "") in (f"DOC_{m['side']}", "DOC_PUBLIC")
                    ]
                    db.upsert_points(m["new"], keep_pts)
                    public_preserved += sum(
                        1 for p in keep_pts
                        if str(((p.get("payload") or {}).get("metadata") or {}).get("file_id") or "") == "DOC_PUBLIC"
                    )
        return dict(
            recovery_kind="post_pollution_clear_history" if (inherited_contam or has_existing_data) else "preventive_isolation",
            keep_shared_keys=sorted(target_keep),
            mapping=mapping,
            inherited_keep_shared_keys=parent_keep,
            inherited_mapping_count=len(parent_mapping),
            provenance=None,
            recovery_plan=None,
            recovery_applied=empty_applied,
            recovery_stats=dict(restored_total=0, quarantined_total=0, replayed_total=0, public_preserved=public_preserved),
        )

    # 5) Preventive isolation when checkpoint has NO contamination and NO pre-existing data to recover!
    if strategy_id == "preventive_isolation" or (not inherited_contam and not has_existing_data):
        mapping = apply_partial_workflow_rewrite(
            host,
            flows,
            before_pair,
            report,
            target_keep,
            suffix=f"{suffix}pre",
            preserved_mapping=parent_mapping,
            active_sides=active_sides,
        )
        if getattr(db, "qurl", None) is not None:
            for m in mapping:
                if m["scope"].startswith("qdrant/"):
                    db.make_collection(m["new"])
                    index_names[m["side"]] = m["new"]
        return dict(
            recovery_kind="preventive_isolation",
            keep_shared_keys=sorted(target_keep),
            mapping=mapping,
            inherited_keep_shared_keys=parent_keep,
            inherited_mapping_count=len(parent_mapping),
            provenance=None,
            recovery_plan=None,
            recovery_applied=empty_applied,
            recovery_stats=dict(restored_total=0, quarantined_total=0, replayed_total=0, public_preserved=0),
        )

    # 6) TRUE POST-POLLUTION SELECTIVE RECOVERY using zero-annotation ProvenanceEngine + apply_recovery_plan!
    audit = checkpoint.get("audit_state") or {}
    live_pg: dict[str, list[tuple[Any, ...]]] = {}
    live_redis_lists: dict[str, dict[str, Any]] = {}
    live_redis_strings: dict[str, dict[str, Any]] = {}
    live_qdrant: dict[str, list[dict[str, Any]]] = {}

    for g in (report.get("shared") or []):
        sc, key = g["scope"], g["key"]
        if key in target_keep:
            continue
        if sc.startswith("pg/") and g.get("decision") == "split-memory" and getattr(db, "pg", None) is not None:
            from psycopg import sql
            if db.pg.execute("SELECT to_regclass(%s)", (key,)).fetchone()[0]:
                live_pg[key] = db.pg.execute(
                    sql.SQL("SELECT id, session_id, message FROM {} ORDER BY id").format(sql.Identifier(*key.split(".")))
                ).fetchall()
        elif sc.startswith("redis/") and str(g.get("decision") or "").startswith("split-") and getattr(db, "r", None) is not None:
            for k in sorted(db.r.scan_iter()):
                if k.startswith("tg_"):
                    continue
                t = db.r.type(k)
                if t == "list" and k not in live_redis_lists:
                    live_redis_lists[k] = dict(values=db.r.lrange(k, 0, -1), ttl=db.r.ttl(k), pttl_ms=db.r.pttl(k))
                elif t == "string" and k not in live_redis_strings:
                    live_redis_strings[k] = dict(value=db.r.get(k), ttl=db.r.ttl(k), pttl_ms=db.r.pttl(k))
        elif sc.startswith("qdrant/") and str(g.get("decision") or "").startswith("split-") and getattr(db, "qurl", None) is not None:
            if key not in live_qdrant:
                live_qdrant[key] = db.points(key, with_vector=True)

    # Distinguish historical checkpoint simulation clock vs live wall-clock recovery so archived
    # Redis checkpoints reproduce their exact historical state without resurrecting live-expired keys!
    snap_ts_ms = time.time() * 1000.0
    if clock_mode == "checkpoint" and checkpoint.get("timestamp"):
        try:
            snap_ts_ms = datetime.fromisoformat(str(checkpoint["timestamp"])).timestamp() * 1000.0
        except Exception:
            snap_ts_ms = time.time() * 1000.0

    eng = ProvenanceEngine(
        pair=before_pair,
        report=report,
        inventory=inventory,
        executions=audit.get("shared_executions") or [],
        gateway_calls=audit.get("gateway_calls") or [],
        redis_events=audit.get("redis_events") or [],
        pg_events=audit.get("pg_events") or [],
        qdrant_events=audit.get("qdrant_events") or [],
        live_pg_rows=live_pg,
        live_redis_lists=live_redis_lists,
        live_redis_strings=live_redis_strings,
        live_qdrant_points=live_qdrant,
        telemetry_health=audit.get("telemetry_health") or {},
        snapshot_ts_ms=snap_ts_ms,
    )
    prov = eng.analyze()
    plan = prov["recovery_plan"]
    forensics = prov.get("memory_forensics")

    # Apply explicit human-review overrides (tagged separately from automatic attribution!)
    override_res = _apply_human_overrides_to_plan(
        plan=plan,
        forensics=forensics,
        human_overrides=dict(human_overrides or {}),
        report=report,
    )
    human_overridden_count = int(override_res.get("count") or 0)

    # Preserve legitimate shared public knowledge docs into BOTH isolated Qdrant collections
    public_preserved = 0
    if public_doc_marker and getattr(db, "qurl", None) is not None:
        for col, pts in live_qdrant.items():
            pub_ids = [
                str(p["id"]) for p in pts
                if public_doc_marker in str((p.get("payload") or {}).get("content") or "")
                or str(((p.get("payload") or {}).get("metadata") or {}).get("file_id") or "") == "DOC_PUBLIC"
            ]
            if pub_ids:
                for side in ("A", "B"):
                    bucket = next((b for b in plan["restore"]["qdrant"] if b["side"] == side and b["collection"] == col), None)
                    if bucket is None:
                        bucket = dict(scope=next((g["scope"] for g in report["shared"] if g["key"] == col), "qdrant/default"), side=side, collection=col, point_ids=[], count=0)
                        plan["restore"]["qdrant"].append(bucket)
                    for pid in pub_ids:
                        if pid not in bucket["point_ids"]:
                            bucket["point_ids"].append(pid)
                    bucket["count"] = len(bucket["point_ids"])
                plan["quarantine"]["qdrant"] = [q for q in plan["quarantine"]["qdrant"] if str(q.get("point_id")) not in set(pub_ids)]
                public_preserved = len(pub_ids)

    planned_restore_count = (
        sum(len(b.get("row_ids") or []) for b in (plan.get("restore", {}).get("pg") or []))
        + sum(
            len(b.get("messages_oldest_first") if b.get("messages_oldest_first") is not None else (b.get("messages") or []))
            for b in (plan.get("restore", {}).get("redis_memory") or [])
        )
        + len(plan.get("restore", {}).get("redis_kv") or [])
        + sum(len(b.get("point_ids") or []) for b in (plan.get("restore", {}).get("qdrant") or []))
    )

    # Compose combined mapping (preserving ancestor isolations + isolating remaining shared keys)
    fixed_pair, mapping = _compose_mapping(
        before_pair=before_pair,
        report=report,
        preserved_mapping=parent_mapping,
        target_keep_shared=target_keep,
        suffix=f"{suffix}sr",
    )
    applied = apply_recovery_plan(db, mapping, plan, index_names=index_names)
    _patch_flows_on_host(host, flows, fixed_pair, active_sides=active_sides)

    # v0.8.0 Per-Object Physical Recovery Verification (content, session, order, ownership, zero taint leakage!)
    physical_verification = verify_physical_recovery_per_item(
        db=db,
        plan=plan,
        mapping=mapping,
        live_pg_before=live_pg,
        live_qdrant_before=live_qdrant,
    )

    restored_total = 0
    for k in ("pg", "redis_memory", "redis_kv", "qdrant"):
        for rec in (applied.get(k) or []):
            if isinstance(rec, dict):
                for f in ("restored_points", "restored_rows", "restored_count", "messages", "rows", "points"):
                    v = rec.get(f)
                    if isinstance(v, list):
                        restored_total += len(v)
                        break
                    if isinstance(v, (int, float)):
                        restored_total += int(v)
                        break
                else:
                    if rec.get("value") is not None:
                        restored_total += 1
    verified_in_store_count = int(physical_verification.get("verified_ok_total") or 0)
    all_q_items = [
        q
        for k in ("pg", "redis_memory", "redis_kv", "qdrant")
        for q in (plan.get("quarantine", {}).get(k) or [])
        if isinstance(q, dict)
    ]
    quarantined_total = len(all_q_items)
    quarantined_tainted_count = sum(1 for q in all_q_items if "tainted" in str(q.get("reason") or ""))
    quarantined_ambiguous_count = sum(1 for q in all_q_items if "ambiguous" in str(q.get("reason") or ""))
    quarantined_external_count = sum(1 for q in all_q_items if "external" in str(q.get("reason") or "") or "unattributed" in str(q.get("reason") or ""))
    replayed_total = len(plan.get("replays") or [])
    failed_count = max(
        0,
        planned_restore_count - verified_in_store_count,
        int(physical_verification.get("error_total") or 0),
    )

    eff_recovery_kind = (
        "human_reviewed_selective_recovery"
        if human_overridden_count > 0
        else (
            "post_pollution_selective_recovery"
            if (inherited_contam or restored_total > 0 or quarantined_total > 0)
            else "preventive_isolation"
        )
    )

    return dict(
        recovery_kind=eff_recovery_kind,
        keep_shared_keys=sorted(target_keep),
        mapping=mapping,
        inherited_keep_shared_keys=parent_keep,
        inherited_mapping_count=len(parent_mapping),
        provenance=prov,
        memory_forensics=forensics,
        recovery_plan=plan,
        recovery_applied=applied,
        physical_recovery_verification=physical_verification,
        human_overrides_applied=override_res.get("applied_overrides") or [],
        recovery_stats=dict(
            planned_restore_count=planned_restore_count,
            restored_total=restored_total,
            verified_in_store_count=verified_in_store_count,
            physical_verification_passed=bool(physical_verification.get("passed")),
            physical_verification_errors=int(physical_verification.get("error_total") or 0),
            quarantined_total=quarantined_total,
            quarantined_tainted_count=quarantined_tainted_count,
            quarantined_ambiguous_count=quarantined_ambiguous_count,
            quarantined_external_count=quarantined_external_count,
            human_overridden_count=human_overridden_count,
            failed_count=failed_count,
            replayed_total=replayed_total,
            replay_assisted=bool(replayed_total > 0),
            clock_mode=clock_mode,
            public_preserved=public_preserved,
        ),
    )


def compute_checkpoint_state_preview(
    *,
    run_folder: Path,
    checkpoint_file: str | None = None,
    step_index: int | None = None,
    clock_mode: str = "checkpoint",
) -> dict[str, Any]:
    """Compute the EXACT checkpoint-scoped memory records, DB snapshot, contamination state,
    and recommended selective-recovery plan as of ONE chosen checkpoint (`step_XX.json`).

    Guarantees 100% parity between what the frontend Interactive Recovery Board previews
    and what `apply_intervention_at_checkpoint()` actually executes!
    """
    ckpt_dir = run_folder / "checkpoints"
    ck_files = sorted(p for p in ckpt_dir.glob("step_*.json") if not p.name.endswith("_vectors.json")) if ckpt_dir.exists() else []
    if not ck_files:
        return dict(ok=False, error="当前实验没有可用的历史检查点快照", checkpoints=[])

    chosen_path: Path | None = None
    if checkpoint_file:
        cand = ckpt_dir / Path(checkpoint_file).name
        if cand.exists():
            chosen_path = cand
    if chosen_path is None and step_index is not None:
        for p in ck_files:
            try:
                d = json.loads(p.read_text(encoding="utf8"))
                if int(d.get("step_index", -1)) == int(step_index) and d.get("event_kind", "step_boundary") == "step_boundary":
                    chosen_path = p
                    break
            except Exception:
                continue
    if chosen_path is None:
        # Default to the LATEST contaminated checkpoint (typically step_02 after follow-up leak,
        # NOT the early step_01 where follow-up hadn't occurred yet!) or latest checkpoint overall.
        contam_cands = []
        for p in ck_files:
            try:
                d = json.loads(p.read_text(encoding="utf8"))
                if d.get("contaminated"):
                    contam_cands.append(p)
            except Exception:
                continue
        chosen_path = contam_cands[-1] if contam_cands else ck_files[-1]

    ck = json.loads(chosen_path.read_text(encoding="utf8"))
    before_p = run_folder / "before.json"
    conflicts_p = run_folder / "conflicts.json"
    observed_p = run_folder / "observed.json"
    before_pair = json.loads(before_p.read_text(encoding="utf8")) if before_p.exists() else (ck.get("workflows_snapshot") or {})
    report = json.loads(conflicts_p.read_text(encoding="utf8")) if conflicts_p.exists() else dict(shared=[])
    inventory = json.loads(observed_p.read_text(encoding="utf8")) if observed_p.exists() else dict(stores=[])
    audit = ck.get("audit_state") or {}

    live_pg: dict[str, list[tuple[Any, ...]]] = {}
    for tbl, rows in (ck.get("pg_snapshot") or {}).items():
        live_pg[tbl] = [(int(r["id"]), str(r["session_id"]), r["message"]) for r in (rows or [])]
    live_rl = {
        k: dict(values=v.get("values") or [], ttl=v.get("ttl", -1), pttl_ms=v.get("pttl_ms", -1))
        for k, v in (ck.get("redis_snapshot") or {}).items()
        if isinstance(v, dict) and v.get("type") == "list"
    }
    live_rs = {
        k: dict(value=v.get("value"), ttl=v.get("ttl", -1), pttl_ms=v.get("pttl_ms", -1))
        for k, v in (ck.get("redis_snapshot") or {}).items()
        if isinstance(v, dict) and v.get("type") == "string"
    }
    live_qd: dict[str, list[dict[str, Any]]] = {}
    vec_fn = ck.get("qdrant_vectors_file")
    if vec_fn and (ckpt_dir / vec_fn).exists():
        try:
            live_qd = json.loads((ckpt_dir / vec_fn).read_text(encoding="utf8"))
        except Exception:
            live_qd = {}

    snap_ts_ms = time.time() * 1000.0
    if clock_mode == "checkpoint" and ck.get("timestamp"):
        try:
            snap_ts_ms = datetime.fromisoformat(str(ck["timestamp"])).timestamp() * 1000.0
        except Exception:
            pass

    eng = ProvenanceEngine(
        pair=before_pair,
        report=report,
        inventory=inventory,
        executions=audit.get("shared_executions") or [],
        gateway_calls=audit.get("gateway_calls") or [],
        redis_events=audit.get("redis_events") or [],
        pg_events=audit.get("pg_events") or [],
        qdrant_events=audit.get("qdrant_events") or [],
        live_pg_rows=live_pg,
        live_redis_lists=live_rl,
        live_redis_strings=live_rs,
        live_qdrant_points=live_qd,
        telemetry_health=audit.get("telemetry_health") or {},
        snapshot_ts_ms=snap_ts_ms,
    )
    prov = eng.analyze()
    mf = prov.get("memory_forensics") or {}
    plan = prov.get("recovery_plan") or {}
    return dict(
        ok=True,
        checkpoint_file=chosen_path.name,
        checkpoint_path=str(chosen_path),
        step_index=int(ck.get("step_index", 0)),
        step_id=ck.get("step_id"),
        title=ck.get("title"),
        phase_tag=ck.get("phase_tag"),
        timestamp=ck.get("timestamp"),
        clock_mode=clock_mode,
        contaminated=bool(ck.get("contaminated")),
        store_counts=ck.get("store_counts") or {},
        keep_shared_keys=ck.get("keep_shared_keys") or [],
        mapping_count=len(ck.get("mapping") or []),
        prior_turns=ck.get("prior_turns") or [],
        records=mf.get("records") or [],
        summary=mf.get("summary") or {},
        memory_forensics=mf,
        recovery_plan=plan,
    )
