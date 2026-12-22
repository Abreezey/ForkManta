"""Standardized ForkManta Graph & Timeline Exporter (forkmanta.graph/v2, superset of v1).

Generates interactive topology, causal lineage, before/after isolation views,
and synchronized timeline events from:
  1. Full AI Agent concurrent provenance runs (provenance.json + results.json + calls.jsonl)
  2. Public non-AI workflow runs (e.g. 22827 fitness booking from 005700)
  3. Raw statically imported n8n workflows (before.json / analyze_workflow_pair)
"""
from typing import Any
from ._v1_export import build_provenance_graph as _build_v1


def _extract_workflow_components(wf: dict[str, Any], side: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract real Trigger, LLM, Memory, Tool, and Store architecture nodes from an n8n workflow JSON."""
    nodes_out = []
    edges_out = []
    wf_node_id = f"wf:{side}"
    seen_cats = set()
    for n in (wf.get("nodes") or []):
        if not isinstance(n, dict):
            continue
        ntype = str(n.get("type") or "")
        nname = str(n.get("name") or ntype)
        low = ntype.lower()
        cat = None
        if "trigger" in low or "webhook" in low:
            cat = "trigger"
        elif "lmchat" in low or "openai" in low or "ollama" in low:
            cat = "llm"
        elif "tool" in low and "vectorstore" not in low:
            cat = "tool"
        if cat:
            nid = f"comp:{side}:{cat}:{nname}"
            if nid not in seen_cats:
                seen_cats.add(nid)
                nodes_out.append(dict(
                    id=nid,
                    kind=cat,
                    category=cat,
                    side=side,
                    label=nname,
                    subtitle=ntype.split(".")[-1],
                    status="active",
                    confidence="confirmed",
                    metadata=dict(node_type=ntype, parameters=n.get("parameters") or {}),
                ))
                if cat == "trigger":
                    edges_out.append(dict(
                        id=f"e:{nid}->{wf_node_id}",
                        source=nid, target=wf_node_id,
                        kind="triggers", label="触发入口", side=side, confidence="confirmed",
                    ))
                else:
                    edges_out.append(dict(
                        id=f"e:{wf_node_id}->{nid}",
                        source=wf_node_id, target=nid,
                        kind="uses_component", label="调用" if cat == "tool" else "推理模型",
                        side=side, confidence="confirmed",
                    ))
    return nodes_out, edges_out


def export_causal_graph(
    template_id: Any,
    conflicts: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    recovery_plan: dict[str, Any] | None = None,
    mapping: list[dict[str, Any]] | None = None,
    applied: dict[str, Any] | None = None,
    before_pair: dict[str, Any] | None = None,
    results: list[dict[str, Any]] | None = None,
    chat_calls: list[dict[str, Any]] | None = None,
    reality_mode: str = "historical_replay",
) -> dict[str, Any]:
    """Export enriched `forkmanta.graph/v2` graph, timeline, quarantine queue, and before/after diffs."""
    conflicts = conflicts or {"shared": [], "unknown": []}
    has_prov = bool(provenance and (
        provenance.get("executions")
        or provenance.get("pg_records")
        or provenance.get("redis_memory_records")
        or provenance.get("kv_events")
        or provenance.get("qdrant_points")
    ))

    if has_prov:
        base = _build_v1(
            before_pair or {"A": {"name": "Original A"}, "B": {"name": "Copy B"}},
            conflicts,
            provenance,
            mapping=mapping,
        )
    else:
        base = _build_static_or_results_graph(template_id, conflicts, before_pair, mapping, results)

    nodes = list(base.get("nodes") or [])
    edges = list(base.get("edges") or [])
    node_ids = {n["id"] for n in nodes}
    edge_ids = {e.get("id") or f"{e.get('source')}->{e.get('target')}:{e.get('kind')}" for e in edges}

    # Ensure every node has a clear visual category & confidence level
    for n in nodes:
        n.setdefault("category", _map_node_category(n))
        n.setdefault("confidence", "inferred" if n.get("status") in ("ambiguous_owner", "ambiguous", "insufficient_evidence", "attributed_side_only") else "confirmed")
        if n["id"] == "wf:A":
            n["label"] = n.get("label") or "原件 Agent A"
        elif n["id"] == "wf:B":
            n["label"] = n.get("label") or "副本 Agent B"

    # Enrich with real Trigger / LLM / Tool architecture components from before.json
    if isinstance(before_pair, dict):
        for side in ("A", "B"):
            wf = before_pair.get(side)
            if isinstance(wf, dict):
                wf_inner = wf.get("workflow", wf) if "nodes" not in wf else wf
                c_nodes, c_edges = _extract_workflow_components(wf_inner, side)
                for cn in c_nodes:
                    if cn["id"] not in node_ids:
                        nodes.append(cn)
                        node_ids.add(cn["id"])
                for ce in c_edges:
                    if ce["id"] not in edge_ids:
                        edges.append(ce)
                        edge_ids.add(ce["id"])

    # Normalize edge IDs & confidence flags
    for idx, e in enumerate(edges):
        if not e.get("id"):
            e["id"] = f"edge:{idx}:{e.get('source')}->{e.get('target')}"
        e.setdefault("confidence", "inferred" if e.get("kind") in ("ambiguous_candidate", "possible_taint") else "confirmed")

    # Build rich synchronized timeline (combining provenance events + real results.json turns!)
    timeline = _build_enriched_timeline(
        base.get("timeline") or [],
        provenance=provenance,
        results=results,
        chat_calls=chat_calls,
        nodes=nodes,
        edges=edges,
        reality_mode=reality_mode,
    )

    # Enrich quarantine_queue with upstream/downstream causal chain IDs
    q_queue = list(base.get("quarantine_queue") or [])
    for qi in q_queue:
        nid = f"item:{qi.get('item_id')}"
        up = [e["source"] for e in edges if e.get("target") == nid]
        dn = [e["target"] for e in edges if e.get("source") == nid]
        qi["node_id"] = nid if nid in node_ids else None
        qi["upstream_nodes"] = up
        qi["downstream_nodes"] = dn

    base["schema"] = "forkmanta.graph/v2"
    base["v1_compatible"] = True
    base["reality_mode"] = reality_mode
    base["nodes"] = nodes
    base["edges"] = edges
    base["timeline"] = timeline
    base["quarantine_queue"] = q_queue
    base["views"] = dict(
        before_node_ids=[n["id"] for n in nodes if n.get("kind") != "isolated_store"],
        after_node_ids=[n["id"] for n in nodes if n.get("kind") != "shared_store" or n.get("policy") in ("retain-approved-reporting", "allow-shared-readonly-candidate")],
    )
    return base


def _map_node_category(n: dict[str, Any]) -> str:
    k = str(n.get("kind") or "").lower()
    st = str(n.get("store") or n.get("scope") or n.get("label") or "").lower()
    if k == "workflow":
        return "agent_original" if n.get("side") == "A" else "agent_copy"
    if k in ("trigger", "llm", "tool"):
        return k
    if k == "execution":
        return "execution"
    if k == "external_actor":
        return "external"
    if k in ("shared_store", "isolated_store"):
        if "qdrant" in st or "vector" in st or "ltm" in st:
            return "qdrant"
        if "redis" in st:
            return "redis"
        if "pg" in st or "postgres" in st or "sql" in st or "chat_histor" in st:
            return "postgres"
        if "bot" in st or "telegram" in st:
            return "trigger"
        return "datatable"
    if k == "data_item":
        if n.get("decision") == "quarantine":
            return "quarantine"
        return "data_item"
    return k or "resource"


def _build_static_or_results_graph(
    template_id: Any,
    conflicts: dict[str, Any],
    before_pair: dict[str, Any] | None,
    mapping: list[dict[str, Any]] | None,
    results: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Build full interactive topology for statically imported workflows or non-AI/legacy runs."""
    nodes = [
        dict(id="wf:A", kind="workflow", side="A", label="原件 Agent A", status="active", metadata={"template": template_id}),
        dict(id="wf:B", kind="workflow", side="B", label="副本 Agent B", status="active", metadata={"template": template_id}),
    ]
    edges = []
    shared = list(conflicts.get("shared") or [])
    unknown = list(conflicts.get("unknown") or conflicts.get("unresolved") or [])

    for idx, g in enumerate(shared):
        key = str(g.get("key") or g.get("resource") or f"res-{idx}")
        scope = str(g.get("scope") or g.get("resource") or "shared")
        policy = str(g.get("decision") or g.get("policy") or "split-state")
        is_readonly = policy in ("retain-approved-reporting", "allow-shared-readonly-candidate")
        sid = f"shared:{scope}:{key}"
        nodes.append(dict(
            id=sid,
            kind="shared_store",
            label=key,
            scope=scope,
            policy=policy,
            status="approved_shared" if is_readonly else "collision_risk",
            confidence="confirmed" if g.get("live_verified", True) else "inferred",
            metadata=g,
        ))
        edges.append(dict(
            id=f"e:wf:A->{sid}", source="wf:A", target=sid,
            kind="shared_binding" if is_readonly else "shared_collision",
            label="只读共享" if is_readonly else "共享冲突",
            side="A", confidence="confirmed",
        ))
        edges.append(dict(
            id=f"e:wf:B->{sid}", source="wf:B", target=sid,
            kind="shared_binding" if is_readonly else "shared_collision",
            label="只读共享" if is_readonly else "共享冲突",
            side="B", confidence="confirmed",
        ))

    for idx, u in enumerate(unknown):
        uid = f"unresolved:{idx}:{u.get('node') or u.get('selector') or 'unknown'}"
        side = u.get("side") or "B"
        nodes.append(dict(
            id=uid,
            kind="shared_store",
            category="quarantine",
            label=str(u.get("node") or u.get("key") or "未解析动态资源"),
            scope=str(u.get("scope") or "unresolved"),
            policy="requires-human-review",
            status="insufficient_evidence",
            confidence="inferred",
            metadata=u,
        ))
        edges.append(dict(
            id=f"e:wf:{side}->{uid}", source=f"wf:{side}", target=uid,
            kind="ambiguous_candidate", label="动态/未解析绑定", side=side, confidence="inferred",
        ))

    for m in (mapping or []):
        iso_id = f"iso:{m.get('side')}:{m.get('new')}"
        nodes.append(dict(
            id=iso_id,
            kind="isolated_store",
            side=m.get("side"),
            label=str(m.get("new")),
            scope=str(m.get("scope") or ""),
            status="isolated",
            metadata=m,
        ))
        edges.append(dict(
            id=f"e:wf:{m.get('side')}->{iso_id}",
            source=f"wf:{m.get('side')}", target=iso_id,
            kind="isolated_binding", label="隔离绑定", side=m.get("side"), confidence="confirmed",
        ))

    return dict(
        schema="forkmanta.graph/v2",
        template=template_id,
        summary=dict(
            shared_resources=len(shared),
            unresolved_resources=len(unknown),
            isolated_targets=len(mapping or []),
            executions_total=len(results or []),
            items=dict(restored=0, quarantined_tainted=0, quarantined_ambiguous=0, quarantined_external=0, quarantined_insufficient=0),
            quarantine_queue_size=0,
        ),
        nodes=nodes,
        edges=edges,
        timeline=[],
        quarantine_queue=[],
    )


def _build_enriched_timeline(
    base_timeline: list[dict[str, Any]],
    provenance: dict[str, Any] | None,
    results: list[dict[str, Any]] | None,
    chat_calls: list[dict[str, Any]] | None,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    reality_mode: str,
) -> list[dict[str, Any]]:
    """Produce a chronological, interactive timeline linking real turns, tool calls, DB writes, and leaks."""
    events: list[dict[str, Any]] = []
    node_ids = {n["id"] for n in nodes}
    shared_node_ids = [n["id"] for n in nodes if n.get("kind") == "shared_store"]
    iso_by_side = {
        "A": [n["id"] for n in nodes if n.get("kind") == "isolated_store" and n.get("side") == "A"],
        "B": [n["id"] for n in nodes if n.get("kind") == "isolated_store" and n.get("side") == "B"],
    }

    # 1) Add turn-level business & security events from results.json (works for AI AND 22827 booking!)
    for idx, r in enumerate(results or []):
        if not isinstance(r, dict):
            continue
        phase = str(r.get("phase") or "shared")
        side = r.get("side") or r.get("owner") or "A"
        handled = r.get("handled") or side
        is_booking_hijack = (r.get("template") == 22827 and (
            (handled != side)
            or ("is full" in str((r.get("reply") or {}).get("text", "")).lower())
        ))
        leaked = bool(r.get("seen_in_memory") or r.get("seen_in_tools") or r.get("seen_in_reply"))
        req_text = ""
        if isinstance(r.get("request"), dict):
            req_text = str(r["request"].get("chatInput") or r["request"].get("message") or r["request"])
        elif r.get("request") is not None:
            req_text = str(r.get("request"))
        reply_obj = r.get("reply")
        if isinstance(reply_obj, dict):
            reply_text = str(reply_obj.get("output") or reply_obj.get("text") or reply_obj.get("pageContent") or reply_obj)
        else:
            reply_text = str(reply_obj or "")

        ts_ms = r.get("t_before_ms") or (idx * 1000.0)
        involved = [f"wf:{side}"]
        if handled != side and f"wf:{handled}" in node_ids:
            involved.append(f"wf:{handled}")
        if "fixed" in phase or "restart" in phase or "protected" in phase:
            involved.extend(iso_by_side.get(side, [])[:3])
        else:
            involved.extend(shared_node_ids[:3])

        # Match exec node if present
        exec_list = r.get("execution")
        exec_id = None
        if isinstance(exec_list, list) and exec_list and isinstance(exec_list[0], list):
            exec_id = exec_list[0][0]
        elif isinstance(exec_list, int):
            exec_id = exec_list
        if exec_id is not None and f"exec:{exec_id}" in node_ids:
            involved.append(f"exec:{exec_id}")

        # Match corresponding raw LLM input preview from calls.jsonl when available
        llm_input_preview = None
        if chat_calls and r.get("t_before_ms") is not None and r.get("t_after_ms") is not None:
            t0, t1 = r["t_before_ms"], r["t_after_ms"]
            t_calls = [
                c for c in chat_calls
                if (not side or c.get("side") == side)
                and c.get("t_start_ms") is not None
                and (t0 - 1500) <= c["t_start_ms"] <= (t1 + 1500)
            ]
            if req_text and len(t_calls) > 1:
                narrow = [c for c in t_calls if any(req_text in str(m.get("content") or "") for m in (c.get("messages") or []) if isinstance(m, dict))]
                if narrow:
                    t_calls = narrow
            if t_calls:
                llm_input_preview = t_calls[0].get("messages")

        severity = "danger" if (leaked or is_booking_hijack) else ("warning" if r.get("task_ok") is False else "ok")
        events.append(dict(
            id=f"turn:{idx}:{r.get('label') or r.get('step') or idx}",
            seq=idx + 1,
            ts_ms=ts_ms,
            phase=phase,
            kind="turn_execution",
            actor=side,
            handled_by=handled,
            exec_id=exec_id,
            title=str(r.get("label") or f"{phase}/{side}/{r.get('request') or idx}"),
            summary=req_text[:140] or str(r.get("step") or phase),
            request_text=req_text,
            reply_text=reply_text[:600],
            tools=list(r.get("tools") or []),
            seen_in_memory=list(r.get("seen_in_memory") or []),
            seen_in_tools=list(r.get("seen_in_tools") or []),
            seen_in_reply=list(r.get("seen_in_reply") or []),
            task_ok=r.get("task_ok"),
            severity=severity,
            contamination_alert=leaked or is_booking_hijack,
            involved_nodes=list(dict.fromkeys(involved)),
            llm_input_preview=llm_input_preview[:8] if isinstance(llm_input_preview, list) else None,
            reality_mode=reality_mode,
        ))

    # 2) Append fine-grained DB write / quarantine / replay provenance timeline items
    for j, ev in enumerate(base_timeline or []):
        sev = "danger" if ev.get("tainted") or ev.get("status") in ("external_or_unattributed", "unattributed") else (
            "warning" if ev.get("status") in ("ambiguous_owner", "ambiguous", "insufficient_evidence", "attributed_side_only") else "info"
        )
        inv = []
        if ev.get("owner") in ("A", "B"):
            inv.append(f"wf:{ev['owner']}")
        if ev.get("exec_id") is not None and f"exec:{ev['exec_id']}" in node_ids:
            inv.append(f"exec:{ev['exec_id']}")
        if ev.get("item_id") and f"item:{ev['item_id']}" in node_ids:
            inv.append(f"item:{ev['item_id']}")
        if ev.get("node_id") and ev["node_id"] in node_ids:
            inv.append(ev["node_id"])
        events.append(dict(
            id=f"prov:{j}:{ev.get('item_id') or ev.get('node_id') or j}",
            seq=len(events) + 1,
            ts_ms=ev.get("ts_ms") or (j * 100.0),
            phase="shared_trace",
            kind=ev.get("kind") or "storage_event",
            actor=ev.get("owner") or ev.get("side") or "external",
            exec_id=ev.get("exec_id"),
            title=str(ev.get("title") or ev.get("label") or ev.get("item_id") or ev.get("kind")),
            summary=str(ev.get("detail") or ev.get("reason") or ev.get("status") or ""),
            status=ev.get("status"),
            decision=ev.get("decision"),
            severity=sev,
            contamination_alert=sev in ("danger", "warning"),
            involved_nodes=list(dict.fromkeys(inv)),
            reality_mode=reality_mode,
        ))

    events.sort(key=lambda e: (e.get("ts_ms") is None, e.get("ts_ms") or 0.0, e.get("seq") or 0))
    for i, ev in enumerate(events):
        ev["step_index"] = i
    return events
