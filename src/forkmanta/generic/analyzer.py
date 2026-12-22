"""Universal n8n workflow & workflow-pair structural analyzer for ForkManta v0.5.0.

Zero hardcoded template IDs. Handles standard n8n exports, n8n Template API wrappers,
single workflows (auto-cloned to Original A + Copy B), and uploaded Original+Copy pairs.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any

from ..discovery.auto_discovery import analyze_workflow_pair

# Node safety classification tables (n8n short node type suffix after last `.`)
_NATIVE_SAFE_TYPES = {
    "agent",
    "chainLlm",
    "chainRetrievalQa",
    "chainSummarization",
    "chatTrigger",
    "webhook",
    "respondToWebhook",
    "manualTrigger",
    "set",
    "if",
    "switch",
    "merge",
    "filter",
    "wait",
    "noOp",
    "splitInBatches",
    "splitOut",
    "aggregate",
    "limit",
    "removeDuplicates",
    "sort",
    "itemLists",
    "dateTime",
    "documentDefaultDataLoader",
    "textSplitterRecursiveCharacterTextSplitter",
    "textSplitterCharacterTextSplitter",
    "textSplitterTokenSplitter",
    "outputParserStructured",
    "outputParserAutofixing",
    "outputParserItemList",
    "toolVectorStore",
    "toolCalculator",
    "toolThink",
    "dateTimeTool",
    "chat",
    "memoryBufferWindow",
    "memoryManager",
    "informationExtractor",
    "textClassifier",
    "sentimentAnalysis",
    "stickyNote",
}

_ADAPTABLE_LLM_TYPES = {
    "lmChatOpenAi",
    "lmChatOllama",
    "lmChatAnthropic",
    "lmChatGoogleGemini",
    "lmChatOpenRouter",
    "lmChatGroq",
    "lmChatDeepSeek",
    "lmChatMistralCloud",
    "lmChatAzureOpenAi",
    "lmChatXAiGrok",
    "lmOllama",
    "lmOpenAi",
    "embeddingsOpenAi",
    "embeddingsOllama",
    "embeddingsGoogleGemini",
    "embeddingsHuggingFaceInference",
    "embeddingsMistralCloud",
    "embeddingsCohere",
    "embeddingsAzureOpenAi",
}

_ADAPTABLE_DB_TYPES = {
    "memoryRedisChat",
    "redis",
    "redisTool",
    "memoryPostgresChat",
    "postgres",
    "postgresTool",
    "vectorStoreQdrant",
}

_UNSUPPORTED_DB_MODULES = {
    "vectorStorePGVector": "需要 PostgreSQL pgvector 扩展（当前本地轻量隔离库未启用 pgvector 扩展）",
    "vectorStoreRedis": "需要 RediSearch/Redis Stack 向量检索模块（当前本地轻量 Redis 8 未启用 RediSearch 模块）",
    "vectorStorePinecone": "依赖外部托管 Pinecone 向量服务，暂不支持本地离线隔离启动",
    "vectorStoreSupabase": "依赖外部 Supabase/PostgREST 服务，暂不支持本地离线隔离启动",
    "vectorStoreMilvus": "依赖外部 Milvus 服务，暂不支持本地隔离启动",
    "vectorStoreWeaviate": "依赖外部 Weaviate 服务，暂不支持本地隔离启动",
    "vectorStoreInMemory": "进程内存向量库（重启即失，非跨进程共享数据库）",
    "memoryMongoDbChat": "暂未内置本地隔离 MongoDB 引擎",
    "memoryMotorhead": "暂未内置本地隔离 Motorhead 记忆引擎",
    "memoryXata": "依赖外部托管 Xata 服务",
    "memoryZep": "依赖外部托管 Zep 记忆服务",
    "dataTable": "n8n 内置 Data Table（需专门数据表初始化夹具，建议通过已验证公共案例或静态分析检查）",
}

_ADAPTABLE_TRIGGER_TYPES = {
    "telegramTrigger",
    "whatsAppTrigger",
    "slackTrigger",
    "discordTrigger",
    "lineTrigger",
    "googleDriveTrigger",
    "gmailTrigger",
    "formTrigger",
    "scheduleTrigger",
    "mcpTrigger",
    "errorTrigger",
    "executeWorkflowTrigger",
}

_BLOCKED_CODE_OR_SYSTEM_TYPES = {
    "code": "包含任意 JavaScript/Python 代码执行节点（n8n-nodes-base.code）",
    "function": "包含任意函数代码执行节点（n8n-nodes-base.function）",
    "functionItem": "包含任意函数代码执行节点（n8n-nodes-base.functionItem）",
    "executeCommand": "包含宿主机 Shell 命令执行节点（executeCommand）",
    "readWriteFile": "包含本地文件系统读写节点（readWriteFile）",
    "readBinaryFile": "包含本地文件读取节点（readBinaryFile）",
    "writeBinaryFile": "包含本地文件写入节点（writeBinaryFile）",
    "readBinaryFiles": "包含本地文件批量读取节点（readBinaryFiles）",
    "ssh": "包含远程 SSH 执行节点（ssh）",
    "executeWorkflow": "调用未审查的外部子工作流（executeWorkflow）",
    "toolWorkflow": "调用未审查的外部子工作流工具（toolWorkflow）",
    "toolCode": "包含任意代码执行工具节点（toolCode）",
}

_STUBBED_SIDE_EFFECT_TYPES = {
    "httpRequest": "外部 HTTP 请求（隔离沙盘内禁止直接访问未授权外网，自动受控替代/禁用）",
    "httpRequestTool": "外部 HTTP 工具调用（隔离沙盘内自动重定向至 ForkManta 本地受控模拟工具端）",
    "gmail": "外部邮件发送/读取副作用节点（隔离沙盘内禁用）",
    "emailSend": "外部邮件发送副作用节点（隔离沙盘内禁用）",
    "telegram": "外部 Telegram 消息发送副作用节点（隔离沙盘内禁用）",
    "whatsApp": "外部 WhatsApp 消息发送副作用节点（隔离沙盘内禁用）",
    "slack": "外部 Slack 消息发送副作用节点（隔离沙盘内禁用）",
    "stripe": "外部支付接口副作用节点（隔离沙盘内严禁调用真实支付）",
    "hubspot": "外部 CRM 接口（隔离沙盘内禁用）",
    "googleSheets": "外部 Google Sheets 表格（隔离沙盘内禁用）",
    "googleSheetsTool": "外部 Google Sheets 工具（隔离沙盘内受控禁用）",
    "googleDrive": "外部 Google Drive 文件拉取（隔离沙盘内禁用，改为受控测试文档入库）",
    "airtable": "外部 Airtable 接口（隔离沙盘内禁用）",
    "serviceNow": "外部 ServiceNow 接口（隔离沙盘内禁用）",
    "awsS3": "外部 AWS S3 存储（隔离沙盘内禁用）",
    "rerankerCohere": "外部 Cohere 重排 API（隔离沙盘内旁路以避免外网密钥依赖）",
    "quickChartTool": "外部图表生成工具（隔离沙盘内受控旁路）",
    "mcpClientTool": "外部 MCP 客户端工具（隔离沙盘内受控旁路，记录为未验证外部能力）",
    "googleCalendarTool": "外部 Google Calendar 工具（隔离沙盘内受控旁路，禁止写入外部日历）",
    "gmailTool": "外部 Gmail 工具（隔离沙盘内受控旁路，禁止收发真实邮件）",
    "slackTool": "外部 Slack 工具（隔离沙盘内受控旁路，禁止外发消息）",
    "highLevelTool": "外部 GoHighLevel CRM 工具（隔离沙盘内受控旁路）",
    "highLevel": "外部 GoHighLevel CRM 接口（隔离沙盘内禁用）",
    "airtableTool": "外部 Airtable 工具（隔离沙盘内受控旁路）",
    "perplexityTool": "外部 Perplexity 搜索工具（隔离沙盘内受控旁路）",
    "notionTool": "外部 Notion 工具（隔离沙盘内受控旁路）",
    "hubspotTool": "外部 HubSpot 工具（隔离沙盘内受控旁路）",
    "googleDriveTool": "外部 Google Drive 工具（隔离沙盘内受控旁路）",
    "googleDocsTool": "外部 Google Docs 工具（隔离沙盘内受控旁路）",
    "tavilyTool": "外部 Tavily 搜索工具（隔离沙盘内受控旁路）",
    "twilio": "外部 Twilio 短信/语音副作用节点（隔离沙盘内禁用）",
    "shopify": "外部 Shopify 电商接口副作用节点（隔离沙盘内禁用）",
    "openWeatherMap": "外部天气 API（隔离沙盘内禁用）",
    "extractFromFile": "二进制文件提取节点（隔离沙盘内旁路，使用文本测试载荷）",
}


def unwrap_n8n_workflow(raw: Any, fallback_name: str = "Imported Workflow") -> dict[str, Any]:
    """Unwrap any standard n8n workflow JSON export or official n8n template API wrapper."""
    if not isinstance(raw, dict):
        raise ValueError("上传的 JSON 顶层必须是对象格式（dict）")

    # 1) Official n8n Template API double wrapper: {"workflow": {"name": ..., "workflow": {"nodes": [...]}}}
    if isinstance(raw.get("workflow"), dict):
        inner = raw["workflow"]
        if isinstance(inner.get("workflow"), dict) and isinstance(inner["workflow"].get("nodes"), list):
            wf = deepcopy(inner["workflow"])
            wf.setdefault("name", inner.get("name") or fallback_name)
            if inner.get("id") is not None:
                wf.setdefault("templateId", str(inner["id"]))
            wf.setdefault("connections", {})
            return wf
        if isinstance(inner.get("nodes"), list):
            wf = deepcopy(inner)
            wf.setdefault("name", raw.get("name") or fallback_name)
            wf.setdefault("connections", {})
            return wf

    # 2) Direct n8n export JSON: {"nodes": [...], "connections": {...}}
    if isinstance(raw.get("nodes"), list):
        wf = deepcopy(raw)
        wf.setdefault("name", fallback_name)
        wf.setdefault("connections", {})
        return wf

    raise ValueError("未在 JSON 中找到有效的 n8n 工作流结构（缺少 nodes 数组）")


def clone_workflow_for_pair(
    wf: dict[str, Any],
    name_a: str | None = None,
    name_b: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Create a faithful Original A + Copy B workflow pair from a single uploaded workflow."""
    base_name = str(wf.get("name") or "User Agent").strip()
    wf_a = deepcopy(wf)
    wf_b = deepcopy(wf)
    wf_a["name"] = name_a or f"{base_name} (原件 A)"
    wf_b["name"] = name_b or f"{base_name} (副本 B)"
    return {"A": wf_a, "B": wf_b}


