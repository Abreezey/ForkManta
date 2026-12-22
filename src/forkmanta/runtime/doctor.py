"""Diagnostic doctor for ForkManta Runtime (`forkmanta runtime doctor`).

v0.5.0 improvements:
  - Actually probes TCP/HTTP reachability for configured external DB URLs
    (`FORKMANTA_PG_URL`, `FORKMANTA_REDIS_URL`, `FORKMANTA_QDRANT_URL`) instead of
    blindly treating any non-empty URL string as READY.
  - Clearly distinguishes readiness stages:
    `offline_ready`, `configured`, `services_reachable`, and `generic_workflow_executable`.
  - Never prints or leaks any API keys or DB credentials.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import socket
import sys
from typing import Any
from urllib import parse, request

from .config import RuntimeConfig


def _check_pkg(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _probe_tcp(url: str, default_port: int, timeout: float = 1.5) -> tuple[bool, str]:
    try:
        u = parse.urlsplit(url)
        host = u.hostname or "127.0.0.1"
        port = int(u.port or default_port)
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"external reachable ({host}:{port})"
    except Exception as exc:
        return False, f"external UNREACHABLE ({type(exc).__name__})"


def _probe_http(url: str, path: str = "/collections", timeout: float = 1.5) -> tuple[bool, str]:
    try:
        u = parse.urlsplit(url)
        base = f"{u.scheme or 'http'}://{u.hostname or '127.0.0.1'}:{u.port or 6333}"
        opener = request.build_opener(request.ProxyHandler({}))
        with opener.open(base + path, timeout=timeout) as resp:
            return (200 <= resp.status < 400), f"external reachable ({base}, HTTP {resp.status})"
    except Exception as exc:
        return False, f"external UNREACHABLE ({type(exc).__name__})"


def run_runtime_doctor(cfg: RuntimeConfig | None = None) -> dict[str, Any]:
    cfg = cfg or RuntimeConfig.load()
    checks: list[dict[str, Any]] = []

    def add(
        key: str,
        label: str,
        ok: bool,
        detail: str,
        required_for: str,
        hint: str = "",
        provider_mode: str = "native_binary",
    ) -> None:
        checks.append(
            dict(
                key=key,
                label=label,
                status="ok" if ok else "missing",
                ok=ok,
                provider_mode=provider_mode,
                detail=detail,
                required_for=required_for,
                hint=hint,
            )
        )

    add("python", "Python Runtime", True, f"Python {sys.version.split()[0]} ({sys.executable})", "all")
    add(
        "psycopg",
        "PostgreSQL Python Adapter (psycopg)",
        _check_pkg("psycopg"),
        "installed" if _check_pkg("psycopg") else "missing",
        "live_pg (5508 / 14057 / generic PG)",
        "pip install '.[db]' 或 pip install psycopg[binary]",
        provider_mode="python_pkg" if _check_pkg("psycopg") else "missing",
    )
    add(
        "redis_py",
        "Redis Python Adapter (redis)",
        _check_pkg("redis"),
        "installed" if _check_pkg("redis") else "missing",
        "live_redis (8238 / 8081 / generic Redis)",
        "pip install '.[db]' 或 pip install redis",
        provider_mode="python_pkg" if _check_pkg("redis") else "missing",
    )
    node_ok = bool(cfg.node_bin and Path(cfg.node_bin).exists())
    add(
        "node",
        "Node.js",
        node_ok,
        cfg.node_bin or "not found on PATH",
        "live_n8n",
        "安装 Node.js 20+ 并配置 FORKMANTA_NODE_BIN 或加入 PATH",
        provider_mode="native_binary" if node_ok else "missing",
    )
    n8n_ok = bool(cfg.n8n_entry and Path(cfg.n8n_entry).exists())
    add(
        "n8n",
        "Native n8n Binary",
        n8n_ok,
        cfg.n8n_entry or "not found",
        "live_n8n",
        "npm install n8n 并设置 FORKMANTA_N8N_BIN 指向 n8n 可执行文件",
        provider_mode="native_binary" if n8n_ok else "missing",
    )

    # PostgreSQL: native binary OR live TCP probe for external URL!
    pg_bin_ok = bool(
        cfg.pg_bin_dir
        and (
            (Path(cfg.pg_bin_dir) / "pg_ctl.exe").exists()
            or (Path(cfg.pg_bin_dir) / "pg_ctl").exists()
        )
    )
    if cfg.external_pg_url:
        pg_ok, pg_det = _probe_tcp(cfg.external_pg_url, 5432)
        pg_mode = "external_service_reachable" if pg_ok else "external_service_unreachable"
    elif pg_bin_ok:
        pg_ok, pg_mode, pg_det = True, "native_binary", str(cfg.pg_bin_dir)
    else:
        pg_ok, pg_mode, pg_det = False, "missing", "not found"
    add(
        "postgres",
        "Isolated PostgreSQL Engine",
        pg_ok,
        pg_det,
        "live_pg (5508 / 14057 / generic PG)",
        "配置 FORKMANTA_PG_BIN（含 pg_ctl/initdb）或启动 docker-compose.runtime.yml 并配置可达的 FORKMANTA_PG_URL",
        provider_mode=pg_mode,
    )

    # Redis: native binary OR live TCP probe for external URL!
    rd_bin_ok = bool(cfg.redis_bin and Path(cfg.redis_bin).exists())
    if cfg.external_redis_url:
        rd_ok, rd_det = _probe_tcp(cfg.external_redis_url, 6379)
        rd_mode = "external_service_reachable" if rd_ok else "external_service_unreachable"
    elif rd_bin_ok:
        rd_ok, rd_mode, rd_det = True, "native_binary", str(cfg.redis_bin)
    else:
        rd_ok, rd_mode, rd_det = False, "missing", "not found"
    add(
        "redis_server",
        "Isolated Redis Server",
        rd_ok,
        rd_det,
        "live_redis (8238 / 8081 / generic Redis)",
        "配置 FORKMANTA_REDIS_BIN 指向 redis-server 或启动可达的 FORKMANTA_REDIS_URL",
        provider_mode=rd_mode,
    )

    # Qdrant: native binary OR live HTTP probe for external URL!
    qd_bin_ok = bool(cfg.qdrant_bin and Path(cfg.qdrant_bin).exists())
    if cfg.external_qdrant_url:
        qd_ok, qd_det = _probe_http(cfg.external_qdrant_url, "/collections")
        qd_mode = "external_service_reachable" if qd_ok else "external_service_unreachable"
    elif qd_bin_ok:
        qd_ok, qd_mode, qd_det = True, "native_binary", str(cfg.qdrant_bin)
    else:
        qd_ok, qd_mode, qd_det = False, "missing", "not found"
    add(
        "qdrant",
        "Isolated Qdrant Vector Engine",
        qd_ok,
        qd_det,
        "live_qdrant (5508 / 6829 / generic Qdrant)",
        "配置 FORKMANTA_QDRANT_BIN 指向 qdrant 或启动可达的 FORKMANTA_QDRANT_URL",
        provider_mode=qd_mode,
    )

    tpl_dir = Path(cfg.templates_dir) if cfg.templates_dir else None
    tpl_ids = sorted(p.stem for p in tpl_dir.glob("*.json")) if (tpl_dir and tpl_dir.exists()) else []
    add(
        "templates",
        "Built-in Sandbox Scenarios (Optional for User Uploads)",
        bool(tpl_ids),
        f"{cfg.templates_dir} ({', '.join(tpl_ids[:8])})" if tpl_ids else "optional (user JSON upload works without templates)",
        "built_in_8238_5508",
        "内置 8238/5508 演练场景需要设置 FORKMANTA_TEMPLATES_DIR；上传自定义工作流无需内置模板目录",
        provider_mode="local_dir" if tpl_ids else "missing",
    )

    llm_ok = bool(cfg.llm_base_url and cfg.llm_api_key_present)
    key_state = (
        "configured"
        if cfg.llm_api_key_present
        else ("placeholder_unconfigured" if getattr(cfg, "llm_api_key_placeholder", False) else "missing")
    )
    llm_src = (cfg.discovered_from or {}).get("llm_api_key") or (cfg.discovered_from or {}).get("llm_env_file") or "none"
    add(
        "llm",
        "Server-Side LLM Endpoint & Key",
        llm_ok,
        f"url={cfg.llm_base_url or '-'} model={cfg.llm_model} key={key_state} source={llm_src}",
        "live_sandbox",
        "在当前目录创建 .env（参考 .env.example）或传 --env-file / 设置 FORKMANTA_LLM_BASE_URL + FORKMANTA_LLM_API_KEY（占位符不视作有效密钥，密钥永不回显）",
        provider_mode="configured" if llm_ok else ("placeholder" if key_state == "placeholder_unconfigured" else "missing"),
    )

    emb_ok = bool(cfg.embed_python and Path(cfg.embed_python).exists())
    add(
        "embeddings",
        "Local Embedding Worker (MiniLM 384d)",
        emb_ok,
        cfg.embed_python or "optional (auto fallback to current python if sentence-transformers installed)",
        "live_qdrant (5508 / 6829)",
        "设置 FORKMANTA_EMBED_PYTHON 与 FORKMANTA_EMBED_MODEL（或在当前环境安装 sentence-transformers）",
        provider_mode="native_binary" if emb_ok else "missing",
    )

    by_key = {c["key"]: c["ok"] for c in checks}
    ready_8238 = all(by_key.get(k) for k in ("redis_py", "node", "n8n", "redis_server", "templates", "llm"))
    ready_5508 = all(by_key.get(k) for k in ("psycopg", "node", "n8n", "postgres", "qdrant", "templates", "llm"))
    generic_exec = all(by_key.get(k) for k in ("node", "n8n", "llm")) and (
        (by_key.get("redis_py") and by_key.get("redis_server"))
        or (by_key.get("psycopg") and by_key.get("postgres"))
        or by_key.get("qdrant")
    )
    ready_any = ready_8238 or ready_5508 or generic_exec

    readiness_stages = dict(
        offline_ready=True,
        configured=bool(n8n_ok and node_ok and llm_ok),
        services_reachable=bool(rd_ok or pg_ok or qd_ok),
        workflow_executable=bool(ready_any),
        generic_workflow_executable=bool(generic_exec),
    )

    return dict(
        ok=ready_any,
        ready_8238=ready_8238,
        ready_5508=ready_5508,
        ready_generic=generic_exec,
        offline_studio_ready=True,
        readiness_stages=readiness_stages,
        config=cfg.public_dict(),
        checks=checks,
        summary=(
            "ForkManta Runtime 已完全就绪，支持直接导入任意用户 n8n 工作流及 8238/5508 隔离实机演练。"
            if (ready_8238 and ready_5508 and generic_exec)
            else "ForkManta Runtime 部分就绪（可运行已就绪数据库对应的用户工作流与交互沙盘）。"
            if ready_any
            else "离线 SDK 与桌面工作台（静态分析、4 个真实案例与差异导出）完全可用；如需发起实机运行，请按下方提示配置 Runtime 依赖。"
        ),
    )


def format_doctor_report(report: dict[str, Any]) -> str:
    rs = report.get("readiness_stages") or {}
    lines = [
        "ForkManta Runtime Doctor",
        "=" * 64,
        f"Stage 1 - Offline SDK & Studio    : READY",
        f"Stage 2 - n8n + LLM Configured    : {'READY' if rs.get('configured') else 'NOT READY'}",
        f"Stage 3 - Isolated DB Reachable   : {'READY' if rs.get('services_reachable') else 'NOT READY'}",
        f"Stage 4 - Generic User Workflows  : {'READY' if report.get('ready_generic') else 'NOT READY'}",
        f"Built-in 8238 (Redis) / 5508 (KB) : {'READY' if report['ready_8238'] else 'MISS'} / {'READY' if report['ready_5508'] else 'MISS'}",
        "-" * 64,
    ]
    for c in report["checks"]:
        tag = "[ OK ]" if c["ok"] else "[MISS]"
        lines.append(f"  {tag} {c['label']:<42} ({c.get('provider_mode')}) {c['detail']}")
        if not c["ok"] and c.get("hint"):
            lines.append(f"         -> {c['hint']}")
    lines.append("-" * 64)
    lines.append(report["summary"])
    return "\n".join(lines)
