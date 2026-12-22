"""Per-item memory provenance forensics, bidirectional propagation & human-review helper (ForkManta v0.7.0).

Builds an auditable, evidence-backed per-record view (`forkmanta.memory_forensics/v1`) across
PostgreSQL rows, Redis memory entries, and Qdrant vector points, strictly separating:
  - Writer identity (`writer_side`, `writer_exec_id`, platform user/thread/channel, expression, storage key)
  - Business ownership (`business_owner`) vs Contamination status (`taint_status`, `tainted`)
  - Actual observed reads (`read_by_execs`), LLM context exposures (`exposed_in_llm_contexts`),
    and downstream derived tainted writes (`derived_records` / `caused_by_records`).
"""
from __future__ import annotations

from typing import Any

from .timeline import CONCURRENCY_TIE_MS, build_real_event_timeline


def _record_id_pg(rec: dict[str, Any]) -> str:
    return f"pg:{rec.get('selector')}:row_{rec.get('row_id')}"


def _record_id_redis(rec: dict[str, Any]) -> str:
    return f"redis_memory:{rec.get('key')}:{rec.get('pos')}"


def _record_id_qdrant(pid: str, pinfo: dict[str, Any]) -> str:
    return f"qdrant:{pinfo.get('collection')}:{pid}"


def _clip(text: Any, limit: int = 120) -> str:
    s = str(text or "").strip().replace("\r\n", " ").replace("\n", " ")
    return s[: limit - 1] + "…" if len(s) > limit else s


def _side_zh(side: str | None) -> str:
    if side == "A":
        return "原件 A"
    if side == "B":
        return "副本 B"
    return "待确定"


def _evidence_tier_for_rec(rec: dict[str, Any], identity: dict[str, Any] | None) -> str:
    st = rec.get("status")
    if st == "attributed_exact":
        bindings = (identity or {}).get("storage_bindings") or []
        if any(b.get("evidence_tier") == "direct_runtime_evidence" for b in bindings):
            return "direct_runtime_evidence"
        return "deterministic_field_mapping"
    if st == "attributed_side_only":
        return "multi_evidence_consistent"
    if st == "ambiguous_owner":
        return "multi_candidate_ambiguous"
    return "unverified"


