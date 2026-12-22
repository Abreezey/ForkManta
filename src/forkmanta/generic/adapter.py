"""Generic n8n sandbox workflow adapter (ForkManta v0.5.0).

Preserves the user's real workflow topology and original file untouched, mapping ONLY external
LLM/embedding/DB/trigger/side-effect dependencies to local isolated ForkManta services while
recording an explicit node-by-node `adaptation_report`.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any

from .analyzer import (
    _ADAPTABLE_DB_TYPES,
    _ADAPTABLE_LLM_TYPES,
    _ADAPTABLE_TRIGGER_TYPES,
    _BLOCKED_CODE_OR_SYSTEM_TYPES,
    _STUBBED_SIDE_EFFECT_TYPES,
    _UNSUPPORTED_DB_MODULES,
    _build_graph_adjacency,
    _find_interactive_entry_nodes,
    _reachable_from,
    _short_type,
)


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "node").strip()).strip("_").lower()[:36] or "node"


def _detach_node_from_connections(conns: dict[str, Any], target_name: str) -> None:
    """Cleanly remove a disabled/bypassed node from connections so n8n never fails on broken sub-node refs."""
    conns.pop(target_name, None)
    for src, channels in list(conns.items()):
        if not isinstance(channels, dict):
            continue
        for ch_name, groups in list(channels.items()):
            if not isinstance(groups, list):
                continue
            new_groups = []
            for grp in groups:
                if isinstance(grp, list):
                    new_groups.append([e for e in grp if not (isinstance(e, dict) and e.get("node") == target_name)])
                else:
                    new_groups.append(grp)
            channels[ch_name] = new_groups


def adapt_workflow_for_sandbox(
    original_wf: dict[str, Any],
    *,
    side: str,
    creds: dict[str, dict[str, str]],
    llm_model: str,
    embed_model: str = "all-MiniLM-L6-v2",
    webhook_prefix: str = "tg",
    mock_tool_base_url: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Adapt an arbitrary n8n workflow JSON for isolated sandbox execution.

    Parameters
    ----------
    original_wf:
        The untouched user workflow dict (`nodes`, `connections`, `name`, ...).
    side:
        `"A"` or `"B"`.
    creds:
        Sandbox credential refs created in the isolated n8n instance:
        `{"openAiApi": {"id": ..., "name": ...}, "redis": ..., "postgres": ..., "qdrantApi": ...}`.
    llm_model:
        Model identifier served by `IsolatedModelGateway`.

    Returns
    -------
    (adapted_wf, adaptation_report)
    """
    wf = deepcopy(original_wf)
    nodes: list[dict[str, Any]] = wf.get("nodes") or []
    conns: dict[str, Any] = wf.setdefault("connections", {})

    fwd, _ = _build_graph_adjacency(wf)
    entries = _find_interactive_entry_nodes(wf)
    entry_names = [str(n.get("name")) for n in entries]
    reachable = _reachable_from(entry_names, fwd) if entry_names else {str(n.get("name")) for n in nodes}

    real_components: list[dict[str, Any]] = []
    adapted_components: list[dict[str, Any]] = []
    stubbed_components: list[dict[str, Any]] = []
    blocked_components: list[dict[str, Any]] = []

    invoke_kind = "chat"
    invoke_path = f"{webhook_prefix}_{side.lower()}_chat"
    has_respond_to_webhook = any(
        _short_type(n.get("type", "")) == "respondToWebhook" and str(n.get("name")) in reachable and not n.get("disabled")
        for n in nodes
    )
    # If the workflow explicitly terminates with Respond to Webhook AND has a webhook trigger,
    # prefer the webhook trigger so Respond to Webhook operates natively without altering downstream nodes!
    webhook_entries = [
        n for n in nodes
        if _short_type(n.get("type", "")) == "webhook" and not n.get("disabled") and str(n.get("name")) in reachable
    ]
    if has_respond_to_webhook and webhook_entries:
        primary_entry_name = str(webhook_entries[0].get("name"))
    else:
        primary_entry_name = entry_names[0] if entry_names else ""
    entry_adapted = False
    bypassed_rerankers: set[str] = set()
    qdrant_collections: list[str] = []
    nodes_to_append: list[dict[str, Any]] = []

    for node in nodes:
        name = str(node.get("name") or "")
        ntype = str(node.get("type") or "")
        st = _short_type(ntype)
        if st == "stickyNote":
            continue

        on_path = name in reachable
        if not on_path:
            # Safely neutralize ALL unreachable off-path nodes into disabled NoOp placeholders so n8n
            # never fails loading optional/deprecated off-path node types (e.g. localFileTrigger,
            # extractFromFile) while preserving exact node names and untouched export JSON!
            node["disabled"] = True
            node["credentials"] = {}
            node["type"] = "n8n-nodes-base.noOp"
            node["typeVersion"] = 1
            node["parameters"] = {}
            node.pop("webhookId", None)
            stubbed_components.append(
                dict(node=name, type=ntype, action="disabled_off_path", detail="位于非活跃独立分支，已在隔离沙盘中安全禁用并清除外部凭据引用")
            )
            continue

        if st in _BLOCKED_CODE_OR_SYSTEM_TYPES:
            blocked_components.append(dict(node=name, type=ntype, reason=_BLOCKED_CODE_OR_SYSTEM_TYPES[st]))
            continue

        if st in _UNSUPPORTED_DB_MODULES:
            blocked_components.append(dict(node=name, type=ntype, reason=_UNSUPPORTED_DB_MODULES[st]))
            continue

        # 1) Interactive Trigger Adaptation (preserve real trigger node, configure isolated loopback webhook)
        if not entry_adapted and name == primary_entry_name:
            if st == "chatTrigger":
                p = node.setdefault("parameters", {})
                p["public"] = True
                p["mode"] = "webhook"
                opts = p.setdefault("options", {})
                opts["responseMode"] = "responseNode" if has_respond_to_webhook else "lastNode"
                node["webhookId"] = invoke_path
                invoke_kind = "chat"
                entry_adapted = True
                adapted_components.append(
                    dict(node=name, type=ntype, action="bind_local_chat_webhook", detail=f"启用本地隔离 Chat Webhook（/webhook/{invoke_path}/chat）")
                )
                continue
            elif st == "webhook":
                p = node.setdefault("parameters", {})
                p["httpMethod"] = "POST"
                p["path"] = invoke_path
                p["responseMode"] = "responseNode" if has_respond_to_webhook else "lastNode"
                p["authentication"] = "none"
                node["credentials"] = {}
                node["webhookId"] = invoke_path
                invoke_kind = "webhook"
                entry_adapted = True
                adapted_components.append(
                    dict(node=name, type=ntype, action="bind_local_webhook", detail=f"绑定本地隔离 Webhook（/webhook/{invoke_path}，已关闭外部鉴权）")
                )
                continue
            elif st in _ADAPTABLE_TRIGGER_TYPES:
                # Preserve the original trigger node's EXACT name & outgoing connections by converting it
                # in-place to a raw Set node (`$json = $json.body`) fed by a local `__tg_event_ingress`
                # webhook! This ensures downstream expressions like `$json.message.from.id`,
                # `$('On Message Received').item.json.thread_ts`, and native IF conditions work untouched!
                orig_type = ntype
                ingress_name = "__tg_event_ingress"
                pos = node.get("position") or [0, 0]
                ingress_node = dict(
                    id=f"tg_ingress_{side.lower()}",
                    name=ingress_name,
                    type="n8n-nodes-base.webhook",
                    typeVersion=2,
                    position=[pos[0] - 240, pos[1]],
                    webhookId=invoke_path,
                    parameters=dict(
                        httpMethod="POST",
                        path=invoke_path,
                        responseMode="responseNode" if has_respond_to_webhook else "lastNode",
                        options={},
                    ),
                )
                node["type"] = "n8n-nodes-base.set"
                node["typeVersion"] = 3.4
                node["credentials"] = {}
                node.pop("webhookId", None)
                node["parameters"] = dict(
                    mode="raw",
                    jsonOutput="={{ $json.body }}",
                    includeOtherFields=False,
                    options={},
                )
                nodes_to_append.append(ingress_node)
                conns[ingress_name] = {"main": [[{"node": name, "type": "main", "index": 0}]]}
                invoke_kind = "event_webhook"
                entry_adapted = True
                adapted_components.append(
                    dict(
                        node=name,
                        type=orig_type,
                        adapted_to="webhook(__tg_event_ingress) -> set(raw $json.body)",
                        action="adapt_native_event_trigger",
                        component_status="local_isolated",
                        detail=f"外部触发器 {st} 保持原节点名「{name}」并注入本地事件入口，完整保留原生字段路径与下游表达式（导出时还原原触发器）",
                    )
                )
                continue

        # 2) LLM & Embeddings Adaptation -> IsolatedModelGateway
        if st in _ADAPTABLE_LLM_TYPES:
            is_emb = st.startswith("embeddings")
            if is_emb:
                orig_type = ntype
                node["type"] = "@n8n/n8n-nodes-langchain.embeddingsOpenAi"
                node["typeVersion"] = 1.2
                node["credentials"] = {"openAiApi": creds["openAiApi"]} if "openAiApi" in creds else {}
                node["parameters"] = dict(model=embed_model, options={})
                adapted_components.append(
                    dict(
                        node=name,
                        type=orig_type,
                        adapted_to="@n8n/n8n-nodes-langchain.embeddingsOpenAi",
                        action="bind_local_embeddings",
                        detail=f"向量嵌入节点绑定至本地 MiniLM 384d 嵌入服务（{embed_model}）",
                    )
                )
            else:
                orig_type = ntype
                node["type"] = "@n8n/n8n-nodes-langchain.lmChatOpenAi"
                node["typeVersion"] = 1.2
                node["credentials"] = {"openAiApi": creds["openAiApi"]} if "openAiApi" in creds else {}
                opts = (node.get("parameters") or {}).get("options")
                clean_opts: dict[str, Any] = {}
                if isinstance(opts, dict) and opts.get("temperature") is not None:
                    clean_opts["temperature"] = opts["temperature"]
                node["parameters"] = dict(
                    model=dict(__rl=True, mode="id", value=llm_model),
                    options=clean_opts,
                )
                adapted_components.append(
                    dict(
                        node=name,
                        type=orig_type,
                        adapted_to="@n8n/n8n-nodes-langchain.lmChatOpenAi",
                        action="bind_isolated_llm_gateway",
                        detail=f"大模型节点 {st} 绑定至 ForkManta 服务端隔离模型网关（{llm_model}）",
                    )
                )
            continue

        # 3) Supported Stateful DB / Memory / Vector Store Adaptation -> IsolatedDatabases
        if st in _ADAPTABLE_DB_TYPES:
            c = node.setdefault("credentials", {})
            if st in ("memoryRedisChat", "redis", "redisTool"):
                if "redis" in creds:
                    c["redis"] = creds["redis"]
                adapted_components.append(
                    dict(node=name, type=ntype, action="bind_isolated_redis", detail="绑定至本地隔离 Redis 与独立来源探针")
                )
            elif st in ("memoryPostgresChat", "postgres", "postgresTool"):
                if "postgres" in creds:
                    c["postgres"] = creds["postgres"]
                adapted_components.append(
                    dict(node=name, type=ntype, action="bind_isolated_postgres", detail=f"绑定至本地隔离 PostgreSQL（独立身份角色 side={side}）")
                )
            elif st == "vectorStoreQdrant":
                if "qdrantApi" in creds:
                    c["qdrantApi"] = creds["qdrantApi"]
                qcol = (node.get("parameters") or {}).get("qdrantCollection")
                col_val = qcol.get("value") if isinstance(qcol, dict) else qcol
                if isinstance(col_val, str) and col_val and col_val not in qdrant_collections:
                    qdrant_collections.append(col_val)
                adapted_components.append(
                    dict(node=name, type=ntype, action="bind_isolated_qdrant", detail=f"绑定至本地隔离 Qdrant（集合={col_val or '未解析'}）与独立反向代理审计")
                )
            continue

        # 4) External Side-Effect Nodes & Official External SaaS Tools -> Controlled Stub or Safe Bypass
        is_generic_saas_tool = (
            ntype.startswith("n8n-nodes-base.")
            and st.endswith("Tool")
            and st not in _ADAPTABLE_DB_TYPES
            and st not in _BLOCKED_CODE_OR_SYSTEM_TYPES
            and st != "dateTimeTool"
        )
        if st in _STUBBED_SIDE_EFFECT_TYPES or is_generic_saas_tool:
            if st == "httpRequestTool" and mock_tool_base_url:
                p = node.setdefault("parameters", {})
                old_url = str(p.get("url") or "")
                p["url"] = f"{mock_tool_base_url.rstrip('/')}/{_slug(name)}"
                p["authentication"] = "none"
                p.pop("genericAuthType", None)
                p.pop("nodeCredentialType", None)
                node["credentials"] = {}
                stubbed_components.append(
                    dict(
                        node=name,
                        type=ntype,
                        action="redirect_to_mock_tool",
                        component_status="mock_controlled",
                        detail=f"外部 HTTP 工具原地址（{old_url[:60]}）已重定向至本地受控模拟端，防止未授权外网副作用",
                    )
                )
            elif st.endswith("Tool") or st in ("rerankerCohere", "quickChartTool", "mcpClientTool"):
                node["disabled"] = True
                node["credentials"] = {}
                _detach_node_from_connections(conns, name)
                if "reranker" in st.lower():
                    bypassed_rerankers.add(name)
                stubbed_components.append(
                    dict(
                        node=name,
                        type=ntype,
                        action="bypass_external_subnode",
                        component_status="bypassed",
                        detail=f"外部辅助/重排/云端工具节点（{st}）已在沙盘内安全旁路并断开挂载（标为未验证外部能力）",
                    )
                )
            else:
                node["disabled"] = True
                node["credentials"] = {}
                stubbed_components.append(
                    dict(
                        node=name,
                        type=ntype,
                        action="disable_external_side_effect",
                        component_status="bypassed",
                        detail=f"外部副作用节点（{st}）已在沙盘内禁用，禁止外发真实消息/修改外部生产系统",
                    )
                )
            continue

        # Special handling: `@n8n/n8n-nodes-langchain.chat` (Respond to Chat) requires a live chatTrigger session;
        # when triggered via webhook/event_webhook, convert safely to passthrough NoOp so lastNode returns Agent reply!
        if st == "chat":
            node["type"] = "n8n-nodes-base.noOp"
            node["typeVersion"] = 1
            node["credentials"] = {}
            node["parameters"] = {}
            adapted_components.append(
                dict(
                    node=name,
                    type=ntype,
                    adapted_to="n8n-nodes-base.noOp",
                    action="adapt_chat_responder",
                    component_status="local_isolated",
                    detail="聊天回复节点已适配为透传输出节点，由沙盘入口直接回传 Agent 实测回复",
                )
            )
            continue

        # 5) Check for unknown/community nodes on active path
        if not (ntype.startswith("n8n-nodes-base.") or ntype.startswith("@n8n/n8n-nodes-langchain.")):
            blocked_components.append(dict(node=name, type=ntype, reason=f"未审查的社区节点（{ntype}）"))
            continue

        # Native safe node preserved verbatim!
        real_components.append(dict(node=name, type=ntype, detail="原生逻辑/编排节点完整保留运行"))

    # Append any synthetic local event ingress nodes AFTER iterating original nodes
    if nodes_to_append:
        nodes.extend(nodes_to_append)

    # If external reranker sub-nodes were bypassed, turn off `useReranker` on Qdrant nodes so n8n never fails
    if bypassed_rerankers:
        for node in nodes:
            if _short_type(node.get("type", "")) == "vectorStoreQdrant":
                p = node.get("parameters") or {}
                if p.get("useReranker"):
                    p["useReranker"] = False
                    adapted_components.append(
                        dict(node=str(node.get("name")), type=str(node.get("type")), action="disable_bypassed_reranker", detail="外部重排节点已旁路，自动关闭 useReranker 开关以保持主检索链路可运行")
                    )

    # Remove secondary triggers on the active path if another trigger was already chosen
    for node in nodes:
        nm = str(node.get("name") or "")
        st = _short_type(node.get("type", ""))
        if nm in (primary_entry_name, "__tg_event_ingress"):
            continue
        if st in ("webhook", "chatTrigger") + tuple(_ADAPTABLE_TRIGGER_TYPES):
            node["disabled"] = True
            node["credentials"] = {}
            stubbed_components.append(dict(node=nm, type=str(node.get("type")), action="disable_secondary_trigger", component_status="bypassed", detail="禁用冗余入口触发器，统一由主入口触发"))
        elif node.get("disabled") and node.get("credentials"):
            node["credentials"] = {}

    # Clean up workflow metadata for fresh import into isolated n8n
    wf.pop("id", None)
    wf.pop("versionId", None)
    wf.setdefault("settings", {"executionOrder": "v1"})

    report = dict(
        side=side,
        executable=(len(blocked_components) == 0 and entry_adapted),
        invoke_kind=invoke_kind,
        invoke_path=invoke_path,
        qdrant_collections=qdrant_collections,
        real_components=real_components,
        adapted_components=adapted_components,
        stubbed_components=stubbed_components,
        blocked_components=blocked_components,
    )
    return wf, report
