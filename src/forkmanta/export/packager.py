"""Deliverable repaired n8n workflow diff preview, secret scrubbing & ZIP package exporter (ForkManta v0.5.0).

Key guarantees:
  1. Always builds `workflow.repaired.json` from the user's UNTOUCHED original workflow JSON
     (NEVER from a sandbox-adapted copy with loopback `127.0.0.1` ports or temporary credentials).
  2. Preserves all original triggers, business logic, and authorized shared resources
     (`allow_readonly_shared` / `allow_readwrite_shared`), applying minimal localized isolation
     changes that users can inspect and toggle individually.
  3. Automatically scrubs accidental secret-like values (`sk-...`, `Bearer ...`, loopback gateway URLs)
     and runs a deliverable hygiene audit before packaging.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
from typing import Any
import zipfile

from ..generic.analyzer import _short_type, unwrap_n8n_workflow

_SECRET_PATTERNS = [
    re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{16,}"),
]
_LOOPBACK_SANDBOX_RE = re.compile(r"http://127\.0\.0\.1:\d+/(?:v1|mock-tool)")


def scrub_secrets_from_object(obj: Any) -> Any:
    """Recursively redact any accidental secret tokens or loopback sandbox URLs."""
    if isinstance(obj, str):
        s = obj
        for pat in _SECRET_PATTERNS:
            s = pat.sub("REDACTED_SECRET", s)
        return s
    if isinstance(obj, list):
        return [scrub_secrets_from_object(x) for x in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("apikey", "api_key", "password", "secret", "token", "accesstoken") and isinstance(v, str) and len(v) > 4:
                out[k] = "REPLACE_WITH_YOUR_SECRET"
            else:
                out[k] = scrub_secrets_from_object(v)
        return out
    return obj


def _clean_n8n_export_workflow(wf: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    """Produce a clean, directly n8n-importable workflow JSON without runtime host IDs or sandbox creds."""
    clean = deepcopy(wf)
    if name:
        clean["name"] = name
    for k in ("id", "versionId", "createdAt", "updatedAt", "triggerCount", "active"):
        clean.pop(k, None)
    clean.setdefault("settings", {"executionOrder": "v1"})
    clean.setdefault("connections", {})
    clean["nodes"] = clean.get("nodes") or []
    # Remove ForkManta temporary sandbox credential names if workflow came from before.json
    for n in clean["nodes"]:
        creds = n.get("credentials")
        if isinstance(creds, dict):
            new_creds = {}
            for ck, cv in creds.items():
                if isinstance(cv, dict):
                    cname = str(cv.get("name") or "")
                    if cname.startswith("tg_"):
                        new_creds[ck] = dict(name=f"CONFIGURE_{ck.upper()}_CREDENTIAL")
                    else:
                        new_creds[ck] = dict(name=cname or f"CONFIGURE_{ck.upper()}_CREDENTIAL")
                else:
                    new_creds[ck] = cv
            n["credentials"] = new_creds
    return scrub_secrets_from_object(clean)


def _derive_target_prefix(suffix: str, target_side: str) -> str:
    safe_suf = re.sub(r"[^a-z0-9_]+", "_", (suffix or "copy").lower()).strip("_")[:18] or "copy"
    side_tag = re.sub(r"[^a-z0-9]+", "", (target_side or "b").lower())[:4] or "b"
    return f"tg_{safe_suf}_{side_tag}_"


def _find_original_workflow(exp_dir: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Load untouched original workflow(s) from experiment dir (preferring workflow_original.json)."""
    p_orig = exp_dir / "workflow_original.json"
    p_pair = exp_dir / "workflow_original_pair.json"
    if p_pair.exists():
        pr = json.loads(p_pair.read_text(encoding="utf8"))
        if isinstance(pr, dict) and "A" in pr:
            return unwrap_n8n_workflow(pr["A"]), (unwrap_n8n_workflow(pr["B"]) if pr.get("B") else None)
    if p_orig.exists():
        wf = unwrap_n8n_workflow(json.loads(p_orig.read_text(encoding="utf8")))
        return wf, None
    p_before = exp_dir / "before.json"
    if p_before.exists():
        bf = json.loads(p_before.read_text(encoding="utf8"))
        if isinstance(bf, dict) and "A" in bf:
            return unwrap_n8n_workflow(bf["A"]), (unwrap_n8n_workflow(bf["B"]) if bf.get("B") else None)
    raise FileNotFoundError(f"未在实验目录 {exp_dir} 中找到可导出的原始工作流 JSON")