def _build_evidence_reasons(
    rec: dict[str, Any],
    ex: dict[str, Any] | None,
    identity: dict[str, Any] | None,
    read_events: list[dict[str, Any]],
    caused_by: list[str],
) -> list[str]:
    """Generate human-readable Chinese evidence bullets strictly from real observed runtime facts."""
    lines: list[str] = []
    store = str(rec.get("store") or "")
    st = str(rec.get("status") or "")
    owner = rec.get("owner")
    eid = rec.get("exec_id")
    plat = (identity or {}).get("platform_identity") or {}
    bindings = (identity or {}).get("storage_bindings") or []
    storage_key = rec.get("key")

    if ex and plat:
        p_name = str((identity or {}).get("platform") or plat.get("platform") or "workflow").upper()
        parts = []
        if plat.get("user_id"):
            parts.append(f"用户 `{plat['user_id']}`")
        if plat.get("channel_id"):
            parts.append(f"频道/会话 `{plat['channel_id']}`")
        if plat.get("thread_id"):
            parts.append(f"线程 `{plat['thread_id']}`")
        if plat.get("logical_session"):
            parts.append(f"逻辑会话 `{plat['logical_session']}`")
        if parts:
            lines.append(f"原始 {p_name} 事件包含：" + "、".join(parts) + "。")

    if ex and bindings:
        b = bindings[0]
        expr = b.get("expression") or ""
        res_k = b.get("resolved_session_key") or storage_key
        if expr and res_k:
            lines.append(
                f"节点「{b.get('node')}」通过表达式 `{expr}` 解析出真实存储会话键 `{res_k}`（方法：{b.get('resolution_method')}）。"
            )

    if st == "attributed_exact" and owner and eid is not None:
        if store == "pg":
            lines.append(
                f"PostgreSQL 表 `{rec.get('selector')}` 行 #{rec.get('row_id')}（会话键 `{storage_key}`）与 {_side_zh(owner)} 执行 #{eid} 的写入内容及时间窗精确匹配（依据：{rec.get('reason')}）。"
            )
        elif store == "redis":
            lines.append(
                f"Redis 键 `{storage_key}` 位置 #{rec.get('pos')} 与 {_side_zh(owner)} 执行 #{eid} 的记忆写入精确匹配（依据：{rec.get('reason')}）。"
            )
        elif store == "qdrant":
            lines.append(
                f"Qdrant 集合 `{rec.get('collection')}` 向量点与 {_side_zh(owner)} 执行 #{eid} 写入审计精确匹配。"
            )
    elif st == "attributed_side_only" and owner:
        cands = rec.get("candidate_execs") or []
        lines.append(f"已确认写入方为 {_side_zh(owner)}，但同侧多条并发执行（{cands}）均匹配，保留执行级歧义。")
    elif st == "ambiguous_owner":
        cands = rec.get("candidate_execs") or []
        csides = rec.get("candidate_sides") or []
        lines.append(
            f"原件与副本（侧别 {csides}，候选执行 {cands}）在同一时间窗内向相同存储键 `{storage_key}` 写入相同内容，无法仅凭文本归属，默认隔离待人工复核。"
        )
    elif st == "external_or_unattributed":
        lines.append(f"未在当前实验执行轨迹中找到匹配写入（原因：{rec.get('reason')}），判定为外部写入或无匹配记录，保守隔离。")
    else:
        lines.append(f"证据不足（{rec.get('reason')}），保守隔离待核验。")

    if rec.get("tainted"):
        if caused_by:
            lines.append(
                f"尽管写入者为 {_side_zh(owner)}，但该执行在生成此记录前读取了异侧/受污染记忆（上游来源：{', '.join(caused_by[:4])}），因此属于污染派生记录，不可直接恢复。"
            )
        else:
            lines.append(f"该记录由受污染执行产生（{rec.get('decision_reason')}），隔离防止二次污染复发。")

    cross_reads = [re for re in read_events if re.get("cross_side")]
    if cross_reads:
        rdesc = ", ".join(f"{_side_zh(r['side'])} 执行 #{r['exec_id']}" for r in cross_reads[:4])
        lines.append(f"跨副本传播证据：本条记录随后被 {rdesc} 读取并带入上下文。")

    return lines


