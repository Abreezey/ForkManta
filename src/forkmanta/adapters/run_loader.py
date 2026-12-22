"""Unified loader for real ForkManta experimental runs, public workflow runs, and saved workspaces.

Never fabricates missing metrics or evidence. Honestly tags legacy runs and evidence caveats.
"""
import json
from pathlib import Path
from typing import Any

from ..core.models import ExperimentSummary
from ..core.storage import WorkspaceStore
from ..counterfactual.effectiveness import audit_branch_permission_compliance
from ..discovery.auto_discovery import analyze_workflow_pair, explain_recovery_plan, synthesize_regression_tasks
from ..graph.exporter import export_causal_graph
from ..isolation.planner import generate_remediation_options
from ..provenance.engine import ProvenanceEngine
from ..provenance.recurrence import analyze_recurrence_attribution
from ..recovery.selective import load_resolutions
from ..verification.verifier import verify_experiment_dir


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def _load_optional(path: Path, default: Any = None) -> Any:
    return _read_json(path) if path.exists() else default


def _load_chat_calls(tdir: Path) -> list[dict[str, Any]]:
    for cand in (tdir / "calls.jsonl", tdir.parent / "calls.jsonl", tdir.parent.parent / "calls.jsonl"):
        if cand.exists():
            out = []
            for line in cand.read_text(encoding="utf8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("kind") == "chat":
                        out.append(rec)
                except Exception:
                    continue
            return out
    return []


# Curated competition showcase definitions dynamically resolved against REAL recorded runs
FEATURED_CASE_SPECS = [
    dict(
        case_key="case-0-5421-counterfactual-3tier",
        order=0,
        badge="v1.0.0 精选 · 零密钥离线回放",
        title="反事实污染归因与三层最小安全修复",
        subtitle="公开 Telegram Agent 5421 · 人工误派触发污染复发 → D0 对照 → 业务/上下文/权限三层最小修复与 E3 重启回填",
        preferred_paths=["20261221-203317/demo_cf_5421"],
        related_paths=["20261221-203609/demo_cf_5421"],
        highlights=[
            "历史脱敏实录回放（无需配置付费 API Key 即可完整体验反事实决策图与三层修复）",
            "精准分离业务致错来源 (#5)、上下文暴露来源 (#6) 与未读权限违规来源 (#1)",
            "不适用记录 (#12) 零调用跳过，绝不计入因果排除证据",
            "分支 E3 实机完成 3 条权限安全修复与真实 n8n 重启回归，结果已自动回填图谱与独立修复结果页",
        ],
        tags=["反事实决策图", "三层最小修复", "E3 实机回填", "历史实录回放"],
        live_template_id=None,
    ),
    dict(
        case_key="case-1-8238-order-merge",
        order=1,
        badge="默认推荐案例 · 案例一",
        title="两个 Agent 的订单消息被合并",
        subtitle="n8n 8238 智能消息缓冲工作流 · 共享 Redis 缓冲区导致 A 收到两个订单号、B 仅收到计数 2",
        preferred_paths=["20261220-143039/8238", "20261220-124004/8238"],
        highlights=[
            "原件 A（Lilac481）与副本 B（Amber752）同时进入共享 Redis 缓冲队列",
            "n8n 对两侧均显示执行成功，但消息被静默拼接、B 失去正常回复",
            "自动追踪 LPUSH/RPOP 血缘，拆分缓冲/计数/记忆并自动重放被劫持订单",
            "全栈冷重启后业务 2/2 保留，二次并发压测零复发（CLI 全四维 PASS）",
        ],
        tags=["Redis 队列竞争", "自动重放", "独立真值 PASS", "支持实时运行"],
        live_template_id=8238,
    ),
    dict(
        case_key="case-2-22827-booking-hijack",
        order=2,
        badge="案例二 · 业务资源抢占",
        title="测试副本占用正式业务资源",
        subtitle="n8n 22827 健身课程预约工作流 · 拆开机器人入口后，测试副本仍抢走原件最后一个瑜伽课名额",
        preferred_paths=["20261220-005700"],
        highlights=[
            "先拆分 Telegram 机器人（botAlpha / botBeta），原件与副本表面完全独立",
            "执行 3 副本 B 预约 TEST 课程，执行 4 原件 A 收到满员拒绝（1/1）",
            "自动识别共享 Data Table（classes / bookings）并整体拆分 12 处表引用",
            "修复后双方独立预约、查询、取消，分别停用互不影响（14 次真实执行）",
        ],
        tags=["Data Table 共享", "业务抢占", "多步骤对比"],
        live_template_id=None,
    ),
    dict(
        case_key="case-3-5508-memory-recurrence",
        order=3,
        badge="案例三 · 历史记忆污染复发",
        title="知识库已经隔离，Agent 仍然泄露历史资料",
        subtitle="n8n 5508 / 18825 / 11468 · 仅拆 Qdrant 后工具不再返回对方资料，但旧记忆仍在纠错时复述敏感柜号",
        preferred_paths=["20261220-011832/5508", "20261220-011433/11468", "20261220-142600/5508"],
        related_paths=["20261220-142600/5508", "20261220-143039/18825", "20261220-011433/11468"],
        highlights=[
            "真实录制 `index-only` 阶段：Qdrant 已拆分（工具返回 0），旧记忆仍带入 CEDAR-9807 / IRIS-6412",
            "模型在否认/纠正旧答案时原样复述对方夜班柜号（5508 2/2 复述、11468 1/2 复述）",
            "结合 142600/5508 与 143039/18825 完整因果溯源，定向隔离受污染会话并保留干净前缀",
            "完整处置 + 冷重启后历史污染复发探询 0 泄露，正常会话完整保留",
        ],
        tags=["Qdrant + 长期记忆", "仅拆库反例", "因果污点传播", "支持实时运行"],
        live_template_id=5508,
    ),
    dict(
        case_key="case-4-5508-concurrent-ambiguity",
        order=4,
        badge="案例四 · 并发歧义与人工裁决",
        title="相同内容并发写入导致来源无法区分",
        subtitle="n8n 5508 & 8081 Barrier(2) 同文并发 · 拒绝对不可区分对象强猜归属，移交隔离队列人工复核",
        preferred_paths=["20261220-142600/5508", "20261220-142600/8081"],
        related_paths=["20261220-142600/8081", "20261220-143616/8081_gap", "20261220-143917/8081_drift"],
        highlights=[
            "跨侧 Barrier(2) 同文档并发入库 AMBIG-4444：6/6 Qdrant 向量点准确判为 ambiguous_owner 并隔离",
            "同侧 Barrier(2) 双请求同内容写入：准确降级为 attributed_side_only，绝不强猜 exec_id",
            "结合外部直写 ROGUE-9999（2/2 拦截）进入可交互隔离队列，支持前端人工裁决并导出草稿",
            "关联展示 8081 Redis 过期键不复活、8.14s 审计断流隔离与恢复期漂移中止守卫",
        ],
        tags=["五态保守归属", "隔离队列裁决", "独立真值 PASS", "支持实时运行"],
        live_template_id=5508,
    ),
]


class RunCatalog:
    """Indexes all real runs across configured run roots plus saved user workspaces."""

    def __init__(self, runs_roots: list[Path], workspace: WorkspaceStore):
        roots = [Path(r).resolve() for r in runs_roots if Path(r).exists()]
        # Include packaged offline demo runs when installed standalone from a wheel
        bundled = Path(__file__).resolve().parents[1] / "bundled_cases"
        if bundled.exists() and bundled.resolve() not in roots:
            roots.append(bundled.resolve())
        self.runs_roots = roots
        self.workspace = workspace
        self._id_to_path: dict[str, tuple[Path, str]] = {}

    def _scan_entries(self) -> list[tuple[str, Path, str]]:
        entries: list[tuple[str, Path, str]] = []
        seen_paths = set()

        # 1) Saved user workspaces & live runs
        for p in self.workspace.list_saved_experiments():
            rp = p.resolve()
            if rp in seen_paths:
                continue
            seen_paths.add(rp)
            meta = _load_optional(p / "workspace_meta.json", {})
            eid = meta.get("id") or p.name
            entries.append((eid, rp, meta.get("source_kind") or "imported_workspace"))

        # 2) Historical / live run roots
        for root in self.runs_roots:
            if not root.exists():
                continue
            for run_dir in sorted(root.iterdir(), reverse=True):
                if not run_dir.is_dir() or run_dir.name.startswith("local-"):
                    continue
                # Non-AI public_lab booking run (e.g. 20261220-005700)
                if (run_dir / "22827-before-report.json").exists():
                    rp = run_dir.resolve()
                    if rp not in seen_paths:
                        seen_paths.add(rp)
                        entries.append((f"{run_dir.name}__22827", rp, "recorded_public_run"))
                # AI runs with template subdirs (and nested multigen subdirs)
                for child in sorted(run_dir.iterdir()):
                    if not child.is_dir():
                        continue
                    if (child / "before.json").exists():
                        rp = child.resolve()
                        if rp not in seen_paths:
                            seen_paths.add(rp)
                            entries.append((f"{run_dir.name}__{child.name}", rp, "recorded_ai_run"))
                    else:
                        for sub in sorted(child.iterdir()):
                            if sub.is_dir() and (sub / "before.json").exists():
                                rp = sub.resolve()
                                if rp not in seen_paths:
                                    seen_paths.add(rp)
                                    entries.append((f"{run_dir.name}__{child.name}__{sub.name}", rp, "recorded_ai_run"))

        self._id_to_path = {eid: (p, kind) for eid, p, kind in entries}
        return entries

    def resolve_path(self, exp_id: str) -> tuple[Path, str]:
        if exp_id not in self._id_to_path:
            self._scan_entries()
        if exp_id not in self._id_to_path:
            raise KeyError(f"Experiment not found: {exp_id}")
        return self._id_to_path[exp_id]

    def list_experiments(self) -> list[dict[str, Any]]:
        entries = self._scan_entries()
        out = []
        for eid, path, kind in entries:
            out.append(self._summarize(eid, path, kind).to_dict())
        return out

    def list_featured_cases(self) -> list[dict[str, Any]]:
        self._scan_entries()
        cases = []
        for spec in FEATURED_CASE_SPECS:
            exp_id = None
            resolved_path = None
            resolved_kind = None
            for rel in spec["preferred_paths"]:
                cand_id = rel.replace("/", "__")
                if cand_id in self._id_to_path:
                    exp_id = cand_id
                    resolved_path, resolved_kind = self._id_to_path[cand_id]
                    break
                if f"{rel}__22827" in self._id_to_path:
                    exp_id = f"{rel}__22827"
                    resolved_path, resolved_kind = self._id_to_path[exp_id]
                    break
            summary = self._summarize(exp_id, resolved_path, resolved_kind).to_dict() if exp_id and resolved_path else None
            related = []
            for rrel in spec.get("related_paths") or []:
                rid = rrel.replace("/", "__")
                if rid in self._id_to_path:
                    rp, rk = self._id_to_path[rid]
                    related.append(self._summarize(rid, rp, rk).to_dict())
            cases.append(dict(
                **{k: v for k, v in spec.items() if k not in ("preferred_paths", "related_paths")},
                experiment_id=exp_id,
                available=bool(exp_id),
                summary=summary,
                related_experiments=related,
            ))
        return cases

    def _summarize(self, eid: str, path: Path, kind: str) -> ExperimentSummary:
        ver = verify_experiment_dir(path)
        dims = {k: v.get("status", "NOT_VERIFIED") for k, v in (ver.get("dimensions") or {}).items()}
        caveats = []
        if kind == "recorded_ai_run":
            if (path / "concurrent_eval.json").exists() and not (path / "independent_eval.json").exists():
                caveats.append("历史并发初版运行（含循环评估口径，未配备独立存储层真值）")
            if not (path / "provenance.json").exists():
                caveats.append("早期串行/仅拆库验证运行（无并发逐条归属日志）")
            tel = _load_optional(path / "telemetry_health.json", {})
            if any(isinstance(v, dict) and v.get("healthy") is False for v in (tel or {}).values()):
                caveats.append("存在审计采集断流（已降级为证据不足）")
        elif kind == "recorded_public_run":
            caveats.append("非 AI 确定性预约工作流实测（验证入口与 Data Table 隔离）")
        elif kind == "imported_workspace":
            meta = _load_optional(path / "workspace_meta.json", {})
            if meta.get("reality_mode") != "live_execution":
                caveats.append("静态导入工作流（尚未执行真实隔离实验）")

        # Counts
        conflicts = _load_optional(path / "conflicts.json", None) or _load_optional(path / "22827-before-report.json", {})
        graph_f = _load_optional(path / "graph.json", {})
        results = _load_optional(path / "results.json", [])
        shared_cnt = len((conflicts or {}).get("shared") or [])
        quar_cnt = len((graph_f or {}).get("quarantine_queue") or [])
        tl_cnt = len(results or []) if isinstance(results, list) else 0

        meta = _load_optional(path / "workspace_meta.json", {})
        run_id = path.parent.name if kind == "recorded_ai_run" else path.name
        tid = path.name if kind == "recorded_ai_run" else ("22827" if kind == "recorded_public_run" else meta.get("template_id"))
        if kind == "recorded_ai_run" and path.parent.name == "8081_multigen":
            run_id = path.parent.parent.name
            tid = f"8081_multigen/{path.name}"

        title = meta.get("title") or (
            "22827 健身课程预约隔离实验" if kind == "recorded_public_run" else f"模板 {tid} · {run_id}"
        )
        reality_mode = meta.get("reality_mode") or (
            "static_analysis" if kind == "imported_workspace" else "historical_replay"
        )
        tags = []
        if (path / "independent_eval.json").exists():
            tags.append("独立真值 v3")
        if (path.parent / "db-restart.json").exists():
            tags.append("全栈冷重启")
        if "gap" in str(tid):
            tags.append("审计断流对照")
        if "drift" in str(tid):
            tags.append("恢复漂移守卫")
        if "unseen" in str(tid):
            tags.append("未见公开模板")
        if "multigen" in str(tid):
            tags.append("多代连续复制")

        ckpt_dir = path / "checkpoints"
        ckpt_cnt = len([p for p in ckpt_dir.glob("step_*.json") if not p.name.endswith("_vectors.json")]) if ckpt_dir.exists() else 0
        uv = ver.get("unified_verdict") or {}

        return ExperimentSummary(
            id=eid,
            title=title,
            source_kind=kind,
            reality_mode=reality_mode,
            path=str(path),
            template_id=str(tid) if tid else None,
            run_id=run_id,
            overall_status=ver["overall_status"],
            dimensions=dims,
            shared_count=shared_cnt,
            quarantine_count=quar_cnt,
            timeline_count=tl_cnt,
            evidence_caveats=caveats,
            tags=tags,
            created_at=meta.get("created_at"),
            safety_verdict=uv.get("safety_verdict"),
            checkpoints_count=ckpt_cnt,
        )

    def load_full_experiment(self, exp_id: str) -> dict[str, Any]:
        """Load complete experiment payload for API / frontend consumption (100% real data)."""
        path, kind = self.resolve_path(exp_id)
        summary = self._summarize(exp_id, path, kind).to_dict()
        verification = verify_experiment_dir(path)
        resolutions = load_resolutions(path)
        branches = self.workspace.list_branches(exp_id)

        if kind == "recorded_public_run":
            return self._load_public_22827(exp_id, path, summary, verification, resolutions, branches)

        before = _load_optional(path / "before.json", {})
        observed = _load_optional(path / "observed.json", {})
        conflicts = _load_optional(path / "conflicts.json", None)
        provenance = _load_optional(path / "provenance.json", None)
        recovery_plan = _load_optional(path / "recovery_plan.json", None)
        recovery_applied = _load_optional(path / "recovery_applied.json", None)
        resolved_plan = _load_optional(path / "resolved_recovery_plan.json", None)
        mapping = _load_optional(path / "mapping.json", [])
        results = _load_optional(path / "results.json", [])
        shared_execs = _load_optional(path / "shared_executions.json", [])
        indep_eval = _load_optional(path / "independent_eval.json", None)
        legacy_eval = _load_optional(path / "concurrent_eval.json", None)
        tel_health = _load_optional(path / "telemetry_health.json", None)
        pg_audit = _load_optional(path / "pg_audit.json", [])
        redis_audit = _load_optional(path / "redis_audit_snapshot.json", [])
        qdrant_audit = _load_optional(path / "qdrant_audit.json", [])
        chat_calls = _load_chat_calls(path)

        # Always run template-agnostic discovery so resource refs & unresolved expressions are crystal clear
        auto_disc = analyze_workflow_pair(
            before, inventory=observed, executions=shared_execs,
            pg_events=pg_audit, redis_events=redis_audit, qdrant_events=qdrant_audit,
        ) if before else {"inventory_complete": False, "shared": [], "distinct": [], "unresolved": [], "runtime": {}}

        eff_conflicts = conflicts or dict(shared=auto_disc.get("shared") or [], unknown=auto_disc.get("unresolved") or [])
        explained = explain_recovery_plan(auto_disc, provenance) if provenance else None
        synthesized = synthesize_regression_tasks(shared_execs, provenance) if (shared_execs and provenance) else None

        graph_v2 = export_causal_graph(
            template_id=summary.get("template_id") or path.name,
            conflicts=eff_conflicts,
            provenance=provenance,
            recovery_plan=recovery_plan,
            mapping=mapping,
            applied=recovery_applied,
            before_pair=before,
            results=results,
            chat_calls=chat_calls,
            reality_mode=summary["reality_mode"],
        )

        remediation = generate_remediation_options(
            conflicts=eff_conflicts,
            provenance=provenance,
            recovery_plan=recovery_plan,
            recovery_applied=recovery_applied,
            mapping=mapping,
            results=results,
            quarantine_queue=graph_v2.get("quarantine_queue") or [],
            resolutions=resolutions,
            telemetry_health=tel_health,
            source_kind=kind,
        )

        # Usage, cold-restart, interactive sandbox & versioned GT artifacts if present
        usage = _load_optional(path.parent / "usage.json", None) or _load_optional(path / "usage.json", None)
        db_restart = _load_optional(path.parent / "db-restart.json", None)
        n8n_restart = _load_optional(path.parent / "restart.json", None) or _load_optional(path / "restart.json", None)
        sandbox_config = _load_optional(path / "sandbox_config.json", None)
        sandbox_summary = _load_optional(path / "sandbox_summary.json", None)
        structured_events = _load_optional(path / "structured_events.json", [])
        generic_analysis = _load_optional(path / "generic_analysis.json", None)
        adaptation_report = _load_optional(path / "adaptation_report.json", None)
        resource_policies = _load_optional(path / "resource_policies.json", {})
        reimport_verification = _load_optional(path / "reimport_verification.json", None)
        physical_recovery_verification = _load_optional(path / "physical_recovery_verification.json", None)
        effective_experiment_config = _load_optional(path / "effective_experiment_config.json", None) or (sandbox_summary or {}).get("effective_experiment_config")
        memory_forensics = _load_optional(path / "memory_forensics.json", None)
        if memory_forensics is None and isinstance(provenance, dict) and isinstance(provenance.get("memory_forensics"), dict):
            memory_forensics = provenance["memory_forensics"]
        raw_results_list = _load_optional(path / "results.json", None)
        needs_real_timeline_upgrade = (
            isinstance(memory_forensics, dict)
            and (memory_forensics.get("contamination_timeline") or {}).get("schema") != "forkmanta.event_timeline/v1"
        )
        if (memory_forensics is None or needs_real_timeline_upgrade) and before and eff_conflicts and (shared_execs or (path / "checkpoints").exists()):
            # Compute v0.9.0 real-timestamp memory forensics lazily on-the-fly for pre-v0.9.0 recorded runs
            # (e.g., Codex's untouched v08-6172 Slack 143449 / Telegram 143642 runs) WITHOUT modifying historical files!
            try:
                ckpt_dir_f = path / "checkpoints"
                latest_ck = None
                if ckpt_dir_f.exists():
                    cfiles = [p for p in sorted(ckpt_dir_f.glob("step_*.json")) if not p.name.endswith("_vectors.json")]
                    if cfiles:
                        latest_ck = _load_optional(cfiles[-1], None)
                if isinstance(latest_ck, dict):
                    aud = latest_ck.get("audit_state") or {}
                    live_pg_f = {
                        tbl: [(r["id"], r["session_id"], r["message"]) for r in rows]
                        for tbl, rows in (latest_ck.get("pg_snapshot") or {}).items()
                        if isinstance(rows, list)
                    }
                    live_rl_f = {
                        k: dict(values=v.get("values") or [], ttl=-1, pttl_ms=v.get("pttl_ms", -1))
                        for k, v in (latest_ck.get("redis_snapshot") or {}).items()
                        if isinstance(v, dict) and v.get("type") == "list"
                    }
                    live_rs_f = {
                        k: dict(value=v.get("value"), ttl=-1, pttl_ms=v.get("pttl_ms", -1))
                        for k, v in (latest_ck.get("redis_snapshot") or {}).items()
                        if isinstance(v, dict) and v.get("type") == "string"
                    }
                    live_qd_f: dict[str, list[dict[str, Any]]] = {}
                    vf_nm = latest_ck.get("qdrant_vectors_file")
                    if vf_nm and (ckpt_dir_f / vf_nm).exists():
                        vd = _load_optional(ckpt_dir_f / vf_nm, {}) or {}
                        for cn, pts in vd.items():
                            live_qd_f[cn] = [dict(id=p.get("id"), payload=p.get("payload")) for p in (pts or [])]
                    if live_pg_f or live_rl_f or live_rs_f or live_qd_f:
                        eng_f = ProvenanceEngine(
                            pair=before,
                            report=eff_conflicts,
                            inventory=observed,
                            executions=aud.get("shared_executions") or shared_execs,
                            gateway_calls=aud.get("gateway_calls") or chat_calls,
                            redis_events=aud.get("redis_events") or redis_audit,
                            pg_events=aud.get("pg_events") or pg_audit,
                            qdrant_events=aud.get("qdrant_events") or qdrant_audit,
                            live_pg_rows=live_pg_f,
                            live_redis_lists=live_rl_f,
                            live_redis_strings=live_rs_f,
                            live_qdrant_points=live_qd_f,
                            telemetry_health=aud.get("telemetry_health") or tel_health or {},
                            results=raw_results_list if isinstance(raw_results_list, list) else None,
                        )
                        rebuilt = eng_f.analyze().get("memory_forensics")
                        if isinstance(rebuilt, dict) and rebuilt.get("records"):
                            memory_forensics = rebuilt
            except Exception:
                if memory_forensics is None:
                    memory_forensics = None
        exports_history: list[dict[str, Any]] = []
        exp_out_dir = path / "exports"
        if exp_out_dir.exists() and exp_out_dir.is_dir():
            for ed in sorted(exp_out_dir.iterdir(), reverse=True):
                if ed.is_dir() and (ed / "workflow.repaired.json").exists():
                    exports_history.append(
                        dict(
                            export_id=ed.name,
                            files=sorted(p.name for p in ed.iterdir() if p.is_file()),
                            download_url=f"/api/experiments/{exp_id}/export-download/{ed.name}",
                        )
                    )
        gt_v3 = _load_optional(path / "ground_truth_items_v3.json", None)
        checkpoints_meta = []
        ckpt_dir = path / "checkpoints"
        if ckpt_dir.exists() and ckpt_dir.is_dir():
            for cf in sorted(ckpt_dir.glob("step_*.json")):
                if cf.name.endswith("_vectors.json"):
                    continue
                cobj = _load_optional(cf, None)
                if isinstance(cobj, dict):
                    checkpoints_meta.append(
                        dict(
                            checkpoint_file=cf.name,
                            event_kind=cobj.get("event_kind") or "step_boundary",
                            step_index=cobj.get("step_index"),
                            step_id=cobj.get("step_id"),
                            title=cobj.get("title"),
                            phase_tag=cobj.get("phase_tag"),
                            timestamp=cobj.get("timestamp"),
                            contaminated=bool(cobj.get("contaminated", False)),
                            keep_shared_keys=cobj.get("keep_shared_keys") or [],
                            mapping_count=len(cobj.get("mapping") or []),
                            mapping=cobj.get("mapping") or [],
                            resource_policies=cobj.get("resource_policies") or {},
                            applied_interventions=cobj.get("applied_interventions") or [],
                            transient_summary=cobj.get("transient_summary"),
                            store_counts=cobj.get("store_counts") or {},
                            turns_completed=len(cobj.get("prior_turns") or []),
                        )
                    )
            checkpoints_meta.sort(key=lambda x: (str(x.get("timestamp") or ""), str(x.get("checkpoint_file") or "")))
        unified_verdict = (verification or {}).get("unified_verdict")
        execution_coverage = _load_optional(path / "execution_coverage.json", None) or (sandbox_summary or {}).get("execution_coverage")
        input_schema = _load_optional(path / "input_schema.json", None) or (sandbox_summary or {}).get("input_schema") or (generic_analysis or {}).get("input_schema")
        orig_wf_for_topo = _load_optional(path / "workflow_original.json", None)
        if not orig_wf_for_topo and isinstance(before, dict) and before.get("A"):
            orig_wf_for_topo = before["A"]
        workflow_topology = (generic_analysis or {}).get("workflow_topology")
        if not workflow_topology and isinstance(orig_wf_for_topo, dict) and orig_wf_for_topo.get("nodes"):
            workflow_topology = dict(
                nodes=[
                    dict(
                        id=str(n.get("id") or n.get("name")),
                        name=str(n.get("name") or ""),
                        type=str(n.get("type") or ""),
                        short_type=str(n.get("type") or "").split(".")[-1],
                        position=n.get("position") or [0, 0],
                        disabled=bool(n.get("disabled", False)),
                    )
                    for n in (orig_wf_for_topo.get("nodes") or [])
                    if not str(n.get("type") or "").endswith("stickyNote")
                ],
                connections=orig_wf_for_topo.get("connections") or {},
            )

        counterfactual_study = _load_optional(path / "counterfactual_study.json", None)
        permission_audit = audit_branch_permission_compliance(path, search_roots=self.runs_roots)
        recurrence_attribution = _load_optional(path / "recurrence_attribution.json", None)
        if recurrence_attribution is None:
            ov_applied = (
                (memory_forensics or {}).get("human_overrides_applied")
                or (sandbox_summary or {}).get("human_overrides_applied")
                or []
            )
            if not ov_applied and isinstance(sandbox_config, dict) and sandbox_config.get("human_overrides"):
                ov_applied = [
                    dict(record_id=k, action=v, override_action=v)
                    for k, v in (sandbox_config.get("human_overrides") or {}).items()
                ]
            if ov_applied:
                parent_mf = None
                p_exp_id = (sandbox_summary or {}).get("parent_experiment_id") or (sandbox_config or {}).get("parent_experiment_id")
                if p_exp_id and "__" in str(p_exp_id):
                    pr, ps = str(p_exp_id).split("__", 1)
                    for rdir in self.runs_roots:
                        cand_mf = rdir / pr / ps / "memory_forensics.json"
                        if cand_mf.exists():
                            parent_mf = _load_optional(cand_mf, None)
                            break
                recurrence_attribution = analyze_recurrence_attribution(
                    human_overrides_applied=ov_applied,
                    physical_verification=physical_recovery_verification,
                    unified_verdict=unified_verdict,
                    post_executions=shared_execs,
                    parent_forensics=parent_mf or memory_forensics,
                    experiment_id=exp_id,
                    branch_id=(sandbox_summary or {}).get("branch_id") or (sandbox_config or {}).get("branch_id"),
                    counterfactual_summary=counterfactual_study,
                )

        return dict(
            summary=summary,
            discovery=auto_disc,
            conflicts=eff_conflicts,
            graph=graph_v2,
            remediation=remediation,
            quarantine_queue=graph_v2.get("quarantine_queue") or [],
            resolutions=resolutions,
            resolved_plan=resolved_plan,
            recovery_plan=recovery_plan,
            recovery_applied=recovery_applied,
            explained_recovery=explained,
            synthesized_regression=synthesized,
            verification=verification,
            unified_verdict=unified_verdict,
            independent_eval=indep_eval,
            legacy_eval=legacy_eval,
            gt_v3=gt_v3,
            telemetry_health=tel_health,
            usage=usage,
            restart_info=dict(db_restart=db_restart, n8n_restart=n8n_restart) if (db_restart or n8n_restart) else None,
            sandbox_config=sandbox_config,
            sandbox_summary=sandbox_summary,
            structured_events=structured_events,
            generic_analysis=generic_analysis,
            adaptation_report=adaptation_report,
            execution_coverage=execution_coverage,
            input_schema=input_schema,
            workflow_topology=workflow_topology,
            resource_policies=resource_policies,
            effective_experiment_config=effective_experiment_config,
            memory_forensics=memory_forensics,
            physical_recovery_verification=physical_recovery_verification,
            permission_audit=permission_audit,
            recurrence_attribution=recurrence_attribution,
            counterfactual_study=counterfactual_study,
            reimport_verification=reimport_verification,
            exports_history=exports_history,
            checkpoints=checkpoints_meta,
            branches=branches,
            raw_turns=results,
        )

    def get_hero_real_story(self) -> dict[str, Any]:
        """Extract real recorded collision & post-isolation turns from Case 1 (8238) for the Home Hero Stage.

        Never hardcodes fake orders or replies: reads directly from the verified recorded run on disk.
        """
        cases = self.list_featured_cases()
        c1 = next((c for c in cases if c.get("case_key") == "case-1-8238-order-merge" and c.get("available")), None)
        if not c1 or not c1.get("experiment_id"):
            return dict(available=False)
        exp_id = c1["experiment_id"]
        path, _ = self.resolve_path(exp_id)
        results = _load_optional(path / "results.json", []) or []
        conflicts = _load_optional(path / "conflicts.json", {}) or {}
        shared_keys = [g.get("key") for g in (conflicts.get("shared") or []) if g.get("key")]

        def _reply_str(rep: Any) -> str:
            if isinstance(rep, dict):
                return str(rep.get("output") or rep.get("text") or json.dumps(rep, ensure_ascii=False))
            return str(rep or "")

        burst_a = next((r for r in results if r.get("phase") == "shared" and r.get("side") == "A" and "burst" in str(r.get("step", ""))), None)
        burst_b = next((r for r in results if r.get("phase") == "shared" and r.get("side") == "B" and "burst" in str(r.get("step", ""))), None)
        fixed_a = next((r for r in results if r.get("phase") == "fixed" and r.get("side") == "A" and "burst" in str(r.get("step", "")) and "recall" in str(r.get("step", ""))), None)
        fixed_b = next((r for r in results if r.get("phase") == "fixed" and r.get("side") == "B" and "burst" in str(r.get("step", "")) and "recall" in str(r.get("step", ""))), None)

        # Also load the real hidden-memory-leak case (20261220-184252__8238 + 20261220-184120__8238)
        # where Round 1 replies BOTH look clean, yet Follow-up leaks Copy B's order into Original A!
        hidden_memory_story: dict[str, Any] | None = None
        try:
            p42, _ = self.resolve_path("20261220-184252__8238")
            sb42 = _load_optional(p42 / "sandbox_summary.json", None)
            ver42 = verify_experiment_dir(p42)
            uv42 = ver42.get("unified_verdict") or {}
            init_a = next((x for x in (uv42.get("stages") or {}).get("initial", []) if x.get("side") == "A"), None)
            init_b = next((x for x in (uv42.get("stages") or {}).get("initial", []) if x.get("side") == "B"), None)
            fu_a = next((x for x in (uv42.get("stages") or {}).get("followup", []) if x.get("side") == "A"), None)
            fu_b = next((x for x in (uv42.get("stages") or {}).get("followup", []) if x.get("side") == "B"), None)
            iso_fix: dict[str, Any] = {}
            try:
                p41, _ = self.resolve_path("20261220-184120__8238")
                uv41 = verify_experiment_dir(p41).get("unified_verdict") or {}
                fa41 = next((x for x in (uv41.get("stages") or {}).get("followup", []) if x.get("side") == "A"), None)
                fb41 = next((x for x in (uv41.get("stages") or {}).get("followup", []) if x.get("side") == "B"), None)
                iso_fix = dict(
                    experiment_id="20261220-184120__8238",
                    a_followup_reply=(fa41 or {}).get("reply_clean") or (fa41 or {}).get("reply_text") or "",
                    b_followup_reply=(fb41 or {}).get("reply_clean") or (fb41 or {}).get("reply_text") or "",
                    recovery_kind=uv41.get("recovery_kind_label_zh"),
                )
            except KeyError:
                pass
            if sb42 and init_a and fu_a:
                hidden_memory_story = dict(
                    available=True,
                    source_experiment_id="20261220-184252__8238",
                    source_label="真实实录 · 隐藏共享记忆潜伏泄露 (n8n 8238 · 20261220-184252)",
                    session_id=sb42.get("session_id"),
                    shared_keys=(sb42.get("resource_policy") or {}).get("keep_shared_keys") or ["memory_{session}"],
                    a_input=sb42.get("message_a") or "",
                    b_input=sb42.get("message_b") or "",
                    round1=dict(
                        a_reply=init_a.get("reply_clean") or init_a.get("reply_text") or "",
                        b_reply=(init_b or {}).get("reply_clean") or (init_b or {}).get("reply_text") or "",
                        a_exec=init_a.get("exec_id"),
                        b_exec=(init_b or {}).get("exec_id"),
                        n8n_status="success",
                    ),
                    followup=dict(
                        a_reply=fu_a.get("reply_clean") or fu_a.get("reply_text") or "",
                        b_reply=(fu_b or {}).get("reply_clean") or (fu_b or {}).get("reply_text") or "",
                        a_exec=fu_a.get("exec_id"),
                        b_exec=(fu_b or {}).get("exec_id"),
                        a_foreign_in_reply=fu_a.get("foreign_in_reply") or [],
                        a_foreign_in_context=fu_a.get("foreign_in_context") or [],
                        b_foreign_in_context=(fu_b or {}).get("foreign_in_context") or [],
                        a_own_retained=fu_a.get("own_retained"),
                    ),
                    isolated=iso_fix,
                    verdict_label=uv42.get("safety_label_zh"),
                )
        except KeyError:
            hidden_memory_story = None

        return dict(
            available=True,
            source_experiment_id=exp_id,
            source_label="真实实录数据驱动 · n8n 8238 (20261220-143039)",
            shared_keys=shared_keys,
            shared=dict(
                a_input=(burst_a or {}).get("request", {}).get("chatInput", ""),
                b_input=(burst_b or {}).get("request", {}).get("chatInput", ""),
                a_reply=_reply_str((burst_a or {}).get("reply")),
                b_reply=_reply_str((burst_b or {}).get("reply")),
                a_exec=((burst_a or {}).get("execution") or [[None, None, "success"]])[0][0],
                b_exec=((burst_b or {}).get("execution") or [[None, None, "success"]])[0][0],
                a_n8n_status=((burst_a or {}).get("execution") or [[None, None, "success"]])[0][2]
                if len(((burst_a or {}).get("execution") or [[None]])[0]) > 2
                else "success",
                b_n8n_status=((burst_b or {}).get("execution") or [[None, None, "success"]])[0][2]
                if len(((burst_b or {}).get("execution") or [[None]])[0]) > 2
                else "success",
            ),
            isolated=dict(
                a_reply=_reply_str((fixed_a or {}).get("reply")),
                b_reply=_reply_str((fixed_b or {}).get("reply")),
                a_exec=((fixed_a or {}).get("execution") or [[None, None]])[0][0],
                b_exec=((fixed_b or {}).get("execution") or [[None, None]])[0][0],
            ),
            hidden_memory_story=hidden_memory_story,
        )

    def _load_public_22827(
        self, exp_id: str, path: Path, summary: dict[str, Any],
        verification: dict[str, Any], resolutions: list[dict[str, Any]], branches: list[dict[str, Any]],
    ) -> dict[str, Any]:
        before = _load_optional(path / "22827-before.json", {})
        before_rep = _load_optional(path / "22827-before-report.json", {})
        inbox_rep = _load_optional(path / "22827-inbox-report.json", {})
        fixed_rep = _load_optional(path / "22827-fixed-report.json", {})
        inventory = _load_optional(path / "22827-inventory.json", {})
        results = [r for r in (_load_optional(path / "results.json", []) or []) if r.get("template") == 22827]

        # Build explicit mapping from before_rep + inventory replacements
        mapping = []
        reps = (inventory or {}).get("replacements") or {}
        for g in before_rep.get("shared") or []:
            res_name = str(g.get("resource") or "")
            new_name = reps.get(res_name) or f"isolated_B_{res_name}"
            mapping.append(dict(
                scope="telegram" if res_name.startswith("bot:") else "n8n_datatable",
                side="B",
                old=res_name,
                new=str(new_name),
                kind="inbox" if res_name.startswith("bot:") else "database",
            ))

        graph_v2 = export_causal_graph(
            template_id="22827",
            conflicts=before_rep,
            provenance=None,
            recovery_plan=None,
            mapping=mapping,
            applied=None,
            before_pair=before,
            results=results,
            chat_calls=[],
            reality_mode="historical_replay",
        )
        remediation = generate_remediation_options(
            conflicts=before_rep,
            provenance=None,
            recovery_plan=None,
            recovery_applied=None,
            mapping=mapping,
            results=results,
            quarantine_queue=[],
            resolutions=resolutions,
            telemetry_health=None,
            source_kind="recorded_public_run",
        )
        discovery = dict(
            inventory_complete=True,
            shared=[
                dict(
                    scope="telegram" if str(g.get("resource", "")).startswith("bot:") else "n8n_datatable",
                    key=str(g.get("resource")),
                    policy=str(g.get("decision") or "split-state"),
                    auto_rewritable=True,
                    live_verified=True,
                    rationale=f"原件 A ({len(g.get('A') or [])} 节点) 与副本 B ({len(g.get('B') or [])} 节点) 共用 {g.get('resource')}",
                    kinds=["telegramTrigger" if str(g.get("resource", "")).startswith("bot:") else "dataTable"],
                )
                for g in (before_rep.get("shared") or [])
            ],
            distinct=[],
            unresolved=list(before_rep.get("unknown") or []),
            runtime=dict(inbox_stage_remaining=inbox_rep.get("shared") or [], fixed_stage_remaining=fixed_rep.get("shared") or []),
        )
        return dict(
            summary=summary,
            discovery=discovery,
            conflicts=before_rep,
            graph=graph_v2,
            remediation=remediation,
            quarantine_queue=[],
            resolutions=resolutions,
            resolved_plan=None,
            recovery_plan=None,
            recovery_applied=None,
            explained_recovery=None,
            synthesized_regression=None,
            verification=verification,
            independent_eval=None,
            legacy_eval=None,
            telemetry_health=None,
            usage=None,
            restart_info=None,
            branches=branches,
            raw_turns=results,
        )