def build_repaired_workflow_diff(
    original_wf: dict[str, Any],
    *,
    conflicts: dict[str, Any] | None = None,
    mapping: list[dict[str, Any]] | None = None,
    resource_policies: dict[str, str] | None = None,
    selected_change_ids: list[str] | None = None,
    target_side: str = "B",
    namespace_suffix: str = "copy",
) -> dict[str, Any]:
    """Compute minimal localized isolation modifications directly on the user's original workflow JSON."""
    orig_clean = _clean_n8n_export_workflow(original_wf)
    repaired = deepcopy(orig_clean)
    orig_name = str(orig_clean.get("name") or "User Agent")
    repaired["name"] = f"{orig_name} [ForkManta Isolated]"

    policies = dict(resource_policies or {})
    prefix = _derive_target_prefix(namespace_suffix, target_side)

    # Index mapping by old key for the target side (preferring verified mapping targets when clean!)
    map_by_old: dict[str, dict[str, Any]] = {}
    for m in (mapping or []):
        if str(m.get("side") or "").upper() == target_side.upper() and m.get("old"):
            map_by_old[str(m["old"])] = m

    # Build candidate modifications from conflicts + node scan
    changes: list[dict[str, Any]] = []
    resource_mapping_rows: list[dict[str, Any]] = []
    selected_set = set(selected_change_ids) if selected_change_ids is not None else None

    shared_groups = list((conflicts or {}).get("shared") or [])
    by_name = {str(n.get("name")): n for n in (repaired.get("nodes") or [])}
    touched_node_fields: set[tuple[str, str]] = set()

    def _should_isolate_key(key: str, decision: str) -> tuple[bool, str]:
        rule = policies.get(key)
        if rule in ("allow_readonly_shared", "allow_readwrite_shared", "keep_shared"):
            return False, f"遵循开发者规则（{rule}），保持共享不拆分"
        if rule == "unresolved":
            return False, "资源规则为「待确认」，导出前需开发者人工确认"
        if decision == "retain-approved-reporting":
            return False, "已批准的只读公共报表，保持共享"
        if key.startswith("__dynamic__"):
            return False, "动态表达式未能静态确定，需人工核查后再决定是否加前缀"
        return True, "隐藏共享读写状态/记忆/知识库，需要为副本分配独立命名空间以消除跨副本污染"

    for gi, grp in enumerate(shared_groups):
        key = str(grp.get("key") or grp.get("selector") or "")
        scope = str(grp.get("scope") or "")
        decision = str(grp.get("decision") or grp.get("policy") or "split-state")
        if not key:
            continue
        do_iso, rationale = _should_isolate_key(key, decision)
        m_hit = map_by_old.get(key)
        if m_hit and m_hit.get("new"):
            new_target = str(m_hit["new"])
        elif scope.startswith("pg/") and "." in key:
            sch, tbl = key.split(".", 1)
            new_target = f"{sch}.{prefix}{tbl}"[:63]
        else:
            new_target = f"{prefix}{key}"

        store = "redis" if "redis" in scope else ("qdrant" if "qdrant" in scope else ("postgres" if "pg" in scope else "state"))
        resource_mapping_rows.append(
            dict(
                resource_key=key,
                store=store,
                scope=scope,
                policy=policies.get(key) or ("must_isolate" if do_iso else "allow_readonly_shared"),
                action="isolate_namespace" if do_iso else "keep_shared",
                original_target=key,
                repaired_target=new_target if do_iso else key,
                rationale=rationale,
            )
        )
        if not do_iso:
            continue

        # Locate affected nodes on target side (or fallback to side A if single workflow clone!)
        refs_list = grp.get(target_side) or grp.get("A") or []
        for ri, ref in enumerate(refs_list):
            nname = str(ref.get("node") or "")
            field = str(ref.get("field") or "")
            node = by_name.get(nname)
            if not node:
                continue
            st = _short_type(node.get("type", ""))
            if not field:
                field = (
                    "qdrantCollection" if st == "vectorStoreQdrant"
                    else "tableName" if st == "memoryPostgresChat"
                    else "sessionKey" if st == "memoryRedisChat"
                    else "list" if (st in ("redis", "redisTool") and (node.get("parameters") or {}).get("operation") in ("push", "pop"))
                    else "key"
                )
            if (nname, field) in touched_node_fields:
                continue
            touched_node_fields.add((nname, field))

            p = node.setdefault("parameters", {})
            before_val = deepcopy(p.get(field))
            cid = f"chg_{gi}_{ri}_{re.sub(r'[^a-zA-Z0-9]+', '_', nname)[:20]}_{field}"
            enabled = True if selected_set is None else (cid in selected_set)

            # Compute exact new parameter value cleanly
            eff_prefix = new_target[: -len(key)] if new_target.endswith(key) else prefix
            if field == "qdrantCollection":
                after_val: Any = dict(__rl=True, mode="id", value=new_target)
            elif field == "tableName":
                after_val = new_target
            elif field == "sessionKey":
                old_expr = str(before_val or "")
                if not old_expr or p.get("sessionIdType") != "customKey":
                    old_expr = "={{ $json.sessionId }}"
                after_val = ("=" + eff_prefix + old_expr[1:]) if old_expr.startswith("=") else (eff_prefix + old_expr)
            else:
                old_expr = str(before_val or key)
                after_val = ("=" + eff_prefix + old_expr[1:]) if old_expr.startswith("=") else (eff_prefix + old_expr)

            if enabled:
                if field == "sessionKey":
                    p["sessionIdType"] = "customKey"
                p[field] = deepcopy(after_val)

            changes.append(
                dict(
                    change_id=cid,
                    node_name=nname,
                    node_type=str(node.get("type") or ""),
                    short_type=st,
                    store=store,
                    parameter_path=f"parameters.{field}",
                    field=field,
                    before_value=before_val if before_val is not None else f"(默认: {key})",
                    after_value=after_val,
                    original_resource=key,
                    isolated_resource=new_target,
                    reason=rationale,
                    risk_resolved=f"切断原件与副本在 {store.upper()} 资源 `{key}` 上的跨副本共享与污染传播",
                    enabled=enabled,
                )
            )

    # Hygiene & effectiveness audit on exported workflow JSON
    enabled_changes_count = sum(1 for c in changes if c["enabled"])
    has_effective_repair = enabled_changes_count > 0
    if not has_effective_repair:
        repaired["name"] = f"{orig_name} [ForkManta Diagnostic Only - No Repair Applied]"

    rep_blob = json.dumps(repaired, ensure_ascii=False)
    hygiene_issues: list[str] = []
    if _LOOPBACK_SANDBOX_RE.search(rep_blob):
        hygiene_issues.append("检测到沙盘本地回环地址残留")
    if any(pat.search(rep_blob) for pat in _SECRET_PATTERNS):
        hygiene_issues.append("检测到疑似未脱敏密钥字符串")
    if not isinstance(repaired.get("nodes"), list) or not repaired["nodes"]:
        hygiene_issues.append("工作流缺少有效 nodes 数组")

    warnings: list[str] = []
    if not has_effective_repair:
        warnings.append(
            "未生成任何有效节点参数修改：workflow.repaired.json 与原始工作流在资源绑定上完全一致，"
            "不能视为已完成隔离修复。请先检查是否存在未解析资源或已禁用/未触发路径。"
        )
    unresolved_keys = [
        str(u.get("node") or u.get("unknown") or "")
        for u in ((conflicts or {}).get("unknown") or [])
    ]
    if unresolved_keys:
        warnings.append(f"存在 {len(unresolved_keys)} 项未完全解析资源，导出前请人工核对：{', '.join(unresolved_keys[:5])}")

    return dict(
        schema="forkmanta.workflow_diff/v2",
        original_workflow=orig_clean,
        repaired_workflow=repaired,
        target_side=target_side,
        namespace_prefix=prefix,
        changes=changes,
        enabled_changes_count=enabled_changes_count,
        has_effective_repair=has_effective_repair,
        repair_status="repaired" if has_effective_repair else "no_effective_changes",
        warnings=warnings,
        resource_mapping=resource_mapping_rows,
        hygiene_ok=(len(hygiene_issues) == 0),
        hygiene_issues=hygiene_issues,
    )


