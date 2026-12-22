"""Reviewed workflow template adapter for ForkManta Runtime.

Loads templates strictly from `RuntimeConfig.templates_dir` (never bundles third-party
templates inside the distributable package) and binds them to isolated ephemeral credentials.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

HYBRID = (5508, 18825)
VECTOR = (11468, 7667, 6206, *HYBRID)
SUPPORTED = (8081, 14057, 8238, *VECTOR)


def _uid() -> str:
    return str(uuid4())


def _link(target: str) -> dict[str, Any]:
    return {"main": [[{"node": target, "type": "main", "index": 0}]]}


def build_sandbox_workflow(
    templates_dir: str | Path,
    tid: int,
    side: str,
    cred: dict[str, Any],
    *,
    model: str = "deepseek-ai/DeepSeek-V4.1-Flash",
    collection: str | None = None,
    custom_name: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if tid not in SUPPORTED:
        raise ValueError(f"Unsupported sandbox template: {tid}")
    tpath = Path(templates_dir) / f"{tid}.json"
    if not tpath.exists():
        raise FileNotFoundError(f"Template {tid}.json not found in {templates_dir}")

    f = json.loads(tpath.read_text(encoding="utf8"))["workflow"]
    allowed = {
        "agent", "chatTrigger", "lmChatOpenAi", "memoryPostgresChat", "memoryRedisChat",
        "memoryBufferWindow", "redisTool", "redis", "if", "switch", "set", "wait", "noOp",
        "vectorStoreQdrant", "documentDefaultDataLoader", "embeddingsOpenAi",
        "textSplitterRecursiveCharacterTextSplitter",
    }
    nodes: list[dict[str, Any]] = []
    omitted: list[str] = []
    changes: list[str] = []

    for node in f["nodes"]:
        kind = node["type"].split(".")[-1]
        if tid in HYBRID:
            keep = kind in (allowed | {"lmChatOllama", "lmOllama", "embeddingsOllama", "toolVectorStore"})
            if tid == 5508 and kind == "set":
                keep = False
            if tid == 18825 and "WhatsApp" in node["name"] and node["name"] != "Determine WhatsApp Channel":
                keep = False
        elif tid == 14057:
            keep = node["name"] in {
                "Chat Trigger", "Manage Table Name", "Need Schema?", "Fetch Schema",
                "Format Schema", "Empty Schema", "Unified Analytics Agent", "OpenAI GPT-4o-mini",
                "Chat Memory", "Execute SQL Query",
            }
        else:
            keep = kind in allowed
        if not keep:
            if kind != "stickyNote":
                omitted.append(node["name"])
            continue

        p = node["parameters"]
        if kind in ("lmChatOllama", "lmOllama", "embeddingsOllama"):
            kind = "embeddingsOpenAi" if kind == "embeddingsOllama" else "lmChatOpenAi"
            node["type"] = "@n8n/n8n-nodes-langchain." + kind
            node["typeVersion"] = 1.2
            p = node["parameters"] = {"options": {}}
            changes.append("Use local OpenAI-compatible adapter on " + node["name"])
        if tid == 18825 and kind == "documentDefaultDataLoader":
            p["dataType"] = "json"
            changes.append("Use JSON fixture instead of binary file upload")
        if tid == 5508 and kind == "vectorStoreQdrant" and "mode" not in p:
            p["mode"] = "retrieve"
        if tid == 18825 and node["name"] == "Configure Agent Input":
            for setting in p["assignments"]["assignments"]:
                if setting["name"] == "companyName":
                    setting["value"] = "Demo Logistics " + side
                if setting["name"] == "industry":
                    setting["value"] = "parcel delivery"

        node["id"] = _uid()
        if "webhookId" in node or kind == "chatTrigger":
            node["webhookId"] = _uid()
        node.pop("credentials", None)

        def bind(adapter: str, name: str | None = None) -> None:
            node["credentials"] = {adapter: cred[name or adapter]}

        if kind == "chatTrigger":
            p.update(public=True, mode="webhook", authentication="none", options={"responseMode": "lastNode"})
        elif kind == "agent":
            opts = p.setdefault("options", {})
            opts.update(enableStreaming=False, maxIterations=5)
        elif kind == "lmChatOpenAi":
            bind("openAiApi")
            p.update(
                model={"__rl": True, "mode": "id", "value": model},
                responsesApiEnabled=False,
                options={"temperature": 0, "maxRetries": 0, "timeout": 100000},
            )
        elif kind == "embeddingsOpenAi":
            bind("openAiApi")
        elif kind == "vectorStoreQdrant":
            bind("qdrantApi")
            p["qdrantCollection"] = dict(__rl=True, mode="id", value=collection)
        elif kind == "memoryPostgresChat":
            bind("postgres", "memory")
        elif kind in ("postgres", "postgresTool"):
            bind("postgres", "reports")
            if not p["query"].startswith("="):
                p["query"] = "=" + p["query"]
        elif kind in ("memoryRedisChat", "redisTool", "redis"):
            bind("redis")
        nodes.append(node)

    names = {n["name"] for n in nodes}
    connections = {
        k: {
            kind: [[edge for edge in (branch or []) if edge["node"] in names] for branch in branches]
            for kind, branches in v.items()
        }
        for k, v in f["connections"].items()
        if k in names
    }

    if tid in VECTOR:
        sink = next(
            n["name"]
            for n in nodes
            if n["type"].endswith(".vectorStoreQdrant") and n["parameters"].get("mode") == "insert"
        )
        incoming = _uid()
        nodes.append(
            dict(
                id=_uid(),
                name="Fixture",
                type="n8n-nodes-base.webhook",
                typeVersion=2,
                webhookId=incoming,
                position=[0, 0],
                parameters=dict(path=incoming, httpMethod="POST", responseMode="lastNode", options={}),
            )
        )
        fields = (
            {"data": "string", "name": "string", "id": "string", "createdTime": "string", "owners": "array", "size": "number"}
            if tid == 11468
            else {"number": "string", "text": "string", "short_description": "string"}
        )
        source = "Add Metadata"
        if tid == 5508:
            source = "Fixture"
            for n in nodes:
                if n["type"].endswith(".documentDefaultDataLoader"):
                    n["parameters"]["dataType"] = "json"
                    n["parameters"]["jsonMode"] = "expressionData"
                    n["parameters"]["jsonData"] = "={{ $json.body.text }}"
                    n["parameters"]["options"] = {
                        "metadata": {
                            "metadataValues": [
                                dict(name="file_id", value="={{ $json.body.file_id }}"),
                                dict(name="folder_id", value="={{ $json.body.folder_id }}"),
                            ]
                        }
                    }
        else:
            nodes.append(
                dict(
                    id=_uid(),
                    name="Add Metadata",
                    type="n8n-nodes-base.set",
                    typeVersion=3.4,
                    position=[220, 0],
                    parameters=dict(
                        assignments=dict(
                            assignments=[
                                dict(id=_uid(), name=k, value=f"={{{{ $json.body.{k} }}}}", type=t)
                                for k, t in fields.items()
                            ]
                        ),
                        options={},
                    ),
                )
            )
            connections["Fixture"] = _link("Add Metadata")
        connections[source] = _link(sink)

    wf_spec = dict(
        name=custom_name or f"TG_{tid}_{side}",
        nodes=nodes,
        connections=connections,
        settings={"executionOrder": "v1"},
    )
    meta = dict(template=tid, side=side, omitted=omitted, changes=changes, collection=collection)
    return wf_spec, meta