def build_memory_forensics(
    *,
    pg_records: list[dict[str, Any]],
    redis_mem_records: list[dict[str, Any]],
    point_prov: dict[str, dict[str, Any]],
    exec_verdicts: dict[int, dict[str, Any]],
    exec_by_id: dict[int, dict[str, Any]],
    exec_calls: dict[int, list[dict[str, Any]]],
    record_reads: dict[str, list[dict[str, Any]]],
    exec_read_records: dict[int, list[str]],
    human_overrides: dict[str, str] | None = None,
    gateway_calls: list[dict[str, Any]] | None = None,
    results: list[dict[str, Any]] | None = None,
    experiment_id: str | None = None,
    branch_id: str | None = None,
) -> dict[str, Any]:
    """Assemble per-item memory forensics table, bidirectional propagation links & first-incident pointer."""
    overrides = dict(human_overrides or {})
    records: list[dict[str, Any]] = []
    rec_by_id: dict[str, dict[str, Any]] = {}
    propagation_links: list[dict[str, Any]] = []
    first_cross_incident: dict[str, Any] | None = None

    def _inspect_llm_exposure(content_str: str, reader_execs: list[dict[str, Any]], owner_side: str | None):
        exposed: list[dict[str, Any]] = []
        leaked: list[dict[str, Any]] = []
        snippet = content_str.strip()
        if len(snippet) < 4:
            return exposed, leaked
        probe_key = snippet[:48]
        for re_ev in reader_execs:
            reid = re_ev["exec_id"]
            rside = re_ev["side"]
            cross = bool(re_ev.get("cross_side"))
            calls = exec_calls.get(reid) or []
            seen_ctx = False
            seen_rep = False
            rep_excerpt = ""
            for c in calls:
                for m in (c.get("messages") or []):
                    mc = str(m.get("content") or "")
                    if probe_key in mc or snippet in mc:
                        seen_ctx = True
                        break
                rep = str(c.get("reply_text") or c.get("reply") or "")
                if not rep and isinstance(c.get("response"), dict):
                    ch = (c["response"].get("choices") or [{}])[0]
                    rep = str(((ch.get("message") or {}).get("content")) or "")
                if cross and rep:
                    # Check if a distinctive identifier from this record surfaced in cross-side reply
                    import re as _re
                    toks = _re.findall(r"[A-Za-z]{2,}\d{2,}|[A-Z]{2,}-\d+", snippet)
                    for tok in toks:
                        if tok.lower() in rep.lower():
                            seen_rep = True
                            rep_excerpt = _clip(rep, 110)
                            break
            if seen_ctx:
                exposed.append(dict(exec_id=reid, side=rside, cross_side=cross))
            if seen_rep:
                leaked.append(dict(exec_id=reid, side=rside, excerpt=rep_excerpt))
        return exposed, leaked

    def _classify_taint_status(rec: dict[str, Any], decision: str, override_action: str | None) -> tuple[str, str]:
        if override_action == "assign-A":
            return "clean_A", "restore_A"
        if override_action == "assign-B":
            return "clean_B", "restore_B"
        if override_action == "allow-shared":
            return "approved_shared", "keep_shared"
        if override_action == "mark-tainted":
            return "tainted_derived", "quarantine_tainted"
        if override_action == "keep-quarantined":
            return "ambiguous", "quarantine_ambiguous"

        st = rec.get("status")
        owner = rec.get("owner")
        if rec.get("tainted"):
            return "tainted_derived", "quarantine_tainted"
        if decision == "restore":
            if owner == "A":
                return "clean_A", "restore_A"
            if owner == "B":
                return "clean_B", "restore_B"
        if st == "ambiguous_owner":
            return "ambiguous", "quarantine_ambiguous"
        if st == "external_or_unattributed":
            return "external", "quarantine_external"
        if st == "insufficient_evidence":
            return "insufficient", "quarantine_insufficient"
        return "ambiguous", "quarantine_ambiguous"

    # Build PG + Redis memory forensic records
    all_mem = [("pg", r) for r in pg_records] + [("redis", r) for r in redis_mem_records]
    for store_tag, rec in all_mem:
        rid = _record_id_pg(rec) if store_tag == "pg" else _record_id_redis(rec)
        eid = rec.get("exec_id")
        ex = exec_by_id.get(eid) if eid is not None else None
        identity = (ex or {}).get("identity") if isinstance(ex, dict) else None
        norm = rec.get("norm") or {}
        content = str(norm.get("content") or "")
        role = str(norm.get("type") or "unknown")
        reads = list(record_reads.get(rid) or [])
        exposed, leaked = _inspect_llm_exposure(content, reads, rec.get("owner"))

        # Reverse lineage: which upstream cross-side/tainted records did writer `eid` read before writing this record?
        caused_by: list[str] = []
        if rec.get("tainted") and eid is not None:
            for src_rid in exec_read_records.get(eid, []):
                if src_rid != rid and src_rid not in caused_by:
                    caused_by.append(src_rid)

        ov_act = overrides.get(rid)
        taint_status, rec_action = _classify_taint_status(rec, str(rec.get("decision") or "quarantine"), ov_act)
        reasons = _build_evidence_reasons(rec, ex, identity, reads, caused_by)

        plat = (identity or {}).get("platform_identity") or {}
        bindings = (identity or {}).get("storage_bindings") or []
        b0 = bindings[0] if bindings else {}

        entry = dict(
            record_id=rid,
            store=store_tag,
            location=str(rec.get("selector") or ""),
            storage_session_key=str(rec.get("key") or ""),
            row_id=rec.get("row_id") if store_tag == "pg" else rec.get("pos"),
            ts_ms=rec.get("ts_ms"),
            role=role,
            content_preview=_clip(content, 110),
            full_content=content,
            writer_side=rec.get("owner"),
            writer_exec_id=eid,
            candidate_sides=list(rec.get("candidate_sides") or []),
            candidate_execs=list(rec.get("candidate_execs") or []),
            business_owner=rec.get("owner") if not ov_act else ("A" if ov_act == "assign-A" else "B" if ov_act == "assign-B" else rec.get("owner")),
            attribution_status=str(rec.get("status") or "unknown"),
            taint_status=taint_status,
            tainted=bool(rec.get("tainted")),
            decision=str(rec.get("decision") or "quarantine"),
            decision_reason=str(rec.get("decision_reason") or ""),
            recommended_action=rec_action,
            human_override=ov_act,
            decision_source="human_override" if ov_act else "automatic",
            evidence_tier=_evidence_tier_for_rec(rec, identity),
            evidence_reasons=reasons,
            identity=dict(
                platform=(identity or {}).get("platform") or plat.get("platform") or "unknown",
                user_id=plat.get("user_id"),
                channel_id=plat.get("channel_id"),
                thread_id=plat.get("thread_id"),
                message_id=plat.get("message_id"),
                logical_session=plat.get("logical_session"),
                expression=b0.get("expression"),
                storage_session_key=str(rec.get("key") or ""),
                workflow_id=(ex or {}).get("workflow_id") if ex else None,
            ),
            read_by_execs=reads,
            exposed_in_llm_contexts=exposed,
            leaked_in_replies=leaked,
            caused_by_records=caused_by,
            derived_records=[],
        )
        records.append(entry)
        rec_by_id[rid] = entry

    # Also include Qdrant points in forensics table
    for pid, pinfo in sorted(point_prov.items()):
        rid = _record_id_qdrant(pid, pinfo)
        eid = pinfo.get("exec_id")
        ex = exec_by_id.get(eid) if eid is not None else None
        identity = (ex or {}).get("identity") if isinstance(ex, dict) else None
        ov_act = overrides.get(rid)
        taint_status, rec_action = _classify_taint_status(pinfo, str(pinfo.get("decision") or "quarantine"), ov_act)
        reads = list(record_reads.get(rid) or [])
        content = str(pinfo.get("content_preview") or pinfo.get("text") or f"Qdrant point {pid}")
        entry = dict(
            record_id=rid,
            store="qdrant",
            location=str(pinfo.get("collection") or ""),
            storage_session_key=str(pinfo.get("collection") or ""),
            row_id=pid,
            ts_ms=pinfo.get("ts_ms"),
            role="document",
            content_preview=_clip(content, 110),
            full_content=content,
            writer_side=pinfo.get("owner"),
            writer_exec_id=eid,
            candidate_sides=list(pinfo.get("candidate_sides") or []),
            candidate_execs=list(pinfo.get("candidate_execs") or []),
            business_owner=pinfo.get("owner"),
            attribution_status=str(pinfo.get("status") or "unknown"),
            taint_status=taint_status,
            tainted=bool(pinfo.get("tainted")),
            decision=str(pinfo.get("decision") or "quarantine"),
            decision_reason=str(pinfo.get("decision_reason") or ""),
            recommended_action=rec_action,
            human_override=ov_act,
            decision_source="human_override" if ov_act else "automatic",
            evidence_tier=_evidence_tier_for_rec(pinfo, identity),
            evidence_reasons=_build_evidence_reasons(pinfo, ex, identity, reads, []),
            identity=dict(
                platform=(identity or {}).get("platform") or "qdrant",
                storage_session_key=str(pinfo.get("collection") or ""),
                workflow_id=(ex or {}).get("workflow_id") if ex else None,
            ),
            read_by_execs=reads,
            exposed_in_llm_contexts=[],
            leaked_in_replies=[],
            caused_by_records=[],
            derived_records=[],
        )
        records.append(entry)
        rec_by_id[rid] = entry

    # Populate forward `derived_records` links + structured `propagation_links` + real-timestamp `first_cross_side_incident`
    cross_read_candidates: list[dict[str, Any]] = []
    for entry in records:
        rid = entry["record_id"]
        if entry["writer_exec_id"] is not None:
            propagation_links.append(
                dict(
                    source_id=f"exec:{entry['writer_exec_id']}",
                    target_id=rid,
                    kind="derived_tainted_write" if entry["tainted"] else "exec_writes_record",
                    side=entry["writer_side"],
                    ts_ms=entry.get("ts_ms"),
                    label_zh="写入污染派生记录" if entry["tainted"] else "写入正常记忆",
                    evidence_tier=entry["evidence_tier"],
                    evidence_strength="high_prob_derived" if entry["tainted"] else "confirmed_write",
                )
            )
        for src_rid in entry["caused_by_records"]:
            if src_rid in rec_by_id and rid not in rec_by_id[src_rid]["derived_records"]:
                rec_by_id[src_rid]["derived_records"].append(rid)
            propagation_links.append(
                dict(
                    source_id=src_rid,
                    target_id=rid,
                    kind="derived_contamination",
                    side=entry["writer_side"],
                    ts_ms=entry.get("ts_ms"),
                    label_zh="跨副本读取导致派生污染",
                    evidence_tier="direct_runtime_evidence",
                    evidence_strength="high_prob_derived",
                )
            )
        for re_ev in entry["read_by_execs"]:
            if re_ev.get("cross_side"):
                reid = re_ev["exec_id"]
                rex = exec_by_id.get(reid) or {}
                read_ts = re_ev.get("read_ts_ms")
                t_src = re_ev.get("time_source") or "inferred"
                if read_ts is None:
                    # Fallback to earliest memory_load start_ms or execution started_ms
                    mls = rex.get("memory_loads") or []
                    ml_ts = [m.get("start_ms") for m in mls if isinstance(m, dict) and m.get("start_ms") is not None]
                    if ml_ts:
                        read_ts = min(ml_ts)
                        t_src = "n8n_runtime"
                    elif rex.get("started_ms") is not None:
                        read_ts = rex.get("started_ms")
                        t_src = "n8n_exec_start"
                re_ev["read_ts_ms"] = read_ts
                re_ev["time_source"] = t_src
                exposed_flag = any(x["exec_id"] == reid for x in entry["exposed_in_llm_contexts"])
                leaked_flag = any(x["exec_id"] == reid for x in entry["leaked_in_replies"])

                propagation_links.append(
                    dict(
                        source_id=rid,
                        target_id=f"exec:{reid}",
                        kind="cross_side_read",
                        side=re_ev["side"],
                        ts_ms=read_ts,
                        time_source=t_src,
                        label_zh=f"{_side_zh(re_ev['side'])} 跨副本读取",
                        evidence_tier="direct_runtime_evidence",
                        evidence_strength="confirmed_output_leak" if leaked_flag else ("confirmed_context" if exposed_flag else "confirmed_read"),
                    )
                )
                cross_read_candidates.append(
                    dict(
                        source_record_id=rid,
                        source_owner=entry["writer_side"],
                        source_preview=entry["content_preview"],
                        reader_exec_id=reid,
                        reader_side=re_ev["side"],
                        store=entry["store"],
                        location=entry["location"],
                        storage_session_key=entry["storage_session_key"],
                        read_ts_ms=read_ts,
                        time_source=t_src,
                        exposed_in_llm=exposed_flag,
                        leaked_in_reply=leaked_flag,
                        summary_zh=(
                            f"首次跨副本读取：{_side_zh(re_ev['side'])} 执行 #{reid} 从共享存储 "
                            f"`{entry['location']}` 读取了属于 {_side_zh(entry['writer_side'])} 的记录 {rid}"
                        ),
                    )
                )

    # Select `first_cross_side_incident` strictly by MINIMUM REAL TIMESTAMP (`read_ts_ms`)!
    # Preserves concurrent ties (<= 10ms or missing timestamps) instead of fabricating a fake strict order!
    CONCURRENCY_TIE_MS = 10.0
    if cross_read_candidates:
        timed = [c for c in cross_read_candidates if c.get("read_ts_ms") is not None]
        if timed:
            # Prefer human/order source record if same execution read multiple rows at the exact same load timestamp
            timed.sort(
                key=lambda c: (
                    float(c["read_ts_ms"]),
                    0 if rec_by_id.get(c["source_record_id"], {}).get("role") == "human" else 1,
                    int(c["reader_exec_id"] or 0),
                    str(c["source_record_id"]),
                )
            )
            min_ts = float(timed[0]["read_ts_ms"])
            # Distinct reader executions within tie window
            tied_execs: dict[int, dict[str, Any]] = {}
            for c in timed:
                if abs(float(c["read_ts_ms"]) - min_ts) <= CONCURRENCY_TIE_MS:
                    tied_execs.setdefault(int(c["reader_exec_id"]), c)
            first_cross_incident = dict(timed[0])
            first_cross_incident["concurrent_tie"] = len(tied_execs) > 1
            if len(tied_execs) > 1:
                first_cross_incident["concurrent_incidents"] = list(tied_execs.values())
                first_cross_incident["summary_zh"] += f"（并发边界：另有 {len(tied_execs) - 1} 个执行在 {CONCURRENCY_TIE_MS:.0f}ms 窗口内并发跨副本读取）"
        else:
            first_cross_incident = dict(cross_read_candidates[0])
            first_cross_incident["concurrent_tie"] = len({c["reader_exec_id"] for c in cross_read_candidates}) > 1
            first_cross_incident["time_uncertainty_note"] = "缺少毫秒级读取时间戳，无法构造唯一时间全序"

    # Also fill derived_record_ids onto first_cross_incident
    if first_cross_incident:
        src_e = rec_by_id.get(first_cross_incident["source_record_id"])
        first_cross_incident["derived_record_ids"] = list((src_e or {}).get("derived_records") or [])

    # Build real-timestamp Contamination Event Timeline (v0.9.0: ZERO synthetic +1ms/+2ms offsets!)
    all_gw_calls = list(gateway_calls or [])
    if not all_gw_calls:
        seen_seq: set[tuple[Any, Any]] = set()
        for clist in (exec_calls or {}).values():
            for c in (clist or []):
                k = (c.get("seq"), c.get("t_start_ms"))
                if k not in seen_seq:
                    seen_seq.add(k)
                    all_gw_calls.append(c)

    contamination_timeline = build_real_event_timeline(
        experiment_id=experiment_id,
        branch_id=branch_id,
        records=records,
        cross_read_candidates=cross_read_candidates,
        executions=list((exec_by_id or {}).values()),
        gateway_calls=all_gw_calls,
        results=results,
    )

    # Summary counts (strictly distinguishing automatic vs human override)
    summary = dict(
        total=len(records),
        clean_a=sum(1 for r in records if r["taint_status"] == "clean_A"),
        clean_b=sum(1 for r in records if r["taint_status"] == "clean_B"),
        approved_shared=sum(1 for r in records if r["taint_status"] == "approved_shared"),
        tainted_derived=sum(1 for r in records if r["taint_status"] == "tainted_derived"),
        ambiguous=sum(1 for r in records if r["taint_status"] == "ambiguous"),
        external=sum(1 for r in records if r["taint_status"] == "external"),
        insufficient=sum(1 for r in records if r["taint_status"] == "insufficient"),
        restore_a=sum(1 for r in records if r["recommended_action"] == "restore_A"),
        restore_b=sum(1 for r in records if r["recommended_action"] == "restore_B"),
        quarantine_total=sum(1 for r in records if r["recommended_action"].startswith("quarantine")),
        human_overridden=sum(1 for r in records if r["decision_source"] == "human_override"),
    )

    return dict(
        schema="forkmanta.memory_forensics/v2",
        summary=summary,
        first_cross_side_incident=first_cross_incident,
        contamination_timeline=contamination_timeline,
        records=records,
        propagation_links=propagation_links,
    )