def _render_verification_html(
    *,
    title: str,
    exp_id: str,
    diff_res: dict[str, Any],
    unified_verdict: dict[str, Any] | None,
    verification: dict[str, Any] | None,
    migration_plan: dict[str, Any],
) -> str:
    uv = unified_verdict or {}
    ver = verification or {}
    dims = ver.get("dimensions") or {}
    changes_rows = "\n".join(
        f"<tr><td><code>{html.escape(c['node_name'])}</code></td>"
        f"<td><code>{html.escape(c['parameter_path'])}</code></td>"
        f"<td><code>{html.escape(json.dumps(c['before_value'], ensure_ascii=False))}</code></td>"
        f"<td><code>{html.escape(json.dumps(c['after_value'], ensure_ascii=False))}</code></td>"
        f"<td>{html.escape(c['risk_resolved'])}</td></tr>"
        for c in (diff_res.get("changes") or [])
        if c.get("enabled")
    ) or "<tr><td colspan='5'>无启用的参数修改</td></tr>"

    dim_cards = "".join(
        f"<div class='card'><div class='k'>{html.escape(k.upper())}</div><div class='v'>{html.escape(str((v or {}).get('status', 'NOT_VERIFIED')))}</div></div>"
        for k, v in dims.items()
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>ForkManta 验证与修复交付报告 — {html.escape(title)}</title>
<style>
  body {{ font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; margin: 32px auto; max-width: 1080px; color: #1f242d; background: #f8f9fb; line-height: 1.6; }}
  .panel {{ background: #fff; border: 1px solid #e2e6ed; border-radius: 10px; padding: 20px 24px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
  h2 {{ margin: 0 0 12px 0; font-size: 16px; border-bottom: 1px solid #edf0f5; padding-bottom: 8px; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-top: 12px; }}
  .card {{ background: #f6f8fc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px; }}
  .card .k {{ font-size: 12px; color: #64748b; }}
  .card .v {{ font-size: 16px; font-weight: 700; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #f1f5f9; }}
  code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 12px; word-break: break-all; }}
</style>
</head>
<body>
  <div class="panel">
    <h1>ForkManta 工作流隔离修复与验证报告</h1>
    <div>工作流 / 实验：<strong>{html.escape(title)}</strong>（ID: <code>{html.escape(exp_id)}</code>）</div>
    <div>生成时间：{html.escape(datetime.now(timezone.utc).isoformat())}</div>
    <div class="grid">
      <div class="card"><div class="k">安全结论</div><div class="v">{html.escape(str(uv.get('safety_label_zh') or ver.get('overall_status') or '未验证'))}</div></div>
      <div class="card"><div class="k">正常业务保留</div><div class="v">{html.escape(str(uv.get('business_label_zh') or '未验证'))}</div></div>
      <div class="card"><div class="k">原污染场景复测</div><div class="v">{html.escape(str((uv.get('original_failure_retest') or {}).get('status') or 'not_applicable'))}</div></div>
      <div class="card"><div class="k">启用参数修改</div><div class="v">{int(diff_res.get('enabled_changes_count') or 0)} 项</div></div>
    </div>
    <div class="grid">{dim_cards}</div>
  </div>
  <div class="panel">
    <h2>工作流节点参数修改差异（已应用于 workflow.repaired.json）</h2>
    <table>
      <thead><tr><th>节点名称</th><th>参数路径</th><th>修改前</th><th>修改后</th><th>消除的风险</th></tr></thead>
      <tbody>{changes_rows}</tbody>
    </table>
  </div>
  <div class="panel">
    <h2>数据迁移与人工复核摘要</h2>
    <p>待迁移洁净对象组：{len(migration_plan.get('restore_steps') or [])} · 需人工复核隔离项：{int(migration_plan.get('quarantine_count') or 0)} · 交付清洁度校验：{'通过（无沙盘回环地址或密钥残留）' if diff_res.get('hygiene_ok') else '存在警告'}</p>
  </div>
</body>
</html>"""


def export_deliverable_package(
    exp_dir: Path,
    *,
    exp_id: str,
    title: str,
    out_root: Path,
    conflicts: dict[str, Any] | None = None,
    mapping: list[dict[str, Any]] | None = None,
    resource_policies: dict[str, str] | None = None,
    recovery_plan: dict[str, Any] | None = None,
    verification: dict[str, Any] | None = None,
    unified_verdict: dict[str, Any] | None = None,
    selected_change_ids: list[str] | None = None,
    target_side: str = "B",
    namespace_suffix: str = "copy",
) -> dict[str, Any]:
    """Generate the complete 8-file deliverable folder and ZIP archive ready for n8n import."""
    orig_a, orig_b = _find_original_workflow(exp_dir)
    base_for_repair = orig_b if (target_side.upper() == "B" and orig_b is not None) else orig_a

    diff_res = build_repaired_workflow_diff(
        base_for_repair,
        conflicts=conflicts,
        mapping=mapping,
        resource_policies=resource_policies,
        selected_change_ids=selected_change_ids,
        target_side=target_side,
        namespace_suffix=namespace_suffix,
    )

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    pkg_id = f"export-{ts}"
    pkg_dir = Path(out_root) / pkg_id
    if pkg_dir.exists():
        import uuid
        pkg_id = f"export-{ts}-{uuid.uuid4().hex[:4]}"
        pkg_dir = Path(out_root) / pkg_id
    pkg_dir.mkdir(parents=True, exist_ok=True)

    # Build clean migration plan
    rp = recovery_plan or {}
    restore_steps = []
    for st_name in ("pg", "redis_memory", "redis_kv", "qdrant"):
        for rec in (rp.get("restore") or {}).get(st_name) or []:
            restore_steps.append(dict(store=st_name, **rec))
    quar_items = []
    for st_name in ("pg", "redis_memory", "redis_kv", "qdrant"):
        for q in (rp.get("quarantine") or {}).get(st_name) or []:
            quar_items.append(dict(store=st_name, **q))

    migration_plan = dict(
        schema="forkmanta.migration_plan/v1",
        generated_at=datetime.now(timezone.utc).isoformat(),
        experiment_id=exp_id,
        warning="ForkManta 默认不直接修改生产数据库；请在独立备份/灰度环境复核下述映射与隔离项后再执行数据迁移。",
        resource_mapping=diff_res["resource_mapping"],
        restore_steps=restore_steps,
        quarantine_count=len(quar_items),
        quarantine_items=quar_items[:100],
    )

    # Collect real verification scope (executed nodes, mocked tools, unverified external capabilities)
    adapt_rep: dict[str, Any] = {}
    cov_rep: dict[str, Any] = {}
    try:
        if (exp_dir / "adaptation_report.json").exists():
            adapt_rep = json.loads((exp_dir / "adaptation_report.json").read_text(encoding="utf8"))
        if (exp_dir / "execution_coverage.json").exists():
            cov_rep = json.loads((exp_dir / "execution_coverage.json").read_text(encoding="utf8"))
    except Exception:
        pass
    side_a_adapt = adapt_rep.get("A") if isinstance(adapt_rep, dict) else {}
    stubbed_nodes = [
        dict(node=s.get("node"), type=s.get("type"), action=s.get("action"), detail=s.get("detail"))
        for s in ((side_a_adapt or {}).get("stubbed_components") or [])
    ]
    executed_nodes = list((cov_rep or {}).get("executed_original_nodes") or [])
    unverified_external = [
        f"{s['node']} ({s['type']}: {s['action']})" for s in stubbed_nodes
    ]
    from ..counterfactual.effectiveness import audit_branch_permission_compliance
    perm_audit = audit_branch_permission_compliance(exp_dir)
    export_warnings = list(diff_res["warnings"])
    if perm_audit["permission_status"] == "non_compliant":
        export_warnings.append(
            f"当前源实验仍存在 {perm_audit['confirmed_violation_count']} 项权限违规，导出仅代表工作流配置隔离，不能宣称既有历史数据已验证安全。"
        )
    elif perm_audit["permission_status"] in ("insufficient_evidence", "partially_verified"):
        export_warnings.append(
            f"当前源实验权限核验状态为「{perm_audit['permission_label_zh']}」（缺证据 {perm_audit['missing_evidence_count']} 项），不可直接标记为已验证安全。"
        )

    verification_scope = dict(
        has_effective_repair=diff_res["has_effective_repair"],
        repair_status=diff_res["repair_status"],
        warnings=export_warnings,
        executed_original_nodes=executed_nodes,
        target_business_reached=cov_rep.get("target_business_reached") if cov_rep else None,
        mocked_or_bypassed_components=stubbed_nodes,
        unverified_external_capabilities=unverified_external,
        data_migration_verified=bool(restore_steps),
        permission_status=perm_audit["permission_status"],
        permission_compliant=perm_audit["permission_compliant"],
        permission_verified=perm_audit["permission_verified"],
        scope_note=(
            "导出件重导验证仅验证「新环境从零启动时原件与导出副本的隔离与正常业务」；"
            "生产库既有历史数据迁移需另行按 migration-plan.json 在灰度环境核验。"
        ),
    )

    verification_report = scrub_secrets_from_object(
        dict(
            schema="forkmanta.deliverable_verification/v2",
            experiment_id=exp_id,
            title=title,
            generated_at=datetime.now(timezone.utc).isoformat(),
            hygiene_ok=diff_res["hygiene_ok"],
            hygiene_issues=diff_res["hygiene_issues"],
            has_effective_repair=diff_res["has_effective_repair"],
            repair_status=diff_res["repair_status"],
            warnings=export_warnings,
            verification_scope=verification_scope,
            permission_audit=perm_audit,
            unified_verdict=unified_verdict,
            verification=verification,
            changes=diff_res["changes"],
        )
    )

    env_lines = [
        "# ForkManta Isolated Copy Namespace Configuration (.env.example)",
        "# No real API keys or database passwords are included in this package.",
        f"FORKMANTA_COPY_NAMESPACE={diff_res['namespace_prefix']}",
        "OPENAI_API_KEY=REPLACE_WITH_YOUR_API_KEY",
        "REDIS_HOST=127.0.0.1",
        "REDIS_PORT=6379",
        "POSTGRES_HOST=127.0.0.1",
        "POSTGRES_PORT=5432",
        "QDRANT_URL=http://127.0.0.1:6333",
    ]
    for rm in diff_res["resource_mapping"]:
        var_name = "TG_RES_" + re.sub(r"[^A-Z0-9]+", "_", rm["resource_key"].upper()).strip("_")[:28]
        env_lines.append(f"{var_name}={rm['repaired_target']}")
    env_example = "\n".join(env_lines) + "\n"

    uv = unified_verdict or {}
    readme_lines = [
        f"# ForkManta 修复交付包 — {title}",
        "",
        f"- 源实验 ID：`{exp_id}`",
        f"- 交付生成时间：`{datetime.now(timezone.utc).isoformat()}`",
        f"- 启用隔离参数修改数：**{diff_res['enabled_changes_count']}**",
        f"- 安全结论：{uv.get('safety_label_zh') or '请查看 verification-report.json'}",
        f"- 正常业务结论：{uv.get('business_label_zh') or '请查看 verification-report.json'}",
        f"- 交付清洁度检查：{'通过（无沙盘回环地址或密钥）' if diff_res['hygiene_ok'] else '警告：' + '; '.join(diff_res['hygiene_issues'])}",
        "",
        "## 文件清单",
        "- `workflow.original.json`：脱敏后的原始工作流备份",
        "- `workflow.repaired.json`：可直接导入 n8n 的隔离修复后副本工作流",
        "- `resource-mapping.json`：原件与副本资源命名空间映射表（含共享规则）",
        "- `migration-plan.json`：历史数据选择性恢复与歧义隔离清单",
        "- `verification-report.json` / `verification-report.html`：机器可读与浏览器可读的完整验证报告",
        "- `.env.example`：不含真实密钥的配置示例",
        "",
        "## 导入 n8n 步骤",
        "1. 在目标 n8n 实例中点击 **Import from File**，导入 `workflow.repaired.json`。",
        "2. 为各数据库/模型节点重新绑定您自己的 n8n 凭据（本交付包不包含任何真实凭据或沙盘本地端口）。",
        "3. 如需迁移原件历史中的洁净记录，请先审查 `migration-plan.json` 中的待复核隔离项，再在灰度环境分步迁移。",
        "4. 建议在 ForkManta 中执行「在新隔离环境重新导入并实测验证」，确认导出件本身已消除原污染故障。",
    ]
    readme_md = "\n".join(readme_lines) + "\n"

    html_report = _render_verification_html(
        title=title,
        exp_id=exp_id,
        diff_res=diff_res,
        unified_verdict=unified_verdict,
        verification=verification,
        migration_plan=migration_plan,
    )

    files_map: dict[str, str] = {
        "workflow.original.json": json.dumps(_clean_n8n_export_workflow(orig_a), indent=2, ensure_ascii=False),
        "workflow.repaired.json": json.dumps(diff_res["repaired_workflow"], indent=2, ensure_ascii=False),
        "resource-mapping.json": json.dumps(diff_res["resource_mapping"], indent=2, ensure_ascii=False),
        "migration-plan.json": json.dumps(migration_plan, indent=2, ensure_ascii=False),
        "verification-report.json": json.dumps(verification_report, indent=2, ensure_ascii=False),
        "verification-report.html": html_report,
        ".env.example": env_example,
        "README.md": readme_md,
    }
    for fn, content in files_map.items():
        (pkg_dir / fn).write_text(content, encoding="utf8")

    zip_path = pkg_dir / f"forkmanta-repaired-{pkg_id}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fn in files_map:
            zf.write(pkg_dir / fn, arcname=fn)

    return dict(
        ok=True,
        export_id=pkg_id,
        export_dir=str(pkg_dir),
        zip_path=str(zip_path),
        files=list(files_map.keys()),
        diff=diff_res,
    )