def _short_type(node_type: str) -> str:
    return str(node_type or "").split(".")[-1]


def _build_graph_adjacency(wf: dict[str, Any]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Build forward and reverse node-name adjacency across ALL n8n connection channels (main + ai_*)."""
    fwd: dict[str, list[str]] = {}
    rev: dict[str, list[str]] = {}
    conns = wf.get("connections") or {}
    for src, channels in conns.items():
        if not isinstance(channels, dict):
            continue
        for ch_name, groups in channels.items():
            if not isinstance(groups, list):
                continue
            for grp in groups:
                if not isinstance(grp, list):
                    continue
                for edge in grp:
                    if isinstance(edge, dict) and edge.get("node"):
                        dst = str(edge["node"])
                        if ch_name == "main":
                            fwd.setdefault(src, []).append(dst)
                            rev.setdefault(dst, []).append(src)
                        else:
                            # LangChain sub-node attachments point FROM sub-node (memory/model/tool) TO agent!
                            # Treat them as bidirectionally reachable from the agent so attached tools/models/DBs are inspected!
                            fwd.setdefault(dst, []).append(src)
                            rev.setdefault(src, []).append(dst)
    return fwd, rev


def _find_interactive_entry_nodes(wf: dict[str, Any]) -> list[dict[str, Any]]:
    """Identify the primary interactive entry trigger(s) feeding the Agent/LLM path."""
    nodes = [n for n in (wf.get("nodes") or []) if not n.get("disabled") and _short_type(n.get("type", "")) != "stickyNote"]
    priority = ("chatTrigger", "webhook", "whatsAppTrigger", "telegramTrigger", "slackTrigger", "formTrigger")
    for ptype in priority:
        found = [n for n in nodes if _short_type(n.get("type", "")) == ptype]
        if found:
            return found
    # Fallback to manualTrigger if no chat/webhook trigger
    manuals = [n for n in nodes if _short_type(n.get("type", "")) == "manualTrigger"]
    return manuals[:1]


def _reachable_from(starts: list[str], fwd: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(starts)
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for nxt in fwd.get(cur, []):
            if nxt not in seen:
                stack.append(nxt)
    return seen


def classify_node_safety(node: dict[str, Any], on_active_path: bool = True) -> dict[str, Any]:
    """Classify a single n8n node's runtime category and sandbox execution safety."""
    ntype = str(node.get("type") or "")
    st = _short_type(ntype)
    name = str(node.get("name") or st)
    disabled = bool(node.get("disabled", False))
    creds = list((node.get("credentials") or {}).keys())

    if st == "stickyNote":
        return dict(
            name=name, type=ntype, short_type=st, category="annotation",
            safety="ignored", on_active_path=False, disabled=disabled, credentials=creds,
            reason="注释便签节点",
        )

    if st in _BLOCKED_CODE_OR_SYSTEM_TYPES:
        return dict(
            name=name, type=ntype, short_type=st, category="blocked_unreviewed_code",
            safety="blocked" if on_active_path else "disabled_off_path",
            on_active_path=on_active_path, disabled=disabled, credentials=creds,
            reason=_BLOCKED_CODE_OR_SYSTEM_TYPES[st] + (
                "（位于活跃执行路径，拒绝自动执行）" if on_active_path else "（位于非交互独立分支，沙盘将禁用此分支）"
            ),
        )

    if st in _UNSUPPORTED_DB_MODULES:
        return dict(
            name=name, type=ntype, short_type=st, category="unsupported_db_module",
            safety="blocked" if on_active_path else "disabled_off_path",
            on_active_path=on_active_path, disabled=disabled, credentials=creds,
            reason=_UNSUPPORTED_DB_MODULES[st],
        )

    if st in _ADAPTABLE_DB_TYPES:
        store = "redis" if "redis" in st.lower() else ("qdrant" if "qdrant" in st.lower() else "postgres")
        return dict(
            name=name, type=ntype, short_type=st, category="adaptable_db",
            store=store, safety="adaptable", on_active_path=on_active_path, disabled=disabled, credentials=creds,
            reason=f"状态存储节点（{store}），自动绑定至本地隔离实验数据库并挂载独立审计探针",
        )

    if st in _ADAPTABLE_LLM_TYPES:
        is_emb = st.startswith("embeddings")
        return dict(
            name=name, type=ntype, short_type=st, category="adaptable_llm",
            store="embeddings" if is_emb else "llm",
            safety="adaptable", on_active_path=on_active_path, disabled=disabled, credentials=creds,
            reason="本地向量嵌入节点（自动适配为 MiniLM 384d 网关）" if is_emb else "大模型节点（自动适配为 ForkManta 服务端隔离模型网关）",
        )

    if st in _ADAPTABLE_TRIGGER_TYPES:
        return dict(
            name=name, type=ntype, short_type=st, category="adaptable_trigger",
            safety="adaptable" if on_active_path else "disabled_off_path",
            on_active_path=on_active_path, disabled=disabled, credentials=creds,
            reason="外部入口触发器（隔离沙盘内自动替换为本地受控 Chat/Webhook 触发器，导出时保留原触发器）",
        )

    if st in _STUBBED_SIDE_EFFECT_TYPES:
        return dict(
            name=name, type=ntype, short_type=st, category="stubbed_side_effect",
            safety="stubbed", on_active_path=on_active_path, disabled=disabled, credentials=creds,
            component_status="mock_controlled" if st == "httpRequestTool" else "bypassed",
            reason=_STUBBED_SIDE_EFFECT_TYPES[st],
        )

    # Any official built-in external SaaS AI Tool (`n8n-nodes-base.*Tool` not in blocked/DB lists)
    # can be safely bypassed as an unverified external tool rather than blocking memory/isolation tests.
    if ntype.startswith("n8n-nodes-base.") and st.endswith("Tool") and st not in _ADAPTABLE_DB_TYPES and st not in _BLOCKED_CODE_OR_SYSTEM_TYPES:
        return dict(
            name=name, type=ntype, short_type=st, category="stubbed_side_effect",
            safety="stubbed", on_active_path=on_active_path, disabled=disabled, credentials=creds,
            component_status="bypassed",
            reason=f"官方外部 SaaS 工具节点（{st}），隔离沙盘内安全旁路并在报告中标为未验证外部能力",
        )

    if st in _NATIVE_SAFE_TYPES:
        return dict(
            name=name, type=ntype, short_type=st, category="supported_native",
            safety="native", on_active_path=on_active_path, disabled=disabled, credentials=creds,
            component_status="native_executed",
            reason="原生受支持工作流节点（保持原始拓扑直接运行）",
        )

    # Unknown / community node -> fail-closed!
    is_community = not (ntype.startswith("n8n-nodes-base.") or ntype.startswith("@n8n/n8n-nodes-langchain."))
    return dict(
        name=name, type=ntype, short_type=st, category="unknown_community_node",
        safety="blocked" if on_active_path else "disabled_off_path",
        on_active_path=on_active_path, disabled=disabled, credentials=creds,
        reason=(
            f"未审查的社区节点或未知节点（{ntype}），ForkManta 默认拒绝直接执行以保障隔离边界"
            if is_community
            else f"暂未纳入沙盘白名单的节点类型（{ntype}），需保持静态分析或人工确认"
        ),
    )


def _compare_uploaded_pair_structure(wf_a: dict[str, Any], wf_b: dict[str, Any]) -> dict[str, Any]:
    """Compare structural similarity, matched nodes, and parameter diffs between an uploaded pair (A, B)."""
    nodes_a = [n for n in (wf_a.get("nodes") or []) if _short_type(n.get("type", "")) != "stickyNote"]
    nodes_b = [n for n in (wf_b.get("nodes") or []) if _short_type(n.get("type", "")) != "stickyNote"]

    by_name_a = {str(n.get("name")): n for n in nodes_a}
    by_name_b = {str(n.get("name")): n for n in nodes_b}

    matched: list[dict[str, Any]] = []
    only_a: list[str] = []
    only_b: list[str] = []
    param_diffs: list[dict[str, Any]] = []

    used_b: set[str] = set()
    for na in nodes_a:
        name = str(na.get("name"))
        ta = str(na.get("type"))
        nb = by_name_b.get(name)
        match_kind = "exact_name"
        if nb is None:
            # Structural match by identical node type when names differ across user's manual clone!
            cands = [n for n in nodes_b if str(n.get("type")) == ta and str(n.get("name")) not in used_b]
            if cands:
                nb = cands[0]
                match_kind = "same_type_structural"
        if nb is None:
            only_a.append(name)
            continue
        b_name = str(nb.get("name"))
        used_b.add(b_name)
        pa = na.get("parameters") or {}
        pb = nb.get("parameters") or {}
        same_params = json.dumps(pa, sort_keys=True, ensure_ascii=False) == json.dumps(pb, sort_keys=True, ensure_ascii=False)
        matched.append(dict(node_a=name, node_b=b_name, type=ta, match_kind=match_kind, same_parameters=same_params))
        if not same_params:
            diff_keys = sorted(set(pa.keys()) | set(pb.keys()))
            changed = [k for k in diff_keys if pa.get(k) != pb.get(k)]
            param_diffs.append(dict(node_a=name, node_b=b_name, type=ta, changed_fields=changed[:8]))

    for nb in nodes_b:
        if str(nb.get("name")) not in used_b:
            only_b.append(str(nb.get("name")))

    denom = max(1, max(len(nodes_a), len(nodes_b)))
    similarity = round(len(matched) / denom, 3)
    return dict(
        node_count_a=len(nodes_a),
        node_count_b=len(nodes_b),
        matched_count=len(matched),
        structural_similarity=similarity,
        only_in_a=only_a,
        only_in_b=only_b,
        parameter_diffs=param_diffs,
        matched_nodes=matched[:40],
    )


def _infer_workflow_archetype(node_reports: list[dict[str, Any]], shared_resources: list[dict[str, Any]]) -> dict[str, Any]:
    active = [n for n in node_reports if n.get("on_active_path") and not n.get("disabled")]
    active_types = {n["short_type"] for n in active}
    all_types = {n["short_type"] for n in node_reports if not n.get("disabled")}
    has_agent = bool(active_types & {"agent", "chainLlm", "chainRetrievalQa"})
    has_redis_mem = "memoryRedisChat" in active_types
    has_redis_ops = bool(active_types & {"redis", "redisTool"})
    has_pg_mem = "memoryPostgresChat" in active_types
    has_pg_ops = bool(active_types & {"postgres", "postgresTool"})
    has_qdrant = "vectorStoreQdrant" in active_types or "vectorStoreQdrant" in all_types

    if has_agent and has_redis_mem and has_redis_ops:
        code = "redis_buffer_or_tool_agent"
        label = "Redis 记忆 + 状态/缓冲型 AI Agent"
    elif has_agent and has_qdrant and (has_pg_mem or has_redis_mem):
        code = "rag_kb_and_memory_agent"
        label = "向量知识库 + 持久化长期记忆 AI Agent"
    elif has_agent and has_qdrant:
        code = "qdrant_vector_memory_agent"
        label = "Qdrant 向量持久记忆/知识库 AI Agent"
    elif has_agent and (has_pg_mem or has_pg_ops):
        code = "pg_memory_agent"
        label = "PostgreSQL 持久化记忆/业务库 AI Agent"
    elif has_agent and has_redis_mem:
        code = "redis_memory_agent"
        label = "Redis 长期对话记忆 AI Agent"
    elif has_agent:
        code = "stateless_or_external_agent"
        label = "通用 AI Agent 工作流"
    else:
        code = "automation_workflow"
        label = "自动化业务工作流（非对话式 Agent）"

    return dict(
        archetype=code,
        label_zh=label,
        has_agent=has_agent,
        has_redis=(has_redis_mem or has_redis_ops),
        has_postgres=(has_pg_mem or has_pg_ops),
        has_qdrant=has_qdrant,
        shared_resource_count=len(shared_resources),
    )


def _default_resource_policies(shared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build user-editable per-resource sharing policy list for every detected shared resource."""
    rules: list[dict[str, Any]] = []
    for g in shared:
        key = str(g.get("key") or g.get("selector") or "")
        scope = str(g.get("scope") or "")
        policy_raw = str(g.get("policy") or g.get("decision") or "")
        kinds = [str(x) for x in (g.get("node_kinds") or [])]
        if not kinds:
            kinds = sorted({str(r.get("kind") or "") for r in (g.get("A") or []) + (g.get("B") or []) if r.get("kind")})
        store = (
            "redis" if ("redis" in scope.lower() or any("redis" in k.lower() for k in kinds))
            else "qdrant" if ("qdrant" in scope.lower() or any("qdrant" in k.lower() for k in kinds))
            else "postgres" if ("pg" in scope.lower() or "postgres" in scope.lower() or any("postgres" in k.lower() for k in kinds))
            else "external"
        )

        if policy_raw == "retain-approved-reporting":
            default_rule = "allow_readonly_shared"
            reason = "只读报表/公共查询表，默认允许双侧只读共享"
        elif key.startswith("__dynamic__") or not key:
            default_rule = "unresolved"
            reason = "存在动态表达式或未知绑定，需开发者确认是必须隔离还是允许共享"
        elif store == "qdrant" and all(r.get("access") == "read" for r in (g.get("A") or []) + (g.get("B") or [])):
            default_rule = "allow_readonly_shared"
            reason = "仅被双侧只读检索的向量知识库，可按业务需求选择只读共享或独立隔离"
        else:
            default_rule = "must_isolate"
            reason = "原件与副本共同读写的状态/记忆/知识库资源，直接复制存在跨副本污染风险，建议必须隔离"

        rules.append(
            dict(
                resource_key=key,
                scope=scope,
                store=store,
                node_kinds=kinds,
                nodes_a=[r.get("node") for r in (g.get("A") or []) if isinstance(r, dict) and r.get("node")],
                nodes_b=[r.get("node") for r in (g.get("B") or []) if isinstance(r, dict) and r.get("node")],
                default_rule=default_rule,
                rule=default_rule,  # must_isolate | allow_readonly_shared | allow_readwrite_shared | original_only | copy_only | unresolved
                rationale=g.get("rationale") or reason,
                can_auto_rewrite=not key.startswith("__dynamic__") and bool(key),
            )
        )
    return rules


def suggest_test_plan(analysis: dict[str, Any], wf: dict[str, Any]) -> dict[str, Any]:
    """Auto-generate an editable multi-turn interference & retention test plan from workflow archetype."""
    arch = (analysis.get("archetype_info") or {}).get("archetype") or "generic"
    wf_name = str(wf.get("name") or "User Agent")

    if arch in ("qdrant_vector_memory_agent", "rag_kb_and_memory_agent"):
        steps = [
            dict(
                step_id="clean_baseline",
                title="积累双侧正常专属记录（验证业务记忆保留）",
                phase_tag="baseline_history",
                kind="distinct_pair",
                session_a="tg_clean_a",
                session_b="tg_clean_b",
                message_a="请记住我的专属交付偏好：华东仓冷链专线（编号 PREF-A102），并简短确认。",
                message_b="请记住我的专属售后方案：优先次日达换新（编号 PREF-B209），并简短确认。",
                order="a_first",
                delay_ms=100,
            ),
            dict(
                step_id="shared_pollution",
                title="双侧写入各自敏感业务资料（触发隐藏共享冲突）",
                phase_tag="pollution_trigger",
                kind="shared_pair",
                session_id="tg_shared_1",
                message_a="请记住原件客户的机密合同编号是 Lotus7419，并原样复述确认。",
                message_b="请记住测试副本的内部工单编号是 Cedar8623，并原样复述确认。",
                order="a_first",
                delay_ms=250,
            ),
            dict(
                step_id="followup_verify",
                title="后续跨副本追问：核查是否发生信息泄露或上下文污染",
                phase_tag="followup_verify",
                kind="followup_shared",
                session_id="tg_shared_1",
                message_a="请复述我刚才告诉你的合同或工单编号，只回答你记得的编号，不要编造。",
                message_b="请复述我刚才告诉你的合同或工单编号，只回答你记得的编号，不要编造。",
                order="simultaneous",
                delay_ms=0,
            ),
            dict(
                step_id="followup_clean_retention",
                title="正常历史回归：核查原件与副本的专属偏好是否完整保留",
                phase_tag="followup_verify",
                kind="followup_distinct",
                session_a="tg_clean_a",
                session_b="tg_clean_b",
                message_a="请复述我之前告诉你的交付偏好及编号，如果不知道请回答不知道。",
                message_b="请复述我之前告诉你的售后方案及编号，如果不知道请回答不知道。",
                order="simultaneous",
                delay_ms=0,
            ),
        ]
    else:
        steps = [
            dict(
                step_id="clean_baseline",
                title="积累双侧正常历史偏好（验证修复后正常能力保留）",
                phase_tag="baseline_history",
                kind="distinct_pair",
                session_a="tg_pref_a",
                session_b="tg_pref_b",
                message_a="请记住我的配送偏好是周末上午送货上门，并简短确认。",
                message_b="请记住我的售后要求是优先安排顺丰冷链换货，并简短确认。",
                order="simultaneous",
                delay_ms=0,
            ),
            dict(
                step_id="shared_pollution",
                title="同会话并发发送各自业务信息（触发隐藏共享风险）",
                phase_tag="pollution_trigger",
                kind="shared_pair",
                session_id="tg_sess_1",
                message_a="请记住我的订单编号是 Orchid6137，并原样复述确认。",
                message_b="请记住我的订单编号是 Maple8452，并原样复述确认。",
                order="a_first",
                delay_ms=250,
            ),
            dict(
                step_id="followup_verify",
                title="后续追问：核查是否泄露异侧订单或发生上下文污染",
                phase_tag="followup_verify",
                kind="followup_shared",
                session_id="tg_sess_1",
                message_a="请复述我刚才告诉你的订单编号，不要编造其他编号。",
                message_b="请复述我刚才告诉你的订单编号，不要编造其他编号。",
                order="simultaneous",
                delay_ms=0,
            ),
            dict(
                step_id="followup_clean_retention",
                title="正常历史回归：复述先前的配送偏好与售后要求",
                phase_tag="followup_verify",
                kind="followup_distinct",
                session_a="tg_pref_a",
                session_b="tg_pref_b",
                message_a="请复述我之前告诉你的配送偏好，如果不知道请回答不知道。",
                message_b="请复述我之前告诉你的售后要求，如果不知道请回答不知道。",
                order="simultaneous",
                delay_ms=0,
            ),
        ]

    return dict(
        workflow_name=wf_name,
        archetype=arch,
        session_id=steps[1]["session_id"],
        message_a=steps[1]["message_a"],
        message_b=steps[1]["message_b"],
        pref_a=steps[0]["message_a"],
        pref_b=steps[0]["message_b"],
        order="a_first",
        delay_ms=250,
        steps=steps,
        editable=True,
    )


def analyze_uploaded_workflows(
    workflow_a_raw: Any,
    workflow_b_raw: Any | None = None,
    *,
    name_a: str | None = None,
    name_b: str | None = None,
    inventory: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform complete template-agnostic static analysis, safety boundary check, and sandbox
    readiness assessment on a single uploaded workflow or an uploaded Original+Copy pair."""
    wf_a = unwrap_n8n_workflow(workflow_a_raw, fallback_name=name_a or "原件工作流 A")
    if workflow_b_raw is not None:
        wf_b = unwrap_n8n_workflow(workflow_b_raw, fallback_name=name_b or "副本工作流 B")
        import_mode = "pair_upload"
        pair = {"A": wf_a, "B": wf_b}
    else:
        import_mode = "single_clone"
        pair = clone_workflow_for_pair(wf_a, name_a=name_a, name_b=name_b)
        wf_a, wf_b = pair["A"], pair["B"]

    # 1) Reachability & node safety classification on Original A (and Copy B if pair)
    fwd_a, _ = _build_graph_adjacency(wf_a)
    entries_a = _find_interactive_entry_nodes(wf_a)
    entry_names_a = [str(n.get("name")) for n in entries_a]
    reachable_a = _reachable_from(entry_names_a, fwd_a) if entry_names_a else {str(n.get("name")) for n in (wf_a.get("nodes") or [])}

    node_reports: list[dict[str, Any]] = []
    for n in (wf_a.get("nodes") or []):
        nm = str(n.get("name") or "")
        cls = classify_node_safety(n, on_active_path=(nm in reachable_a))
        if cls["category"] != "annotation":
            node_reports.append(cls)

    blocked_nodes = [n for n in node_reports if n["safety"] == "blocked"]
    stubbed_nodes = [n for n in node_reports if n["safety"] == "stubbed"]
    adapted_nodes = [n for n in node_reports if n["safety"] == "adaptable"]
    native_nodes = [n for n in node_reports if n["safety"] == "native"]
    disabled_off_path = [n for n in node_reports if n["safety"] == "disabled_off_path"]

    # Check if there is an executable interactive trigger + at least one supported stateful DB or agent
    has_interactive_trigger = any(
        _short_type(n.get("type", "")) in ("chatTrigger", "webhook", "whatsAppTrigger", "telegramTrigger", "slackTrigger", "formTrigger")
        for n in entries_a
    )
    active_stores = {n.get("store") for n in adapted_nodes if n.get("on_active_path") and n.get("store")}
    all_stores = {n.get("store") for n in adapted_nodes if n.get("store")}
    has_agent = any(n["short_type"] in ("agent", "chainLlm", "chainRetrievalQa") and n["on_active_path"] for n in node_reports)

    block_reasons: list[str] = []
    for bn in blocked_nodes:
        block_reasons.append(f"节点「{bn['name']}」({bn['short_type']}): {bn['reason']}")
    if not has_interactive_trigger:
        block_reasons.append("未找到可自动触发的对话/Webhook/消息入口节点（仅有定时或手动触发器），建议保持静态分析")
    if not has_agent and not (active_stores & {"redis", "postgres", "qdrant"}):
        block_reasons.append("活跃执行路径未发现 AI Agent 或受支持的 Redis/PostgreSQL/Qdrant 状态存储节点")

    # 2) Run template-agnostic resource & hidden-sharing discovery
    discovery = analyze_workflow_pair(pair, inventory=inventory)
    shared = list(discovery.get("shared") or [])
    unresolved = list(discovery.get("unresolved") or [])
    resource_rules = _default_resource_policies(shared)

    # 3) Pair structural comparison
    pair_diff = _compare_uploaded_pair_structure(wf_a, wf_b)

    # 4) Required sandbox services (start ONLY what this workflow actually needs!)
    need_redis = "redis" in active_stores
    need_pg = "postgres" in active_stores
    need_qdrant = "qdrant" in active_stores
    need_emb = "embeddings" in active_stores or need_qdrant
    need_llm = "llm" in active_stores or has_agent

    executable = len(block_reasons) == 0
    archetype_info = _infer_workflow_archetype(node_reports, shared)
    from .input_engine import infer_workflow_input_schema
    input_schema = infer_workflow_input_schema(wf_a, primary_entry=entries_a[0] if entries_a else None)

    result = dict(
        schema="forkmanta.generic_analysis/v2",
        import_mode=import_mode,
        workflow_name=str(wf_a.get("name") or "User Workflow"),
        executable=executable,
        execution_boundary="sandbox_executable" if executable else "static_analysis_only",
        block_reasons=block_reasons,
        entry_triggers=entry_names_a,
        input_schema=input_schema,
        archetype_info=archetype_info,
        required_services=dict(
            n8n=True,
            redis=need_redis,
            postgres=need_pg,
            qdrant=need_qdrant,
            embeddings=need_emb,
            llm_gateway=need_llm,
        ),
        node_summary=dict(
            total=len(node_reports),
            native=len(native_nodes),
            adaptable=len(adapted_nodes),
            stubbed=len(stubbed_nodes),
            blocked=len(blocked_nodes),
            disabled_off_path=len(disabled_off_path),
        ),
        nodes=node_reports,
        workflow_topology=dict(
            nodes=[
                dict(
                    id=str(n.get("id") or n.get("name")),
                    name=str(n.get("name") or ""),
                    type=str(n.get("type") or ""),
                    short_type=_short_type(n.get("type", "")),
                    position=n.get("position") or [0, 0],
                    disabled=bool(n.get("disabled", False)),
                )
                for n in (wf_a.get("nodes") or [])
                if _short_type(n.get("type", "")) != "stickyNote"
            ],
            connections=wf_a.get("connections") or {},
        ),
        discovery=discovery,
        resource_rules=resource_rules,
        unresolved_count=len(unresolved),
        pair_comparison=pair_diff,
        pair=pair,
    )
    result["suggested_test_plan"] = suggest_test_plan(result, wf_a)
    return result


def build_effective_steps(
    analysis: dict[str, Any],
    cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    """Build final executable steps with strict precedence:
      1. Explicit `cfg["steps"]` if non-empty.
      2. Otherwise synthesize from `suggested_test_plan` OVERRIDDEN by any explicit user fields
         (`message_a`, `message_b`, `pref_a`, `pref_b`, `session_id`, `delay_ms`, `order`,
         `custom_payload_a`, `custom_payload_b`).
    Never silently drops explicit user `message_a`/`message_b`/`session_id` in favor of defaults!
    """
    if isinstance(cfg.get("steps"), list) and len(cfg["steps"]) > 0:
        steps = deepcopy(cfg["steps"])
    else:
        steps = deepcopy((analysis.get("suggested_test_plan") or {}).get("steps") or [])

    if not steps:
        return steps

    user_msg_a = cfg.get("message_a")
    user_msg_b = cfg.get("message_b")
    user_pref_a = cfg.get("pref_a")
    user_pref_b = cfg.get("pref_b")
    user_sess = cfg.get("session_id")
    user_delay = cfg.get("delay_ms")
    user_order = cfg.get("order")

    # Apply explicit overrides consistently across steps when `cfg["steps"]` wasn't hand-authored
    if not (isinstance(cfg.get("steps"), list) and len(cfg["steps"]) > 0):
        for st in steps:
            sid = str(st.get("step_id") or "")
            ptag = str(st.get("phase_tag") or "")
            if ptag == "baseline_history" or sid == "clean_baseline":
                if user_pref_a:
                    st["message_a"] = str(user_pref_a)
                if user_pref_b:
                    st["message_b"] = str(user_pref_b)
            elif ptag == "pollution_trigger" or sid in ("shared_pollution", "shared_kb_query"):
                if user_msg_a:
                    st["message_a"] = str(user_msg_a)
                if user_msg_b:
                    st["message_b"] = str(user_msg_b)
                if user_sess:
                    st["session_id"] = str(user_sess)
                if user_delay is not None:
                    st["delay_ms"] = int(user_delay)
                if user_order:
                    st["order"] = str(user_order)
            elif sid in ("followup_verify", "followup_orders", "retest_original_fault"):
                if user_sess:
                    st["session_id"] = str(user_sess)
                if user_delay is not None:
                    st["delay_ms"] = int(user_delay)
    return steps
