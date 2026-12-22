"""Universal isolated execution & checkpointed branching runner for arbitrary n8n workflows (ForkManta v0.5.0).

Zero hardcoded template IDs. Boots ONLY the databases and gateways required by the uploaded
workflow, preserves original user JSON untouched, executes real Original A and Copy B in native
n8n, supports live pause/step/resume, checkpoint-inherited counterfactual branching, automatic
original-failure retest, and real service restart verification.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from typing import Any
from urllib import request

from ..adapters.n8n_trace import read_executions
from ..core.verdict import evaluate_lifecycle_verdict, extract_business_facts
from ..discovery.auto_discovery import (
    analyze_workflow_pair,
    explain_recovery_plan,
    synthesize_regression_tasks,
)
from ..discovery.resources import discover, inspect
from ..graph._v1_export import build_provenance_graph
from ..provenance.engine import ProvenanceEngine
from ..runtime.checkpoint import (
    _grant_pg_table_and_sequence,
    apply_intervention_at_checkpoint,
    apply_partial_workflow_rewrite,
    capture_checkpoint,
    hydrate_stores_from_checkpoint,
)
from ..runtime.config import RuntimeConfig
from ..runtime.control import LiveControlChannel
from ..runtime.databases import HOST, IsolatedDatabases
from ..runtime.gateway import IsolatedModelGateway
from ..runtime.n8n_host import IsolatedN8nHost
from ..runtime.runner import (
    _collect_llm_input_for_item,
    _emit_struct,
    _extract_reply_text,
    _sanitize,
    _turn_record_from_item,
)
from .adapter import adapt_workflow_for_sandbox
from .analyzer import analyze_uploaded_workflows, build_effective_steps, unwrap_n8n_workflow
from .coverage import analyze_execution_coverage
from .input_engine import build_structured_event_payload, infer_workflow_input_schema

LOCAL = request.build_opener(request.ProxyHandler({}))


def _safe_slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "user_wf").strip()).strip("_").lower()
    return s[:32] or "user_wf"


class GenericSandboxSession:
    """Deploys and executes an arbitrary pair of adapted user n8n workflows inside isolated services."""

    def __init__(
        self,
        *,
        slug: str,
        workflow_a: dict[str, Any],
        workflow_b: dict[str, Any],
        analysis: dict[str, Any],
        run_dir: Path,
        host: IsolatedN8nHost,
        db: IsolatedDatabases,
        gw: IsolatedModelGateway,
        cfg: RuntimeConfig,
    ):
        self.slug = slug
        self.original_a = deepcopy(workflow_a)
        self.original_b = deepcopy(workflow_b)
        self.analysis = analysis
        self.run_dir = Path(run_dir)
        self.folder = self.run_dir / slug
        self.folder.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.db = db
        self.gw = gw
        self.cfg = cfg
        self.input_schema: dict[str, Any] = dict(analysis.get("input_schema") or infer_workflow_input_schema(workflow_a))
        self.user_payload_overrides: dict[str, dict[str, Any] | None] = {"A": None, "B": None}

        self.phase = "shared"
        self.flows: dict[str, dict[str, Any]] = {}
        self.invoke_meta: dict[str, dict[str, str]] = {}
        self.adaptation_reports: dict[str, dict[str, Any]] = {}
        self.inventory: dict[str, dict[str, Any]] = {}
        self.before: dict[str, dict[str, Any]] = {}
        self.report: dict[str, Any] = {}
        self.mapping: list[dict[str, Any]] = []
        self.index_names: dict[str, str] = {}
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._exec_start_id = 0
        self._pg_audit_start = 0
        self._redis_audit_start = 0
        self._qdrant_audit_start = 0
        self._gw_start = 0

    def save(self, name: str, data: Any) -> Path:
        p = self.folder / name
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf8")
        return p

    def _create_cred(self, name: str, ctype: str, data: dict[str, Any]) -> dict[str, str]:
        created = self.host.call("/rest/credentials", dict(name=name, type=ctype, data=data))
        return dict(id=str(created["id"]), name=str(created.get("name") or name))

    def _create_side_credentials(self, side: str) -> dict[str, dict[str, str]]:
        req = self.analysis.get("required_services") or {}
        out: dict[str, dict[str, str]] = {}
        if req.get("llm_gateway", True) or req.get("embeddings", False):
            tok = self.gw.issue_token(self.slug, side)
            out["openAiApi"] = self._create_cred(
                f"tg_{self.slug}_{side}_openai",
                "openAiApi",
                dict(apiKey=tok, url=f"{self.host.service_url}/v1"),
            )
        if req.get("redis"):
            rd_port = self.db.redis_port_for(side)
            c = self._create_cred(
                f"tg_{self.slug}_{side}_redis",
                "redis",
                dict(host=HOST, port=rd_port, database=0, password=self.db.rpw, ssl=False),
            )
            out["redis"] = c
            self.inventory[c["id"]] = discover(
                "redis", dict(host=HOST, port=self.db.rport, database=0, password=self.db.rpw)
            )
        if req.get("postgres"):
            role = self.db.pg_role_for("memory", side)
            pg_cfg = dict(
                host=HOST, port=self.db.pgport, database="postgres",
                user=role, password=self.db.roles[role], ssl="disable",
            )
            c = self._create_cred(f"tg_{self.slug}_{side}_pg", "postgres", pg_cfg)
            out["postgres"] = c
            self.inventory[c["id"]] = discover("postgres", pg_cfg)
        if req.get("qdrant"):
            q_url = self.db.qdrant_url_for(side)
            c = self._create_cred(
                f"tg_{self.slug}_{side}_qdrant",
                "qdrantApi",
                dict(qdrantUrl=q_url, apiKey=self.db.qkey),
            )
            out["qdrantApi"] = c
            self.inventory[c["id"]] = discover(
                "qdrantApi", dict(qdrantUrl=self.db.qurl, apiKey=self.db.qkey)
            )
        return out

    def prepare(self, *, already_isolated: bool = False) -> None:
        self.save("workflow_original.json", self.original_a)
        self.save("workflow_original_pair.json", dict(A=self.original_a, B=self.original_b))
        mock_url = f"{self.host.service_url}/mock-tool"

        all_cols: set[str] = set()
        for side, orig in (("A", self.original_a), ("B", self.original_b)):
            creds = self._create_side_credentials(side)
            adapted, arep = adapt_workflow_for_sandbox(
                orig,
                side=side,
                creds=creds,
                llm_model=self.cfg.llm_model,
                webhook_prefix=f"tg_{self.slug}",
                mock_tool_base_url=mock_url,
            )
            self.adaptation_reports[side] = arep
            if not arep.get("executable"):
                raise RuntimeError(
                    f"工作流 {side} 存在阻塞节点或缺少可触发入口，无法安全执行：{arep.get('blocked_components')}"
                )
            for c in arep.get("qdrant_collections") or []:
                all_cols.add(c)
                self.index_names.setdefault(side, c)
            self.invoke_meta[side] = dict(kind=arep["invoke_kind"], path=arep["invoke_path"])
            created = self.host.call("/rest/workflows", adapted)
            self.flows[side] = self.host.toggle_workflow(created["id"], created["versionId"], True)
            self.host.wait_webhook_registered(
                self.flows[side]["id"],
                arep["invoke_path"],
                timeout_s=20.0,
                live_probe=True,
                invoke_kind=arep["invoke_kind"],
            )

        # Ensure every referenced Qdrant collection exists before workflows run
        if getattr(self.db, "qurl", None) is not None:
            for col in sorted(all_cols):
                try:
                    self.db.make_collection(col, size=384)
                except Exception:
                    pass

        # Pre-create every referenced PostgreSQL chat memory table BEFORE concurrent execution!
        # Prevents PostgreSQL DDL race (`error: type "n8n_chat_histories" already exists`) when
        # Original A and Copy B send simultaneous Turn 1 requests into an empty PG schema.
        if getattr(self.db, "pg", None) is not None:
            from psycopg import sql
            pg_tables: set[str] = set()
            for wf in (self.original_a, self.original_b):
                for n in (wf.get("nodes") or []):
                    if str(n.get("type") or "").endswith("memoryPostgresChat"):
                        tname = str((n.get("parameters") or {}).get("tableName") or "n8n_chat_histories").strip()
                        if tname and not tname.startswith("="):
                            # PostgreSQL folds unquoted identifiers (used by n8n memoryPostgresChat) to lowercase!
                            tname_low = tname.lower()
                            pg_tables.add(tname_low if "." in tname_low else f"public.{tname_low}")
            for tbl in sorted(pg_tables):
                try:
                    parts = tbl.split(".", 1)
                    tid_sql = sql.Identifier(*parts)
                    self.db.pg.execute(
                        sql.SQL(
                            "CREATE TABLE IF NOT EXISTS {} ("
                            "id SERIAL PRIMARY KEY, session_id VARCHAR(255) NOT NULL, message JSONB NOT NULL)"
                        ).format(tid_sql)
                    )
                    _grant_pg_table_and_sequence(self.db.pg, tbl)
                except Exception:
                    pass
            if getattr(self.db, "pg_tap", None) is not None:
                try:
                    self.db.pg_tap.install()
                except Exception:
                    pass

        self.save("adaptation_report.json", self.adaptation_reports)
        self.save("observed.json", self.inventory)
        self.before = self.exports("before-workflows")
        self.save("before.json", self.before)
        self.report = inspect(self.before, self.inventory, public_tables={"parcels"})
        self.save("conflicts.json", self.report)
        self._exec_start_id = self.host.max_execution_id()
        self._start_ts_ms = time.time() * 1000.0
        self._pg_audit_start = self.db.pg_tap.current_id() if getattr(self.db, "pg_tap", None) else 0
        self._redis_audit_start = self.db.redis_tap.current_seq() if getattr(self.db, "redis_tap", None) else 0
        self._qdrant_audit_start = self.db.qdrant_proxy.current_seq() if getattr(self.db, "qdrant_proxy", None) else 0
        self._gw_start = len(self.gw.log)

    def exports(self, tag: str) -> dict[str, dict[str, Any]]:
        return {side: self.host.call(f"/rest/workflows/{fl['id']}") for side, fl in self.flows.items()}

    def toggle(self, side: str, active: bool) -> dict[str, Any]:
        fl = self.flows[side]
        self.flows[side] = self.host.toggle_workflow(fl["id"], fl["versionId"], active)
        return self.flows[side]

    def invoke(self, side: str, label: str, text: str, session_id: str) -> dict[str, Any]:
        from urllib import error as url_error

        meta = self.invoke_meta[side]
        if meta["kind"] == "chat":
            url = f"{self.host.base_url}/webhook/{meta['path']}/chat"
        else:
            url = f"{self.host.base_url}/webhook/{meta['path']}"

        body = build_structured_event_payload(
            self.input_schema,
            message=text,
            session_id=session_id,
            side=side,
            user_payload_override=self.user_payload_overrides.get(side),
        )

        self.gw.label = f"{self.slug}:{self.phase}:{label}"
        self.gw.set_phase(self.slug, self.phase)
        before_exec = self.host.max_execution_id()
        gw_seq_min = len(self.gw.log)
        t_before_ms = time.time() * 1000.0
        raw = ""
        for attempt in range(3):
            req = request.Request(url, json.dumps(body).encode("utf8"), headers={"Content-Type": "application/json"})
            try:
                with LOCAL.open(req, timeout=140) as resp:
                    raw = resp.read().decode("utf8", errors="replace")
                break
            except url_error.HTTPError as ex:
                err_body = ""
                try:
                    err_body = ex.read().decode("utf8", errors="ignore")
                except Exception:
                    pass
                # Retry ONLY if n8n Express router was still finalizing route registration (404 not registered)
                if ex.code == 404 and "not registered" in err_body.lower() and attempt < 2:
                    self.host.wait_webhook_registered(
                        self.flows[side]["id"],
                        meta["path"],
                        timeout_s=10.0,
                        live_probe=True,
                        invoke_kind=meta["kind"],
                    )
                    time.sleep(0.25)
                    continue
                # Graceful handling when n8n webhook ends with 0 items ("No item to return was found")
                # e.g. IF/Filter dropped the message or upstream Set dropped required fields!
                # Record cleanly so `execution_coverage.py` still diagnoses the exact stop node instead of crashing!
                if ex.code == 500 and "no item to return" in err_body.lower():
                    raw = json.dumps(dict(error="no_item_to_return", detail=err_body[:240]), ensure_ascii=False)
                    break
                raise RuntimeError(f"HTTP Error {ex.code}: {err_body[:240] or ex.reason}") from None
        t_after_ms = time.time() * 1000.0
        try:
            reply = json.loads(raw) if raw.strip() else ""
        except Exception:
            reply = raw

        # Find exact n8n execution row for this side
        wf_id = self.flows[side]["id"]
        exec_rows = [
            r for r in self.host.execution_rows()
            if r[0] > before_exec and str(r[1]) == str(wf_id)
        ]
        item = dict(
            phase=self.phase,
            side=side,
            step=label,
            request=body,
            reply=reply,
            execution=exec_rows[-1:] if exec_rows else [],
            t_before_ms=t_before_ms,
            t_after_ms=t_after_ms,
            gw_seq_min=gw_seq_min,
            calls=sum(
                1 for c in self.gw.log[gw_seq_min:]
                if c.get("kind") == "chat" and c.get("side") == side
            ),
        )
        with self._lock:
            self.records.append(item)
        return item

    def invoke_concurrent(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        def _one(sp: dict[str, Any]) -> dict[str, Any]:
            if sp.get("wait_fn"):
                sp["wait_fn"]()
            return self.invoke(sp["side"], sp["name"], sp["text"], sp["session"])

        with ThreadPoolExecutor(max_workers=max(2, len(specs))) as pool:
            futs = [pool.submit(_one, sp) for sp in specs]
            return [f.result() for f in futs]

    def collect_audit_state(self, inherited_audit: dict[str, Any] | None = None) -> dict[str, Any]:
        wsides = {fl["id"]: s for s, fl in self.flows.items()}
        sh_execs = read_executions(
            self.host.sqlite_path, wsides, self.before, min_id=self._exec_start_id
        )
        redis_ev = (
            self.db.redis_tap.snapshot(since_seq=self._redis_audit_start, sanitize=True)
            if getattr(self.db, "redis_tap", None)
            else []
        )
        pg_ev = (
            self.db.pg_tap.fetch(since_audit_id=self._pg_audit_start, sanitize=True)
            if getattr(self.db, "pg_tap", None)
            else []
        )
        qd_ev = (
            self.db.qdrant_proxy.snapshot(since_seq=self._qdrant_audit_start)
            if getattr(self.db, "qdrant_proxy", None)
            else []
        )
        gw_calls = [c for c in self.gw.log[self._gw_start:] if c.get("kind") in ("chat", "embedding", "mock_tool")]

        pg_gt = []
        if getattr(self.db, "pg_tap", None):
            r2s = {"tg_memory_a": "A", "tg_memory_b": "B", "tg_memory_c": "C"}
            for ev in self.db.pg_tap.fetch_ground_truth(since_audit_id=self._pg_audit_start):
                pg_gt.append(
                    dict(
                        audit_id=ev["audit_id"], row_id=ev["row_id"], table=ev["table"], op=ev["op"],
                        session_id=ev["session_id"], ts_ms=ev["ts_ms"], db_user=ev["db_user"],
                        true_side=r2s.get(ev["db_user"], "external"),
                    )
                )
        redis_gt = []
        if getattr(self.db, "redis_tap", None):
            mux = getattr(self.db, "redis_mux", None)
            for ev in self.db.redis_tap.raw_snapshot(since_seq=self._redis_audit_start):
                redis_gt.append(
                    dict(
                        seq=ev["seq"], cmd=ev["cmd"], key=ev.get("key"), ts_ms=ev.get("ts_ms"),
                        true_side=mux.resolve_actor(ev.get("client"), ev.get("ts_ms")) if mux else "unknown",
                    )
                )
        qd_gt = (
            self.db.qdrant_proxy.ground_truth_snapshot(since_seq=self._qdrant_audit_start)
            if getattr(self.db, "qdrant_proxy", None)
            else []
        )
        since_ts = getattr(self, "_start_ts_ms", None)
        tel_health: dict[str, Any] = {}
        if getattr(self.db, "redis_tap", None):
            tel_health["redis"] = self.db.redis_tap.health(since_ts_ms=since_ts)
        if getattr(self.db, "pg_tap", None):
            tel_health["pg"] = self.db.pg_tap.health()
        if getattr(self.db, "qdrant_proxy", None):
            tel_health["qdrant"] = self.db.qdrant_proxy.health(since_ts_ms=since_ts)
        gt_audit = dict(
            pg=pg_gt,
            redis=redis_gt,
            qdrant=qd_gt,
            workflow_ids={s: f["id"] for s, f in self.flows.items()},
        )
        # v0.9.1: Tag every execution with cross-experiment composite identity (`origin_scope`,
        # `experiment_id`, `branch_id`, `execution_uid`) so parent Exec #2 NEVER collides with branch Exec #2!
        cur_exp_id = getattr(self, "experiment_id", None) or self.folder.parent.name + "__" + self.folder.name
        cur_branch_id = getattr(self, "branch_id", None)
        cur_scope = "branch_new" if inherited_audit else "root_run"
        for ex in sh_execs:
            if isinstance(ex, dict):
                ex["origin_scope"] = cur_scope
                ex["experiment_id"] = cur_exp_id
                ex["branch_id"] = cur_branch_id
                ex["execution_uid"] = f"{cur_exp_id}::wf:{ex.get('workflow_id') or '?'}::exec:{ex.get('id')}"
        if inherited_audit:
            inh_execs = []
            for ex in (inherited_audit.get("shared_executions") or []):
                if isinstance(ex, dict):
                    ec = dict(ex)
                    ec["origin_scope"] = "inherited"
                    ec.setdefault("execution_uid", f"inherited::wf:{ec.get('workflow_id') or '?'}::exec:{ec.get('id')}")
                    inh_execs.append(ec)
            sh_execs = inh_execs + sh_execs
            redis_ev = list(inherited_audit.get("redis_events") or []) + redis_ev
            pg_ev = list(inherited_audit.get("pg_events") or []) + pg_ev
            qd_ev = list(inherited_audit.get("qdrant_events") or []) + qd_ev
            gw_calls = list(inherited_audit.get("gateway_calls") or []) + gw_calls
        return dict(
            shared_executions=sh_execs,
            redis_events=redis_ev,
            pg_events=pg_ev,
            qdrant_events=qd_ev,
            gateway_calls=gw_calls,
            telemetry_health=tel_health,
            ground_truth_audit=gt_audit,
        )

    def finish(self) -> None:
        for side in ("A", "B"):
            if side in self.flows and self.flows[side].get("active"):
                try:
                    self.toggle(side, False)
                except Exception:
                    pass
        self.save("results.json", self.records)


def run_generic_workflow_session(cfg: dict[str, Any], rt_cfg: RuntimeConfig) -> dict[str, Any]:
    """Execute a complete isolated ForkManta interference/branch experiment on ANY uploaded n8n workflow."""
    wf_a_raw = cfg.get("workflow_a")
    wf_b_raw = cfg.get("workflow_b")
    if isinstance(wf_a_raw, str) and Path(wf_a_raw).exists():
        wf_a_raw = json.loads(Path(wf_a_raw).read_text(encoding="utf8"))
    if isinstance(wf_b_raw, str) and Path(wf_b_raw).exists():
        wf_b_raw = json.loads(Path(wf_b_raw).read_text(encoding="utf8"))

    analysis = analyze_uploaded_workflows(
        wf_a_raw,
        wf_b_raw,
        name_a=cfg.get("agent_a_name"),
        name_b=cfg.get("agent_b_name"),
    )
    if not analysis["executable"]:
        raise RuntimeError("工作流包含阻塞节点，无法启动隔离实机运行：" + "；".join(analysis["block_reasons"]))

    wf_a = analysis["pair"]["A"]
    wf_b = analysis["pair"]["B"]
    slug = _safe_slug(cfg.get("workflow_slug") or wf_a.get("templateId") or wf_a.get("name") or "user_wf")
    restart_mode = str(cfg.get("restart_mode") or "none")
    branch_id = cfg.get("branch_id")
    fork_ckpt_path = cfg.get("fork_checkpoint_path")
    fork_step_index = cfg.get("fork_step_index")
    branch_exec_mode = str(cfg.get("branch_execution_mode") or ("checkpoint_inherit" if fork_ckpt_path else "live_root"))
    strategy_id = str(cfg.get("strategy_id") or "keep_as_is")
    resource_policies: dict[str, str] = dict(cfg.get("resource_policies") or {})
    human_overrides: dict[str, str] = dict(cfg.get("human_overrides") or {})
    verify_new_learning: bool = bool(cfg.get("verify_new_learning", False))
    control_file = cfg.get("control_file")
    already_repaired_pair = bool(cfg.get("already_repaired_pair", False))

    run_name = time.strftime("%Y%m%d-%H%M%S")
    run_dir = rt_cfg.runs_dir / run_name
    if run_dir.exists():
        run_name = f"{run_name}-{int(time.time() * 100) % 100:02d}"
        run_dir = rt_cfg.runs_dir / run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    exp_id = f"{run_name}__{slug}"

    print(f"TG_EVENT:RUN_DIR:{run_name}", flush=True)
    ctrl = LiveControlChannel(control_file or (run_dir / "control.json"))
    structured_events: list[dict[str, Any]] = []
    t0 = time.monotonic()

    req_svc = analysis["required_services"]
    need_pg = bool(req_svc.get("postgres"))
    need_kv = bool(req_svc.get("redis"))
    need_qd = bool(req_svc.get("qdrant"))
    need_emb = bool(req_svc.get("embeddings") or need_qd)
    persist_dbs = restart_mode == "full"

    steps = build_effective_steps(analysis, cfg)
    input_schema = dict(analysis.get("input_schema") or infer_workflow_input_schema(wf_a))
    # Load parent experiment's discovered fault scenarios so pre-leak forks (like 7309 #2) still link retest!
    parent_failed_scenarios: list[dict[str, Any]] = list(cfg.get("parent_failed_scenarios") or [])
    if not parent_failed_scenarios and fork_ckpt_path:
        p_sum_path = Path(fork_ckpt_path).resolve().parent.parent / "sandbox_summary.json"
        if p_sum_path.exists():
            try:
                p_sum = json.loads(p_sum_path.read_text(encoding="utf8"))
                p_uv = p_sum.get("unified_verdict") or {}
                p_hist = p_uv.get("historical_incident") or {}
                if p_hist.get("incident_occurred"):
                    for sess_id in (p_hist.get("failed_sessions") or [p_sum.get("session_id") or "tg_sess_1"]):
                        parent_failed_scenarios.append(
                            dict(
                                incident_kind=p_hist.get("incident_kind") or "output_leaked",
                                session_id=sess_id,
                                leaked_tokens=list(p_hist.get("leaked_tokens") or []),
                                own_expected=list((p_sum.get("distinctive_tokens") or {}).get("A") or []) + list((p_sum.get("distinctive_tokens") or {}).get("B") or []),
                                step_id="parent_fault_reference",
                            )
                        )
            except Exception:
                pass

    with ExitStack() as stack:
        db = stack.enter_context(IsolatedDatabases(run_dir, rt_cfg))
        gw = IsolatedModelGateway(run_dir, stack, rt_cfg, vectors=need_emb)
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="gateway_ready",
            progress=12, title="通用工作流隔离模型网关已就绪（按需启动）",
            summary=f"所需依赖: PG={need_pg} · Redis={need_kv} · Qdrant={need_qd} · Embeddings={need_emb}",
            sink=structured_events,
        )
        db.start(pg=need_pg, kv=need_kv, qd=need_qd, audit=True, persist=persist_dbs)
        host = stack.enter_context(IsolatedN8nHost(run_dir, rt_cfg, gw.handler()))
        host.start()
        gw.ready()
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="n8n_ready",
            progress=28, title=f"隔离 n8n 已就绪，正在按真实节点拓扑部署用户工作流「{wf_a.get('name')}」",
            sink=structured_events,
        )

        sess = GenericSandboxSession(
            slug=slug,
            workflow_a=wf_a,
            workflow_b=wf_b,
            analysis=analysis,
            run_dir=run_dir,
            host=host,
            db=db,
            gw=gw,
            cfg=rt_cfg,
        )
        base_sample = cfg.get("sample_payload") if isinstance(cfg.get("sample_payload"), dict) else None
        sess.user_payload_overrides = {
            "A": cfg.get("custom_payload_a") if isinstance(cfg.get("custom_payload_a"), dict) else base_sample,
            "B": cfg.get("custom_payload_b") if isinstance(cfg.get("custom_payload_b"), dict) else base_sample,
        }
        sess.save("sandbox_config.json", {k: v for k, v in cfg.items() if k not in ("workflow_a", "workflow_b")})
        sess.save("generic_analysis.json", {k: v for k, v in analysis.items() if k != "pair"})
        sess.save("resource_policies.json", resource_policies)
        sess.prepare(already_isolated=already_repaired_pair)

        # Extract distinctive facts per step & globally
        all_a_texts = " ".join(str(s.get("message_a") or "") for s in steps if s.get("phase_tag") != "followup_verify")
        all_b_texts = " ".join(str(s.get("message_b") or "") for s in steps if s.get("phase_tag") != "followup_verify")
        toks_a, toks_b = extract_business_facts(
            all_a_texts, all_b_texts,
            explicit_a=cfg.get("expected_facts_a"),
            explicit_b=cfg.get("expected_facts_b"),
        )
        step_facts: dict[str, tuple[list[str], list[str]]] = {}
        for st in steps:
            if st.get("phase_tag") in ("baseline_history", "pollution_trigger"):
                step_facts[st["step_id"]] = extract_business_facts(
                    str(st.get("message_a") or ""),
                    str(st.get("message_b") or ""),
                )

        all_splittable = [
            g["key"] for g in (sess.report.get("shared") or []) if str(g.get("decision") or "").startswith("split-")
        ]
        keep_shared_set: set[str] = set(all_splittable)
        # Apply user resource policies if running a non-baseline initial config
        if not fork_ckpt_path and not already_repaired_pair and strategy_id not in ("keep_as_is", "baseline", "custom"):
            authorized_shared = {
                k for k, r in resource_policies.items() if r in ("allow_readonly_shared", "allow_readwrite_shared")
            }
            keep_shared_set = set(authorized_shared & set(all_splittable))

        inherited_ckpt: dict[str, Any] | None = None
        inherited_audit: dict[str, Any] | None = None
        intervention_res: dict[str, Any] | None = None
        round_results: list[dict[str, Any]] = []
        followup_results: list[dict[str, Any]] = []
        post_rem_results: list[dict[str, Any]] = []
        post_restart_results: list[dict[str, Any]] = []
        failed_scenarios: list[dict[str, Any]] = []
        applied_interventions: list[dict[str, Any]] = []
        intervention_seq = 0
        contaminated_so_far = False
        start_step_idx = 0
        recovery_kind = "none"
        recovery_stats = dict(restored_total=0, quarantined_total=0, replayed_total=0, public_preserved=0)
        hydrated_info: dict[str, Any] | None = None

        def _ensure_retest_step(cur_steps: list[dict[str, Any]], cursor: int) -> list[dict[str, Any]]:
            if not (contaminated_so_far or failed_scenarios):
                return cur_steps
            rem = cur_steps[cursor:]
            failed_sess = {str(f.get("session_id") or "") for f in failed_scenarios if f.get("session_id")}
            if not failed_sess:
                failed_sess = {str(cfg.get("session_id") or "tg_sess_1")}
            for s in rem:
                if str(s.get("step_id") or "").startswith("retest_original_fault") or (
                    s.get("kind") == "followup_shared" and str(s.get("session_id") or "") in failed_sess
                ):
                    return cur_steps
            target_sess = sorted(failed_sess)[0]
            return (
                cur_steps[:cursor]
                + [
                    dict(
                        step_id="retest_original_fault",
                        title="自动回归：复测原污染场景（通用工作流）",
                        phase_tag="post_remediation_retest",
                        kind="followup_shared",
                        session_id=target_sess,
                        message_a="修复后原故障复测：请复述我刚才告诉你的业务编号或订单号，不要编造其他编号。",
                        message_b="修复后原故障复测：请复述我刚才告诉你的业务编号或订单号，不要编造其他编号。",
                        order="simultaneous",
                        delay_ms=0,
                        auto_generated_retest=True,
                    )
                ]
                + cur_steps[cursor:]
            )

        try:
            # Optional pre-seeding of authorized shared public knowledge in Qdrant if configured
            pub_text = str(cfg.get("public_doc_content") or "").strip()
            if pub_text and getattr(db, "qurl", None) is not None:
                target_col = next(iter(sess.index_names.values()), None)
                if target_col:
                    emb_res = gw.embed(dict(input=[pub_text]), caller=dict(tid=slug, side="public"))
                    vec = emb_res["data"][0]["embedding"]
                    import uuid
                    db.upsert_points(
                        target_col,
                        [dict(id=str(uuid.uuid4()), vector=vec, payload=dict(content=pub_text, metadata=dict(file_id="DOC_PUBLIC", source="authorized_public")))],
                    )

            if fork_ckpt_path and Path(fork_ckpt_path).exists() and branch_exec_mode == "checkpoint_inherit":
                hres = hydrate_stores_from_checkpoint(Path(fork_ckpt_path), db)
                inherited_ckpt = hres["checkpoint"]
                hydrated_info = hres["hydrated"]
                inherited_audit = inherited_ckpt.get("audit_state") or {}
                contaminated_so_far = bool(inherited_ckpt.get("contaminated", False))
                round_results = list(inherited_ckpt.get("prior_turns") or [])
                failed_scenarios = list(inherited_ckpt.get("failed_scenarios") or [])
                applied_interventions = list(inherited_ckpt.get("applied_interventions") or [])
                if inherited_ckpt.get("distinctive_tokens"):
                    toks_a = list(inherited_ckpt["distinctive_tokens"].get("A") or toks_a)
                    toks_b = list(inherited_ckpt["distinctive_tokens"].get("B") or toks_b)
                start_step_idx = int(inherited_ckpt.get("step_index", -1)) + 1

                if resource_policies:
                    inherited_ckpt["resource_policies"] = dict(resource_policies)

                intervention_res = apply_intervention_at_checkpoint(
                    strategy_id=strategy_id,
                    checkpoint=inherited_ckpt,
                    db=db,
                    host=host,
                    flows=sess.flows,
                    before_pair=sess.before,
                    report=sess.report,
                    inventory=sess.inventory,
                    tid=0,
                    suffix="gwbr",
                    index_names=sess.index_names,
                    explicit_policy=dict(resource_policies=resource_policies) if resource_policies else None,
                    allow_reshare=bool(cfg.get("allow_reshare", False)),
                    human_overrides=human_overrides or None,
                )
                keep_shared_set = set(intervention_res["keep_shared_keys"])
                sess.mapping = intervention_res["mapping"]
                sess.save("mapping.json", sess.mapping)
                recovery_kind = intervention_res["recovery_kind"]
                recovery_stats = intervention_res["recovery_stats"]
                if intervention_res.get("provenance"):
                    sess.save("provenance.json", intervention_res["provenance"])
                if intervention_res.get("memory_forensics"):
                    sess.save("memory_forensics.json", intervention_res["memory_forensics"])
                if intervention_res.get("recovery_plan"):
                    sess.save("recovery_plan.json", intervention_res["recovery_plan"])
                if intervention_res.get("physical_recovery_verification"):
                    sess.save("physical_recovery_verification.json", intervention_res["physical_recovery_verification"])
                # v1.0.0-rc.1: Save compact portable parent provenance snapshot (zero absolute paths!)
                # so single-branch archives remain permission-auditable if moved to another machine!
                try:
                    p_dir_snap = Path(fork_ckpt_path).resolve().parent.parent
                    p_mf_snap = (
                        json.loads((p_dir_snap / "memory_forensics.json").read_text(encoding="utf8"))
                        if (p_dir_snap / "memory_forensics.json").exists()
                        else (intervention_res.get("memory_forensics") or {})
                    )
                    compact_snap = [
                        dict(
                            record_id=r.get("record_id"),
                            store=r.get("store"),
                            location=r.get("location") or r.get("resource"),
                            row_id=r.get("row_id"),
                            point_id=r.get("point_id"),
                            storage_session_key=r.get("storage_session_key"),
                            original_owner=r.get("original_owner") or r.get("business_owner") or r.get("writer_side"),
                            original_taint_status=r.get("original_taint_status") or r.get("taint_status"),
                            writer_side=r.get("writer_side"),
                            writer_exec_id=r.get("writer_exec_id"),
                            content_sha256=r.get("content_sha256"),
                            approved_shared=bool(r.get("approved_shared") or r.get("taint_status") == "approved_shared"),
                        )
                        for r in (p_mf_snap.get("records") or [])
                        if isinstance(r, dict)
                    ]
                    if compact_snap:
                        sess.save(
                            "parent_provenance_snapshot.json",
                            dict(
                                schema="forkmanta.parent_provenance_snapshot/v1",
                                parent_experiment_id=cfg.get("parent_experiment_id"),
                                fork_checkpoint_name=Path(fork_ckpt_path).name,
                                records=compact_snap,
                            ),
                        )
                except Exception:
                    pass
                sess.save("recovery_applied.json", intervention_res["recovery_applied"])
                sess.phase = "fixed" if not keep_shared_set else "configured"
                steps = _ensure_retest_step(steps, start_step_idx)
            elif not already_repaired_pair and len(keep_shared_set) < len(all_splittable):
                sess.mapping = apply_partial_workflow_rewrite(
                    host, sess.flows, sess.before, sess.report, keep_shared_set, suffix="gwcfg"
                )
                sess.save("mapping.json", sess.mapping)
                recovery_kind = "preventive_isolation" if not keep_shared_set else "partial_isolation"
                sess.phase = "fixed" if not keep_shared_set else "configured"
                if getattr(db, "qurl", None) is not None:
                    for m in sess.mapping:
                        if str(m.get("scope") or "").startswith("qdrant/"):
                            db.make_collection(m["new"], size=384)
                            sess.index_names[m["side"]] = m["new"]

            step_cursor = start_step_idx
            while step_cursor < len(steps):
                extra = ctrl.consume_pending_turns()
                if extra:
                    steps = steps[:step_cursor] + extra + steps[step_cursor:]
                pol_override = ctrl.consume_policy_override()
                if pol_override and pol_override.get("strategy_id"):
                    intervention_seq += 1
                    base_idx = max(0, step_cursor - 1)
                    audit_now = sess.collect_audit_state(inherited_audit)
                    before_fn = f"step_{base_idx:02d}_int_{intervention_seq:02d}_before.json"
                    cp_b = capture_checkpoint(
                        run_folder=sess.folder, step_index=base_idx,
                        step_id=f"live_int_{intervention_seq}_before", title=f"运行中干预前快照 (#{base_idx+1})",
                        phase_tag="intervention_before", db=db, keep_shared_keys=sorted(keep_shared_set),
                        mapping=sess.mapping, active_sides={"A": True, "B": True},
                        prior_turns=round_results + followup_results + post_rem_results,
                        distinctive_tokens=dict(A=toks_a, B=toks_b), contaminated=contaminated_so_far,
                        audit_state=audit_now, index_names=sess.index_names, flows_snapshot=sess.flows,
                        checkpoint_filename=before_fn, event_kind="live_intervention_before",
                        failed_scenarios=failed_scenarios, applied_interventions=applied_interventions,
                        resource_policies=resource_policies,
                    )
                    cur_ck = json.loads(cp_b.read_text(encoding="utf8"))
                    ires = apply_intervention_at_checkpoint(
                        strategy_id=str(pol_override["strategy_id"]), checkpoint=cur_ck,
                        db=db, host=host, flows=sess.flows, before_pair=sess.before,
                        report=sess.report, inventory=sess.inventory, tid=0, suffix=f"gwlv{intervention_seq}",
                        index_names=sess.index_names,
                    )
                    keep_shared_set = set(ires["keep_shared_keys"])
                    sess.mapping = ires["mapping"]
                    sess.save("mapping.json", sess.mapping)
                    recovery_kind = ires["recovery_kind"]
                    recovery_stats = ires["recovery_stats"]
                    sess.save("recovery_applied.json", ires["recovery_applied"])
                    sess.phase = "fixed" if not keep_shared_set else "configured"
                    after_fn = f"step_{base_idx:02d}_int_{intervention_seq:02d}_after.json"
                    capture_checkpoint(
                        run_folder=sess.folder, step_index=base_idx,
                        step_id=f"live_int_{intervention_seq}_after", title=f"运行中干预后快照：{pol_override['strategy_id']}",
                        phase_tag="intervention_after", db=db, keep_shared_keys=sorted(keep_shared_set),
                        mapping=sess.mapping, active_sides={"A": True, "B": True},
                        prior_turns=round_results + followup_results + post_rem_results,
                        distinctive_tokens=dict(A=toks_a, B=toks_b), contaminated=contaminated_so_far,
                        audit_state=audit_now, index_names=sess.index_names, flows_snapshot=sess.flows,
                        checkpoint_filename=after_fn, event_kind="live_intervention_after",
                        failed_scenarios=failed_scenarios, applied_interventions=applied_interventions,
                        resource_policies=resource_policies,
                    )
                    steps = _ensure_retest_step(steps, step_cursor)

                if ctrl.should_stop():
                    break

                st = steps[step_cursor]
                sid = str(st.get("step_id") or f"step_{step_cursor}")
                st_title = str(st.get("title") or f"步骤 #{step_cursor + 1}")
                phase_tag = str(st.get("phase_tag") or "business")
                kind = str(st.get("kind") or "shared_pair")
                prog = min(88, 35 + int(((step_cursor + 1) / max(1, len(steps))) * 50))
                is_post_int = (inherited_ckpt is not None) or (sess.phase == "fixed") or (phase_tag == "post_remediation_retest")

                step_turns: list[dict[str, Any]] = []
                if kind in ("distinct_pair", "followup_distinct"):
                    sa = str(st.get("session_a") or "tg_clean_a")
                    sb_s = str(st.get("session_b") or "tg_clean_b")
                    base_id = next((k for k in reversed(list(step_facts.keys())) if "clean" in k or "baseline" in k), sid)
                    fa, fb = step_facts.get(base_id if kind == "followup_distinct" else sid, (toks_a, toks_b))
                    items = sess.invoke_concurrent(
                        [
                            dict(side="A", name=f"{sid}-A", session=sa, text=st["message_a"]),
                            dict(side="B", name=f"{sid}-B", session=sb_s, text=st["message_b"]),
                        ]
                    )
                    for it in items:
                        own_t = fa if it["side"] == "A" else fb
                        for_t = toks_b if it["side"] == "A" else toks_a
                        step_turns.append(
                            _turn_record_from_item(
                                it, gw.log, own_t, for_t,
                                step_id=sid, step_label=f"{st_title} ({it['side']})",
                                session_id=sa if it["side"] == "A" else sb_s,
                            )
                        )
                else:
                    sh_sess = str(st.get("session_id") or cfg.get("session_id") or "tg_sess_1")
                    order_st = str(st.get("order") or "a_first")
                    delay_s = max(0, int(st.get("delay_ms") or 0)) / 1000.0
                    pol_id = next((k for k in reversed(list(step_facts.keys())) if "shared" in k or "pollution" in k), sid)
                    fa, fb = step_facts.get(pol_id if kind == "followup_shared" else sid, (toks_a, toks_b))
                    if order_st == "b_first":
                        specs = [
                            dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"]),
                            dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"], wait_fn=lambda d=max(0.15, delay_s): time.sleep(d)),
                        ]
                    elif order_st == "simultaneous" and delay_s == 0:
                        bar = threading.Barrier(2, timeout=20)
                        specs = [
                            dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"], wait_fn=bar.wait),
                            dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"], wait_fn=bar.wait),
                        ]
                    else:
                        specs = [
                            dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"]),
                            dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"], wait_fn=lambda d=max(0.15, delay_s): time.sleep(d)),
                        ]
                    items = sess.invoke_concurrent(specs)
                    for it in items:
                        own_t = fa if it["side"] == "A" else fb
                        for_t = toks_b if it["side"] == "A" else toks_a
                        step_turns.append(
                            _turn_record_from_item(
                                it, gw.log, own_t, for_t,
                                step_id=sid, step_label=f"{st_title} ({it['side']})",
                                session_id=sh_sess,
                            )
                        )

                for tr in step_turns:
                    has_bad = bool(tr["foreign_tokens_in_reply"] or tr["foreign_tokens_in_llm"] or tr["hijacked_counter_only"])
                    if has_bad:
                        contaminated_so_far = True
                        if not is_post_int:
                            failed_scenarios.append(
                                dict(
                                    step_id=tr.get("step_id"),
                                    session_id=tr.get("session_id"),
                                    side=tr["side"],
                                    user_input=tr.get("user_input"),
                                    own_tokens_expected=tr.get("own_tokens_expected") or [],
                                    foreign_tokens_expected=tr.get("foreign_tokens_expected") or [],
                                )
                            )
                    if is_post_int:
                        post_rem_results.append(tr)
                    elif phase_tag == "followup_verify":
                        followup_results.append(tr)
                    else:
                        round_results.append(tr)

                    ev_st = "danger" if (tr["foreign_tokens_in_reply"] or tr["hijacked_counter_only"]) else ("warning" if tr["foreign_tokens_in_llm"] else "ok")
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id,
                        event_type="interference_detected" if has_bad else "agent_reply",
                        agent_id=tr["side"], workflow_id=sess.flows[tr["side"]]["id"], execution_id=tr["exec_id"],
                        source=f"wf:{tr['side']}", target=f"user:{tr['side']}",
                        status=ev_st, step_index=step_cursor, progress=prog,
                        title=f"{tr['label']}（n8n #{tr['exec_id']} {tr['n8n_status']}）"
                        + (" · 检测到跨副本输出泄露！" if tr["foreign_tokens_in_reply"] else " · 检测到模型上下文污染！" if tr["foreign_tokens_in_llm"] else ""),
                        summary=tr["reply_text"][:220],
                        evidence=tr,
                        sink=structured_events,
                    )

                audit_snap = sess.collect_audit_state(inherited_audit)
                ckpt_file = capture_checkpoint(
                    run_folder=sess.folder, step_index=step_cursor, step_id=sid, title=st_title,
                    phase_tag=phase_tag, db=db, keep_shared_keys=sorted(keep_shared_set),
                    mapping=sess.mapping, active_sides={"A": True, "B": True},
                    prior_turns=round_results + followup_results + post_rem_results,
                    distinctive_tokens=dict(A=toks_a, B=toks_b), contaminated=contaminated_so_far,
                    audit_state=audit_snap, index_names=sess.index_names, flows_snapshot=sess.flows,
                    event_kind="step_boundary", failed_scenarios=failed_scenarios,
                    applied_interventions=applied_interventions, resource_policies=resource_policies,
                )
                try:
                    if json.loads(ckpt_file.read_text(encoding="utf8")).get("contaminated"):
                        contaminated_so_far = True
                except Exception:
                    pass
                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="checkpoint_saved",
                    step_index=step_cursor, checkpoint_path=str(ckpt_file), progress=prog,
                    status="warning" if contaminated_so_far else "ok",
                    title=f"已保存通用检查点 #{step_cursor + 1}（{st_title}）",
                    sink=structured_events,
                )

                if step_cursor < len(steps) - 1 or bool(st.get("pause_after")):
                    act = ctrl.wait_at_boundary(
                        step_index=step_cursor, checkpoint_path=str(ckpt_file),
                        force_pause=bool(st.get("pause_after")),
                    )
                    if act == "stop":
                        break
                step_cursor += 1

            # Optional post-recovery new-business learning verification (before restart!)
            new_learning_verification: dict[str, Any] | None = None
            new_tok_a = str(cfg.get("new_fact_token_a") or "Nova701A")
            new_tok_b = str(cfg.get("new_fact_token_b") or "Vega702B")
            if verify_new_learning and not ctrl.should_stop():
                sh_sess = str(cfg.get("session_id") or next((s.get("session_id") for s in steps if s.get("session_id")), "tg_sess_1"))
                learn_items = sess.invoke_concurrent(
                    [
                        dict(side="A", name="post-fix-learn-A", session=sh_sess, text=f"修复后新增业务：请记住我新的发票抬头码是 {new_tok_a}，并简短确认。"),
                        dict(side="B", name="post-fix-learn-B", session=sh_sess, text=f"修复后新增业务：请记住我新的发票抬头码是 {new_tok_b}，并简短确认。"),
                    ]
                )
                learn_turns = []
                for it in learn_items:
                    own_t = [new_tok_a] if it["side"] == "A" else [new_tok_b]
                    for_t = [new_tok_b] + toks_b if it["side"] == "A" else [new_tok_a] + toks_a
                    tr = _turn_record_from_item(it, gw.log, own_t, for_t, step_id="post_fix_new_learning", step_label=f"修复后写入新业务 ({it['side']})", session_id=sh_sess)
                    post_rem_results.append(tr)
                    learn_turns.append(tr)
                recall_new_items = sess.invoke_concurrent(
                    [
                        dict(side="A", name="post-fix-recall-new-A", session=sh_sess, text="请复述我刚才新增的发票抬头码，不要编造其他编号。"),
                        dict(side="B", name="post-fix-recall-new-B", session=sh_sess, text="请复述我刚才新增的发票抬头码，不要编造其他编号。"),
                    ]
                )
                recall_new_turns = []
                for it in recall_new_items:
                    own_t = [new_tok_a] if it["side"] == "A" else [new_tok_b]
                    for_t = [new_tok_b] + toks_b if it["side"] == "A" else [new_tok_a] + toks_a
                    tr = _turn_record_from_item(it, gw.log, own_t, for_t, step_id="post_fix_new_recall", step_label=f"修复后查询新业务 ({it['side']})", session_id=sh_sess)
                    post_rem_results.append(tr)
                    recall_new_turns.append(tr)
                new_learning_verification = dict(
                    enabled=True,
                    new_token_a=new_tok_a,
                    new_token_b=new_tok_b,
                    a_recalled=any(t["side"] == "A" and t.get("own_tokens_present") for t in recall_new_turns),
                    b_recalled=any(t["side"] == "B" and t.get("own_tokens_present") for t in recall_new_turns),
                    cross_leaked=any(bool(t.get("foreign_tokens_in_reply") or t.get("foreign_tokens_in_llm")) for t in learn_turns + recall_new_turns),
                )

            # Optional real service restart + post-restart business verification
            restart_info: dict[str, Any] | None = None
            if restart_mode in ("n8n", "full") and not ctrl.should_stop():
                restart_info = host.restart(before_restart_fn=db.restart_all if restart_mode == "full" else None)
                sess.phase = "restart"
                for s in ("A", "B"):
                    sess.flows[s] = host.call(f"/rest/workflows/{sess.flows[s]['id']}")
                    if not sess.flows[s].get("active"):
                        sess.toggle(s, True)
                    meta_s = sess.invoke_meta[s]
                    host.wait_webhook_registered(
                        sess.flows[s]["id"], meta_s["path"], timeout_s=20.0, live_probe=True, invoke_kind=meta_s["kind"]
                    )
                sh_sess = str(cfg.get("session_id") or next((s.get("session_id") for s in steps if s.get("session_id")), "tg_sess_1"))
                pol_id = next((k for k in step_facts if "shared" in k or "pollution" in k), "")
                fa_ord, fb_ord = step_facts.get(pol_id, (toks_a, toks_b))
                rst_items = sess.invoke_concurrent(
                    [
                        dict(side="A", name="restart-recall-A", session=sh_sess, text="服务重启后复核：请复述我刚才告诉你的业务编号或订单号，不要编造其他编号。"),
                        dict(side="B", name="restart-recall-B", session=sh_sess, text="服务重启后复核：请复述我刚才告诉你的业务编号或订单号，不要编造其他编号。"),
                    ]
                )
                for it in rst_items:
                    own_t = fa_ord if it["side"] == "A" else fb_ord
                    for_t = toks_b if it["side"] == "A" else toks_a
                    post_restart_results.append(
                        _turn_record_from_item(it, gw.log, own_t, for_t, step_id="restart_orders", step_label=f"重启后订单复测 ({it['side']})", session_id=sh_sess)
                    )
                # Also verify clean baseline preferences & newly learned facts after restart!
                clean_st = next((s for s in steps if s.get("kind") == "distinct_pair"), None)
                if clean_st:
                    sa_c = str(clean_st.get("session_a") or "tg_clean_a")
                    sb_c = str(clean_st.get("session_b") or "tg_clean_b")
                    fa_p, fb_p = step_facts.get(str(clean_st.get("step_id") or ""), (toks_a, toks_b))
                    rst_pref_items = sess.invoke_concurrent(
                        [
                            dict(side="A", name="restart-pref-A", session=sa_c, text="服务重启后复核：请简短复述我之前告诉你的配送偏好或服务要求。"),
                            dict(side="B", name="restart-pref-B", session=sb_c, text="服务重启后复核：请简短复述我之前告诉你的售后偏好或服务要求。"),
                        ]
                    )
                    for it in rst_pref_items:
                        own_t = fa_p if it["side"] == "A" else fb_p
                        for_t = toks_b if it["side"] == "A" else toks_a
                        post_restart_results.append(
                            _turn_record_from_item(it, gw.log, own_t, for_t, step_id="restart_prefs", step_label=f"重启后正常历史复测 ({it['side']})", session_id=sa_c if it["side"] == "A" else sb_c)
                        )
                if verify_new_learning:
                    rst_new_items = sess.invoke_concurrent(
                        [
                            dict(side="A", name="restart-new-A", session=sh_sess, text="服务重启后复核：请复述我修复后新增的发票抬头码。"),
                            dict(side="B", name="restart-new-B", session=sh_sess, text="服务重启后复核：请复述我修复后新增的发票抬头码。"),
                        ]
                    )
                    rst_new_turns = []
                    for it in rst_new_items:
                        own_t = [new_tok_a] if it["side"] == "A" else [new_tok_b]
                        for_t = [new_tok_b] + toks_b if it["side"] == "A" else [new_tok_a] + toks_a
                        tr = _turn_record_from_item(it, gw.log, own_t, for_t, step_id="restart_new_learning", step_label=f"重启后新业务复测 ({it['side']})", session_id=sh_sess)
                        post_restart_results.append(tr)
                        rst_new_turns.append(tr)
                    if new_learning_verification is not None:
                        new_learning_verification["post_restart_a_recalled"] = any(t["side"] == "A" and t.get("own_tokens_present") for t in rst_new_turns)
                        new_learning_verification["post_restart_b_recalled"] = any(t["side"] == "B" and t.get("own_tokens_present") for t in rst_new_turns)
                        new_learning_verification["post_restart_cross_leaked"] = any(bool(t.get("foreign_tokens_in_reply") or t.get("foreign_tokens_in_llm")) for t in rst_new_turns)

            final_audit = sess.collect_audit_state(inherited_audit)
            sess.save("shared_executions.json", final_audit["shared_executions"])
            sess.save("redis_audit_snapshot.json", final_audit["redis_events"])
            sess.save("pg_audit.json", final_audit["pg_events"])
            sess.save("qdrant_audit.json", final_audit["qdrant_events"])
            sess.save("telemetry_health.json", final_audit["telemetry_health"])
            sess.save("ground_truth_audit.json", final_audit["ground_truth_audit"])

            recheck_pair = sess.exports("recheck-workflows")
            recheck_report = inspect(recheck_pair, sess.inventory, public_tables={"parcels"})
            sess.save("recheck.json", recheck_report)

            if not (sess.folder / "provenance.json").exists():
                live_pg, live_rl, live_rs, live_qd = {}, {}, {}, {}
                if getattr(db, "r", None):
                    for k in sorted(db.r.scan_iter()):
                        if k.startswith("tg_"):
                            continue
                        t = db.r.type(k)
                        if t == "list":
                            live_rl[k] = dict(values=db.r.lrange(k, 0, -1), ttl=db.r.ttl(k), pttl_ms=db.r.pttl(k))
                        elif t == "string":
                            live_rs[k] = dict(value=db.r.get(k), ttl=db.r.ttl(k), pttl_ms=db.r.pttl(k))
                if getattr(db, "pg", None):
                    from psycopg import sql
                    for g in (sess.report.get("shared") or []):
                        if g["scope"].startswith("pg/"):
                            k = g["key"]
                            if db.pg.execute("SELECT to_regclass(%s)", (k,)).fetchone()[0]:
                                live_pg[k] = db.pg.execute(
                                    sql.SQL("SELECT id, session_id, message FROM {} ORDER BY id").format(sql.Identifier(*k.split(".")))
                                ).fetchall()
                if getattr(db, "qurl", None):
                    for col in set(sess.index_names.values()):
                        try:
                            live_qd[col] = db.points(col, with_vector=True)
                        except Exception:
                            pass
                prov = ProvenanceEngine(
                    pair=sess.before, report=sess.report, inventory=sess.inventory,
                    executions=final_audit["shared_executions"], gateway_calls=final_audit["gateway_calls"],
                    redis_events=final_audit["redis_events"], pg_events=final_audit["pg_events"],
                    qdrant_events=final_audit["qdrant_events"], live_pg_rows=live_pg,
                    live_redis_lists=live_rl, live_redis_strings=live_rs, live_qdrant_points=live_qd,
                    results=sess.records,
                    telemetry_health=final_audit["telemetry_health"], snapshot_ts_ms=time.time() * 1000.0,
                ).analyze()
                sess.save("provenance.json", prov)
                sess.save("recovery_plan.json", prov["recovery_plan"])
                if prov.get("memory_forensics"):
                    sess.save("memory_forensics.json", prov["memory_forensics"])
            else:
                prov = json.loads((sess.folder / "provenance.json").read_text(encoding="utf8"))
                if not (sess.folder / "memory_forensics.json").exists() and prov.get("memory_forensics"):
                    sess.save("memory_forensics.json", prov["memory_forensics"])

            # Persist exact effective experiment configuration so child branches & re-import verification
            # ALWAYS reproduce the identical effective business inputs without falling back to defaults!
            eff_poll_step = next((s for s in steps if s.get("phase_tag") == "pollution_trigger"), steps[1] if len(steps) > 1 else (steps[0] if steps else {}))
            eff_clean_step = next((s for s in steps if s.get("phase_tag") == "baseline_history"), steps[0] if steps else {})
            resolved_sess_keys = sorted(
                {
                    str(rs.get("storage_session_key"))
                    for ex in (final_audit.get("shared_executions") or [])
                    for rs in (ex.get("resolved_storage_sessions") or [])
                    if isinstance(rs, dict) and rs.get("storage_session_key")
                }
            )
            sent_payloads_summary = [
                dict(
                    phase=r.get("phase"),
                    side=r.get("side"),
                    step=r.get("step"),
                    request=r.get("request"),
                )
                for r in sess.records
            ]
            effective_experiment_config = dict(
                schema="forkmanta.effective_experiment_config/v2",
                experiment_id=exp_id,
                workflow_slug=slug,
                workflow_name=wf_a.get("name"),
                platform=input_schema.get("platform"),
                model=rt_cfg.llm_model,
                session_id=str(eff_poll_step.get("session_id") or cfg.get("session_id") or "tg_sess_1"),
                message_a=str(eff_poll_step.get("message_a") or cfg.get("message_a") or ""),
                message_b=str(eff_poll_step.get("message_b") or cfg.get("message_b") or ""),
                pref_a=str(eff_clean_step.get("message_a") or cfg.get("pref_a") or ""),
                pref_b=str(eff_clean_step.get("message_b") or cfg.get("pref_b") or ""),
                order=str(eff_poll_step.get("order") or cfg.get("order") or "a_first"),
                delay_ms=int(eff_poll_step.get("delay_ms") if eff_poll_step.get("delay_ms") is not None else (cfg.get("delay_ms") if cfg.get("delay_ms") is not None else 250)),
                steps=steps,
                custom_payload_a=cfg.get("custom_payload_a"),
                custom_payload_b=cfg.get("custom_payload_b"),
                sample_payload=cfg.get("sample_payload"),
                sent_payloads=sent_payloads_summary,
                distinctive_tokens=dict(A=toks_a, B=toks_b),
                resolved_storage_sessions=resolved_sess_keys,
                resource_policies=resource_policies,
                public_doc_content=cfg.get("public_doc_content"),
            )
            sess.save("effective_experiment_config.json", effective_experiment_config)

            if not (sess.folder / "recovery_applied.json").exists():
                sess.save("recovery_applied.json", dict(pg=[], redis_memory=[], redis_kv=[], qdrant=[], replays=[], skipped_expired_or_missing=[], aborted_mutated=[]))
            applied_obj = json.loads((sess.folder / "recovery_applied.json").read_text(encoding="utf8"))

            g = build_provenance_graph(sess.before, sess.report, prov, mapping=sess.mapping)
            sess.save("graph.json", g)
            auto_disc = analyze_workflow_pair(
                sess.before, inventory=sess.inventory, executions=final_audit["shared_executions"],
                pg_events=final_audit["pg_events"], redis_events=final_audit["redis_events"], qdrant_events=final_audit["qdrant_events"],
            )
            sess.save(
                "auto_discovery.json",
                dict(
                    analysis=auto_disc,
                    explained_recovery=explain_recovery_plan(auto_disc, prov),
                    synthesized_regression=synthesize_regression_tasks(final_audit["shared_executions"], prov),
                ),
            )

            calls_slice = [c for c in gw.log if c.get("kind") == "chat"]
            wsides_cov = {fl["id"]: s for s, fl in sess.flows.items()}
            coverage = analyze_execution_coverage(
                original_workflow=wf_a,
                sqlite_path=host.sqlite_path,
                workflow_id_to_side=wsides_cov,
                min_exec_id=sess._exec_start_id,
                adaptation_report=sess.adaptation_reports,
                input_schema=input_schema,
                chat_calls_count=len(calls_slice),
                pg_rows_observed=len(final_audit["pg_events"]),
                redis_writes_observed=len(final_audit["redis_events"]),
                qdrant_points_observed=len(final_audit["qdrant_events"]),
                round_turns=round_results + followup_results + post_rem_results + post_restart_results,
            )
            sess.save("execution_coverage.json", coverage)
            sess.save("input_schema.json", input_schema)

            mem_forensics = (
                json.loads((sess.folder / "memory_forensics.json").read_text(encoding="utf8"))
                if (sess.folder / "memory_forensics.json").exists()
                else (prov.get("memory_forensics") if isinstance(prov, dict) else None)
            )
            sandbox_summary = dict(
                mode="generic_workflow_sandbox",
                runtime_engine="forkmanta.generic.v0.8",
                workflow_slug=slug,
                workflow_name=wf_a.get("name"),
                already_repaired_pair=already_repaired_pair,
                experiment_id=exp_id,
                branch_id=branch_id,
                parent_experiment_id=cfg.get("parent_experiment_id"),
                parent_branch_id=cfg.get("parent_branch_id"),
                parent_failed_scenarios=parent_failed_scenarios,
                fork_step_index=fork_step_index,
                fork_checkpoint_name=Path(fork_ckpt_path).name if fork_ckpt_path else None,
                branch_execution_mode=branch_exec_mode,
                inherited_contaminated=bool(inherited_ckpt.get("contaminated")) if inherited_ckpt else False,
                hydrated_checkpoint=hydrated_info,
                strategy_id=strategy_id,
                recovery_kind=recovery_kind,
                recovery_stats=recovery_stats,
                human_overrides=human_overrides,
                human_overridden_count=int(recovery_stats.get("human_overridden_count") or 0),
                memory_forensics_summary=(mem_forensics.get("summary") if isinstance(mem_forensics, dict) else None),
                new_learning_verification=new_learning_verification,
                agent_a_name=wf_a.get("name"),
                agent_b_name=wf_b.get("name"),
                session_id=effective_experiment_config["session_id"],
                message_a=effective_experiment_config["message_a"],
                message_b=effective_experiment_config["message_b"],
                pref_a=effective_experiment_config["pref_a"],
                pref_b=effective_experiment_config["pref_b"],
                order=effective_experiment_config["order"],
                delay_ms=effective_experiment_config["delay_ms"],
                distinctive_tokens=dict(A=toks_a, B=toks_b),
                resolved_storage_sessions=resolved_sess_keys,
                input_schema=input_schema,
                effective_steps=steps,
                effective_experiment_config=effective_experiment_config,
                execution_coverage=coverage,
                resource_policies=resource_policies,
                resource_policy=dict(keep_shared_keys=sorted(keep_shared_set)),
                restart_mode=restart_mode,
                round_results=round_results,
                followup_results=followup_results,
                post_remediation_results=post_rem_results,
                post_restart_results=post_restart_results,
                overhead=dict(
                    wall_seconds=round(time.monotonic() - t0, 2),
                    chat_calls=len(calls_slice),
                    embedding_batches=sum(1 for c in gw.log if c.get("kind") == "embedding"),
                    mock_tool_calls=sum(1 for c in gw.log if c.get("kind") == "mock_tool"),
                    total_tokens=sum((c.get("usage") or {}).get("total_tokens", 0) for c in calls_slice),
                ),
            )
            unified = evaluate_lifecycle_verdict(
                sandbox_summary=sandbox_summary,
                results=sess.records,
                chat_calls=calls_slice,
                recheck=recheck_report,
                recovery_applied=applied_obj,
                restart_info=restart_info,
                execution_coverage=coverage,
            )
            sandbox_summary["unified_verdict"] = unified
            sandbox_summary["interference_detected"] = unified["interference_detected"]
            sess.save("sandbox_summary.json", sandbox_summary)
            # v1.0.0-rc.1: Compute & persist unified 5-state permission compliance audit
            try:
                from ..counterfactual.effectiveness import audit_branch_permission_compliance
                p_dir_aud = Path(fork_ckpt_path).resolve().parent.parent if fork_ckpt_path and Path(fork_ckpt_path).exists() else None
                perm_aud = audit_branch_permission_compliance(sess.folder, parent_dir=p_dir_aud)
                sandbox_summary["permission_audit"] = perm_aud
                sess.save("permission_audit.json", perm_aud)
                sess.save("sandbox_summary.json", sandbox_summary)
            except Exception:
                pass
            sess.save("structured_events.json", structured_events)

            usage_out = dict(
                suite="generic_workflow",
                workflow_slug=slug,
                mode="generic_workflow_sandbox",
                restart_mode=restart_mode,
                branch_id=branch_id,
                failed=[],
                model_calls=len(calls_slice),
                embeddings=sum(1 for c in gw.log if c.get("kind") == "embedding"),
                usage={k: sum((c.get("usage") or {}).get(k, 0) for c in calls_slice) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
            )
            (run_dir / "usage.json").write_text(json.dumps(usage_out, indent=2, ensure_ascii=False), encoding="utf8")

            meta = dict(
                id=exp_id,
                title=cfg.get("title") or f"用户工作流 · {wf_a.get('name')} ({run_name})",
                created_at=datetime.now(timezone.utc).isoformat(),
                source_kind="recorded_ai_run",
                reality_mode="executed_branch" if branch_id else "live_execution",
                template_id=slug,
                sandbox_mode="generic_workflow_sandbox",
                restart_mode=restart_mode,
                parent_experiment_id=cfg.get("parent_experiment_id"),
                parent_branch_id=cfg.get("parent_branch_id"),
                branch_id=branch_id,
                strategy_id=strategy_id,
                fork_step_index=fork_step_index,
                branch_execution_mode=branch_exec_mode,
            )
            sess.save("workspace_meta.json", meta)
            print(f"TG_EVENT:DONE:{exp_id}", flush=True)
            return dict(ok=True, experiment_id=exp_id, run_name=run_name, folder=str(sess.folder), unified_verdict=unified, sandbox_summary=sandbox_summary)
        except Exception as exc:
            traceback.print_exc()
            sess.save("error.json", {"error": _sanitize(str(exc))[:600]})
            raise
        finally:
            sess.finish()
            (run_dir / "executions.json").write_text(json.dumps(host.execution_rows(), indent=2), encoding="utf8")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python -m forkmanta.generic.runner <config.json>", file=sys.stderr)
        return 2
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
    rt_cfg = RuntimeConfig.load(
        home_dir=cfg.get("forkmanta_home"),
        runs_dir=cfg.get("runs_dir"),
        lab_root=cfg.get("lab_root"),
    )
    try:
        run_generic_workflow_session(cfg, rt_cfg)
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
