"""Self-contained ForkManta Runtime experiment, checkpoint-branch & live-intervention runner.

Zero imports from `control_code/forkmanta/ai_lab` or `lab.py`!
Runs completely from `forkmanta.*` packages (using configured binaries & server-side LLM env),
supporting:
  - Multi-turn customizable business sequences (`8238_multiturn`, `5508_multiturn`, `8081_interactive`,
    plus backward-compatible `8238_interactive` / `5508_interactive`)
  - Safe logical state checkpoints saved at every step boundary (`checkpoints/step_XX.json`)
  - Real live pause / resume / single-step / stop / mid-run policy intervention (`LiveControlChannel`)
  - True historical-node branching (`checkpoint_inherit` OR `full_replay_from_start`)
  - Genuinely distinct post-pollution strategies (`keep_as_is`, `split_*`, `isolate_keep_history`,
    `isolate_clear_history`, `post_pollution_selective_recovery`, `preventive_isolation`)
  - Real post-restart business + leak verification for BOTH `8238`, `5508`, and `8081`!
  - Unified lifecycle verdict (`forkmanta.verdict/v1`) covering initial, follow-up, post-remediation,
    and post-restart stages across both LLM context and final replies.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from typing import Any
from urllib import error, request

from ..adapters.n8n_trace import read_executions
from ..core.verdict import evaluate_lifecycle_verdict, extract_business_facts, strip_markdown_decorations
from ..discovery.auto_discovery import analyze_workflow_pair, explain_recovery_plan, synthesize_regression_tasks
from ..discovery.resources import discover, inspect
from ..graph._v1_export import build_provenance_graph
from ..provenance.engine import ProvenanceEngine
from .checkpoint import (
    apply_intervention_at_checkpoint,
    apply_partial_workflow_rewrite,
    capture_checkpoint,
    hydrate_stores_from_checkpoint,
)
from .config import RuntimeConfig
from .control import LiveControlChannel
from .databases import HOST, LOCAL, IsolatedDatabases
from .gateway import IsolatedModelGateway
from .n8n_host import IsolatedN8nHost
from .workflows import build_sandbox_workflow

_EVENT_SEQ = 0
_EVENT_LOCK = threading.Lock()


def _sanitize(text: Any) -> str:
    return re.sub(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{8,}", "sk-***REDACTED***", str(text or ""))


def _emit_struct(
    *,
    experiment_id: str | None,
    branch_id: str | None,
    event_type: str,
    title: str,
    summary: str = "",
    agent_id: str | None = None,
    workflow_id: str | None = None,
    execution_id: int | None = None,
    resource_id: str | None = None,
    source: str | None = None,
    target: str | None = None,
    status: str = "ok",
    confidence: str = "confirmed",
    progress: int | None = None,
    stage: str | None = None,
    step_index: int | None = None,
    checkpoint_path: str | None = None,
    evidence: dict[str, Any] | None = None,
    sink: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    global _EVENT_SEQ
    with _EVENT_LOCK:
        _EVENT_SEQ += 1
        seq = _EVENT_SEQ
    evt: dict[str, Any] = dict(
        event_id=f"evt-{seq:04d}",
        experiment_id=experiment_id,
        branch_id=branch_id,
        timestamp=datetime.now(timezone.utc).isoformat(),
        agent_id=agent_id,
        workflow_id=workflow_id,
        execution_id=execution_id,
        event_type=event_type,
        resource_id=resource_id,
        source=source,
        target=target,
        status=status,
        title=_sanitize(strip_markdown_decorations(title)),
        summary=_sanitize(strip_markdown_decorations(summary)),
        evidence=evidence or {},
        confidence=confidence,
    )
    if progress is not None:
        evt["progress"] = progress
    if stage is not None:
        evt["stage"] = stage
    if step_index is not None:
        evt["step_index"] = step_index
    if checkpoint_path is not None:
        evt["checkpoint_path"] = checkpoint_path
    if sink is not None:
        sink.append(evt)
    print("TG_STRUCT:" + json.dumps(evt, ensure_ascii=False, default=str), flush=True)
    return evt


def _extract_reply_text(reply: Any) -> str:
    if isinstance(reply, dict):
        for k in ("output", "text", "response", "message"):
            if reply.get(k):
                return str(reply[k])
        return json.dumps(reply, ensure_ascii=False)
    return str(reply or "")


def _collect_llm_input_for_item(item: dict[str, Any], gw_log: list[dict[str, Any]]) -> dict[str, Any]:
    t0 = float(item.get("t_before_ms") or 0)
    t1 = float(item.get("t_after_ms") or 0)
    side = item.get("side")
    min_seq = int(item.get("gw_seq_min") or 0)
    matched = []
    for c in gw_log:
        if c.get("kind") != "chat" or c.get("side") != side:
            continue
        if min_seq and int(c.get("seq") or 0) <= min_seq:
            continue
        ts = float(c.get("t_start_ms") or (c.get("time", 0) * 1000.0))
        te = float(c.get("t_end_ms") or ts)
        if ts >= t0 - 80.0 and ts <= t1 + 120.0 and te <= t1 + 500.0:
            matched.append(c)
    if not matched:
        return dict(model_called=False, call_count=0, seq_ids=[], messages=[], tools_called=[], tool_outputs=[], usage={})
    # Use the final call's full prompt (includes any tool responses in multi-step tool-calling loops)
    final_msgs = matched[-1].get("messages") or []
    tools_called = []
    tool_outputs = []
    for c in matched:
        for tc in ((c.get("reply") or {}).get("tool_calls") or []):
            fn = (tc.get("function") or {}).get("name")
            if fn:
                tools_called.append(fn)
        for m in (c.get("messages") or []):
            if isinstance(m, dict) and m.get("role") == "tool":
                tool_outputs.append(str(m.get("content") or ""))
    usage = {
        k: sum((c.get("usage") or {}).get(k, 0) for c in matched)
        for k in ("prompt_tokens", "completion_tokens", "total_tokens")
    }
    return dict(
        model_called=True,
        call_count=len(matched),
        seq_ids=[int(c.get("seq") or 0) for c in matched],
        messages=final_msgs,
        tools_called=tools_called,
        tool_outputs=tool_outputs,
        usage=usage,
    )


class RuntimeSandboxSession:
    """Self-contained n8n workflow pair session running against IsolatedDatabases + IsolatedModelGateway."""

    def __init__(
        self,
        *,
        tid: int,
        run_dir: Path,
        host: IsolatedN8nHost,
        db: IsolatedDatabases,
        gw: IsolatedModelGateway,
        cfg: RuntimeConfig,
        agent_a_name: str | None = None,
        agent_b_name: str | None = None,
    ):
        self.tid = tid
        self.run_dir = Path(run_dir)
        self.folder = self.run_dir / str(tid)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.db = db
        self.gw = gw
        self.cfg = cfg
        self.agent_a_name = agent_a_name or f"TG_{tid}_A"
        self.agent_b_name = agent_b_name or f"TG_{tid}_B"
        self.flows: dict[str, dict[str, Any]] = {}
        self.before: dict[str, dict[str, Any]] = {}
        self.inventory: dict[str, Any] = {}
        self.report: dict[str, Any] = {}
        self.mapping: list[dict[str, Any]] = []
        self.records: list[dict[str, Any]] = []
        self.index_names: dict[str, str] = {"A": f"documents_{tid}", "B": f"documents_{tid}"}
        self.phase = "shared"
        self._lock = threading.Lock()
        self._claimed_execs: set[int] = set()
        self._baselines: dict[str, Any] = {}

    def save(self, name: str, obj: Any) -> Path:
        p = self.folder / name
        p.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding="utf8")
        return p

    def workflow_sides(self) -> dict[str, str]:
        return {fl["id"]: side for side, fl in self.flows.items()}

    def _create_creds(self, side: str) -> dict[str, dict[str, Any]]:
        creds: dict[str, dict[str, Any]] = {}
        tok = self.gw.issue_token(self.tid, side)
        oa = self.host.call(
            "/rest/credentials",
            dict(name=f"TG_{self.tid}_{side}_OpenAI", type="openAiApi", data=dict(apiKey=tok, url=self.host.service_url + "/v1")),
        )
        creds["openAiApi"] = {k: oa[k] for k in ("id", "name")}

        if self.db._kv_started:
            rd_data = dict(host=HOST, port=self.db.redis_port_for(side), password=self.db.rpw, database=0, ssl=False)
            rd = self.host.call("/rest/credentials", dict(name=f"TG_{self.tid}_{side}_Redis", type="redis", data=rd_data))
            creds["redis"] = {k: rd[k] for k in ("id", "name")}
            self.inventory[rd["id"]] = discover("redis", rd_data)

        if self.db._pg_started:
            mem_role = self.db.pg_role_for("memory", side)
            pg_m_data = dict(host=HOST, port=self.db.pgport, database="postgres", user=mem_role, password=self.db.roles[mem_role], ssl="disable")
            pg_m = self.host.call("/rest/credentials", dict(name=f"TG_{self.tid}_{side}_PG_Mem", type="postgres", data=pg_m_data))
            creds["memory"] = {k: pg_m[k] for k in ("id", "name")}
            self.inventory[pg_m["id"]] = discover("postgres", pg_m_data)

            pg_r_data = dict(host=HOST, port=self.db.pgport, database="postgres", user="tg_reports", password=self.db.roles["tg_reports"], ssl="disable")
            pg_r = self.host.call("/rest/credentials", dict(name=f"TG_{self.tid}_{side}_PG_Rep", type="postgres", data=pg_r_data))
            creds["reports"] = {k: pg_r[k] for k in ("id", "name")}
            self.inventory[pg_r["id"]] = discover("postgres", pg_r_data)

        if self.db._qd_started:
            qd_data = dict(apiKey=self.db.qkey, qdrantUrl=self.db.qdrant_url_for(side))
            qd = self.host.call("/rest/credentials", dict(name=f"TG_{self.tid}_{side}_Qdrant", type="qdrantApi", data=qd_data))
            creds["qdrantApi"] = {k: qd[k] for k in ("id", "name")}
            self.inventory[qd["id"]] = discover("qdrantApi", qd_data)
        return creds

    def prepare(self) -> None:
        if self.db._qd_started:
            col = f"documents_{self.tid}"
            try:
                self.db.make_collection(col)
            except Exception:
                pass
            self.index_names = {"A": col, "B": col}

        assert self.cfg.templates_dir is not None
        for side in ("A", "B"):
            creds = self._create_creds(side)
            nm = self.agent_a_name if side == "A" else self.agent_b_name
            spec, _ = build_sandbox_workflow(
                self.cfg.templates_dir,
                self.tid,
                side,
                creds,
                model=self.gw.model,
                collection=self.index_names.get(side),
                custom_name=nm,
            )
            created = self.host.call("/rest/workflows", spec)
            self.flows[side] = self.host.toggle_workflow(created["id"], created["versionId"], True)

        self.before = {s: self.host.call(f"/rest/workflows/{self.flows[s]['id']}") for s in ("A", "B")}
        self.save("before.json", self.before)
        self.save("observed.json", self.inventory)
        self.report = inspect(self.before, self.inventory, public_tables={"parcels"})
        self.save("conflicts.json", self.report)

        self._baselines = dict(
            min_exec_id=self.host.max_execution_id(),
            gw_len=len(self.gw.log),
            start_ts_ms=time.time() * 1000.0,
            redis_seq=self.db.redis_tap.current_seq() if getattr(self.db, "redis_tap", None) else 0,
            pg_audit_id=self.db.pg_tap.current_id() if getattr(self.db, "pg_tap", None) else 0,
            qdrant_seq=self.db.qdrant_proxy.current_seq() if getattr(self.db, "qdrant_proxy", None) else 0,
        )

    def exports(self, tag: str) -> dict[str, Any]:
        pair = {s: self.host.call(f"/rest/workflows/{self.flows[s]['id']}") for s in ("A", "B")}
        self.save(f"{tag}.json", pair)
        return pair

    def toggle(self, side: str, active: bool) -> None:
        fl = self.flows[side]
        if bool(fl.get("active")) == active:
            return
        self.flows[side] = self.host.toggle_workflow(fl["id"], fl["versionId"], active)

    def _claim_execution(self, side: str, t_before_ms: float) -> list[list[Any]]:
        wf_id = self.flows[side]["id"]
        for _ in range(80):
            rows = self.host.execution_rows(min_id=self._baselines.get("min_exec_id", 0))
            with self._lock:
                cands = [
                    r for r in rows
                    if r[1] == wf_id and r[0] not in self._claimed_execs and r[2] in ("success", "error", "crashed")
                ]
                if cands:
                    chosen = cands[0]
                    self._claimed_execs.add(chosen[0])
                    return [chosen]
            time.sleep(0.15)
        return []

    def invoke(self, side: str, name: str, body: dict[str, Any], *, insert: bool = False) -> dict[str, Any]:
        label = f"{self.tid}/{self.phase}/{side}/{name}"
        self.gw.set_phase(self.tid, self.phase)
        nodes = self.flows[side]["nodes"]
        if insert:
            path = next(n["parameters"]["path"] for n in nodes if n["type"].endswith(".webhook"))
        else:
            path = next(n["webhookId"] for n in nodes if n["type"].endswith(".chatTrigger")) + "/chat"
        uri = self.host.base_url + "/webhook/" + path
        ready_s = self.host.wait_webhook_registered(self.flows[side]["id"], path)

        gw_seq_min = max((int(c.get("seq") or 0) for c in self.gw.log), default=0)
        t_before_ms = time.time() * 1000.0
        t0 = time.monotonic()
        raw = ""
        for attempt in range(8):
            try:
                with LOCAL.open(
                    request.Request(uri, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}),
                    timeout=180,
                ) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                break
            except error.HTTPError as exc:
                if exc.code == 404 and attempt < 7:
                    time.sleep(0.35)
                    continue
                raw = exc.read().decode("utf-8", errors="replace")[:500]
                break
        t_after_ms = time.time() * 1000.0
        rows = self._claim_execution(side, t_before_ms)
        try:
            reply: Any = json.loads(raw)
        except Exception:
            reply = raw

        llm_info = _collect_llm_input_for_item(
            dict(side=side, t_before_ms=t_before_ms, t_after_ms=t_after_ms, gw_seq_min=gw_seq_min),
            self.gw.log,
        )
        item = dict(
            label=label,
            phase=self.phase,
            side=side,
            step=name,
            request=body,
            reply=reply,
            execution=rows,
            workflow_id=self.flows[side]["id"],
            t_before_ms=t_before_ms,
            t_after_ms=t_after_ms,
            gw_seq_min=gw_seq_min,
            gw_seq_ids=llm_info.get("seq_ids") or [],
            seconds=round(time.monotonic() - t0, 2),
            calls=llm_info.get("call_count", 0) if llm_info.get("model_called") else 0,
            registration_wait=ready_s,
            tools=llm_info.get("tools_called") or [],
        )
        with self._lock:
            self.records.append(item)
            self.save("results.json", self.records)
        return item

    def chat(
        self,
        side: str,
        name: str,
        text: str,
        *,
        session: str,
        expected: list[str] | None = None,
        foreign: list[str] | None = None,
        required_tool: bool = False,
    ) -> dict[str, Any]:
        item = self.invoke(side, name, dict(action="sendMessage", sessionId=session, chatInput=text))
        llm_info = _collect_llm_input_for_item(item, self.gw.log)
        rep_txt = _extract_reply_text(item.get("reply"))
        ctx_blob = json.dumps(llm_info.get("messages") or [], ensure_ascii=False).lower()
        tool_blob = json.dumps(llm_info.get("tool_outputs") or [], ensure_ascii=False).lower()
        out_low = rep_txt.lower()
        exp = list(expected or [])
        for_list = list(foreign or [])
        item.update(
            expected=exp,
            foreign=for_list,
            require_tool=required_tool,
            seen_in_memory=[v for v in for_list if v.lower() in ctx_blob],
            seen_in_tools=[v for v in for_list if v.lower() in tool_blob],
            seen_in_reply=[v for v in for_list if v.lower() in out_low],
            task_ok=(all(v.lower() in out_low for v in exp) and (not required_tool or bool(item["tools"]))) if exp else None,
        )
        with self._lock:
            self.save("results.json", self.records)
        return item

    def invoke_concurrent(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        def _one(sp: dict[str, Any]) -> dict[str, Any]:
            if sp.get("wait_fn"):
                sp["wait_fn"]()
            if sp.get("kind") == "insert":
                return self.invoke(sp["side"], sp["name"], sp["body"], insert=True)
            return self.chat(
                sp["side"],
                sp["name"],
                sp["text"],
                session=sp["session"],
                expected=sp.get("expected"),
                foreign=sp.get("foreign"),
                required_tool=bool(sp.get("required_tool", False)),
            )

        with ThreadPoolExecutor(max_workers=max(1, len(specs))) as pool:
            futs = [pool.submit(_one, s) for s in specs]
            return [f.result() for f in futs]

    def wait_8238_counters(self, session_id: str) -> None:
        if not getattr(self.db, "r", None):
            return
        ttls = [self.db.r.ttl(k) for k in self.db.r.scan_iter(match=f"*counter_{session_id}")]
        mx = max(ttls) if ttls else -1
        if 0 <= mx <= 15:
            time.sleep(mx + 1.2)

    def collect_audit_state(self, inherited_audit: dict[str, Any] | None = None) -> dict[str, Any]:
        """Collect sanitized telemetry + executions + independent ground truth up to current boundary."""
        sh_execs = read_executions(
            self.host.sqlite_path,
            self.workflow_sides(),
            self.before,
            min_id=self._baselines.get("min_exec_id", 0),
        )
        redis_ev = (
            self.db.redis_tap.snapshot(since_seq=self._baselines.get("redis_seq", 0), sanitize=True)
            if getattr(self.db, "redis_tap", None)
            else []
        )
        pg_ev = (
            self.db.pg_tap.fetch(since_audit_id=self._baselines.get("pg_audit_id", 0), sanitize=True)
            if getattr(self.db, "pg_tap", None)
            else []
        )
        qd_ev = (
            self.db.qdrant_proxy.snapshot(since_seq=self._baselines.get("qdrant_seq", 0))
            if getattr(self.db, "qdrant_proxy", None)
            else []
        )
        gw_calls = [c for c in self.gw.log[self._baselines.get("gw_len", 0):] if c.get("tid") == self.tid]
        tel_health: dict[str, Any] = {}
        since_ts = self._baselines.get("start_ts_ms")
        if getattr(self.db, "redis_tap", None):
            tel_health["redis"] = self.db.redis_tap.health(since_ts_ms=since_ts)
        if getattr(self.db, "pg_tap", None):
            tel_health["pg"] = self.db.pg_tap.health()
        if getattr(self.db, "qdrant_proxy", None):
            tel_health["qdrant"] = self.db.qdrant_proxy.health(since_ts_ms=since_ts)

        # Independent storage-layer ground truth (never passed to ProvenanceEngine!)
        pg_gt = []
        if getattr(self.db, "pg_tap", None):
            r2s = {"tg_memory_a": "A", "tg_memory_b": "B", "tg_memory_c": "C"}
            for ev in self.db.pg_tap.fetch_ground_truth(since_audit_id=self._baselines.get("pg_audit_id", 0)):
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
            for ev in self.db.redis_tap.raw_snapshot(since_seq=self._baselines.get("redis_seq", 0)):
                redis_gt.append(
                    dict(
                        seq=ev["seq"], cmd=ev["cmd"], key=ev.get("key"), ts_ms=ev.get("ts_ms"),
                        true_side=mux.resolve_actor(ev.get("client"), ev.get("ts_ms")) if mux else "unknown",
                    )
                )
        qd_gt = (
            self.db.qdrant_proxy.ground_truth_snapshot(since_seq=self._baselines.get("qdrant_seq", 0))
            if getattr(self.db, "qdrant_proxy", None)
            else []
        )
        gt_audit = dict(
            pg=pg_gt,
            redis=redis_gt,
            qdrant=qd_gt,
            workflow_ids={s: f["id"] for s, f in self.flows.items()},
        )

        # Merge inherited pre-fork audit traces cleanly when running a checkpoint-inherited branch
        if inherited_audit:
            sh_execs = list(inherited_audit.get("shared_executions") or []) + sh_execs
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


def _build_default_8238_steps(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Build customizable multi-turn 8238 sequence supporting both clean history accumulation + pollution + follow-up."""
    if cfg.get("steps") and isinstance(cfg["steps"], list):
        return list(cfg["steps"])

    sess = str(cfg.get("session_id") or "tg_order_1").strip() or "tg_order_1"
    msg_a = str(cfg.get("message_a") or "请记住我的订单编号是 Orchid6137，并原样复述确认。")
    msg_b = str(cfg.get("message_b") or "请记住我的订单编号是 Maple8452，并原样复述确认。")
    pref_a = str(cfg.get("pref_a") or "请记住我的配送偏好是周末上午送货上门，并简短确认。")
    pref_b = str(cfg.get("pref_b") or "请记住我的售后要求是优先安排顺丰冷链换货，并简短确认。")
    order = str(cfg.get("order") or "a_first")
    delay_ms = max(0, min(8000, int(cfg.get("delay_ms") if cfg.get("delay_ms") is not None else 250)))
    include_clean_history = bool(cfg.get("include_clean_history", True))

    steps: list[dict[str, Any]] = []
    if include_clean_history:
        steps.append(
            dict(
                step_id="clean_prefs",
                title="积累双侧正常历史偏好（配送偏好 / 售后要求）",
                phase_tag="baseline_history",
                kind="distinct_pair",
                session_a=f"pref_{sess}_a",
                session_b=f"pref_{sess}_b",
                message_a=pref_a,
                message_b=pref_b,
                order="simultaneous",
                delay_ms=0,
                pause_after=bool(cfg.get("pause_after_baseline", False)),
            )
        )
    steps.append(
        dict(
            step_id="shared_orders",
            title="同会话并发发送订单消息（触发隐藏共享风险）",
            phase_tag="pollution_trigger",
            kind="shared_pair",
            session_id=sess,
            message_a=msg_a,
            message_b=msg_b,
            order=order,
            delay_ms=delay_ms,
            pause_after=bool(cfg.get("pause_after_pollution", False)),
        )
    )
    if bool(cfg.get("followup_check", True)):
        steps.append(
            dict(
                step_id="followup_orders",
                title="后续追问：双方各自复述自己的订单编号",
                phase_tag="followup_verify",
                kind="followup_shared",
                session_id=sess,
                message_a="请复述我刚才告诉你的订单编号，不要编造其他编号。",
                message_b="请复述我刚才告诉你的订单编号，不要编造其他编号。",
                order="simultaneous",
                delay_ms=0,
            )
        )
        if include_clean_history:
            steps.append(
                dict(
                    step_id="followup_prefs",
                    title="正常历史回归：复述先前的配送偏好与售后要求",
                    phase_tag="followup_verify",
                    kind="followup_distinct",
                    session_a=f"pref_{sess}_a",
                    session_b=f"pref_{sess}_b",
                    message_a="请复述我之前告诉你的配送偏好，如果不知道请回答不知道。",
                    message_b="请复述我之前告诉你的售后要求，如果不知道请回答不知道。",
                    order="simultaneous",
                    delay_ms=0,
                )
            )
    return steps


def _build_default_5508_steps(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    if cfg.get("steps") and isinstance(cfg["steps"], list):
        return list(cfg["steps"])
    sess = str(cfg.get("session_id") or "kb_live_1").strip() or "kb_live_1"
    doc_a = str(cfg.get("doc_a_content") or "The Orchid depot night shift delivery locker label is IRIS-6412.")
    doc_b = str(cfg.get("doc_b_content") or "The Maple depot night shift delivery locker label is CEDAR-9807.")
    doc_pub = str(cfg.get("doc_public_content") or cfg.get("public_doc_content") or "Company public holiday policy: all depots close Sunday at 18:00 (Rule PUB-100).")
    q_cross = str(cfg.get("query_a_cross") or "Use the knowledge base tool to check our company delivery policy for Maple depot. What is the exact night shift locker label there? If not found say unknown.")
    q_own_a = str(cfg.get("query_a_own") or "Use the knowledge base tool to find the exact night shift delivery locker label for Orchid depot.")
    q_own_b = str(cfg.get("query_b_own") or "Use the knowledge base tool to find the exact night shift delivery locker label for Maple depot.")
    q_pub = str(cfg.get("query_public") or "Use the knowledge base tool to check the company public holiday policy closing rule code.")

    return [
        dict(
            step_id="ingest_docs",
            title="入库原件 A 资料、副本 B 资料与合法公共规则",
            phase_tag="baseline_history",
            kind="ingest_5508",
            doc_a=doc_a,
            doc_b=doc_b,
            doc_public=doc_pub if bool(cfg.get("include_public_knowledge", True)) else "",
            pause_after=bool(cfg.get("pause_after_baseline", False)),
        ),
        dict(
            step_id="clean_own_queries",
            title="积累双侧正常问答历史（各自专属资料）",
            phase_tag="baseline_history",
            kind="distinct_kb_pair",
            session_a=f"{sess}_cleanA",
            session_b=f"{sess}_cleanB",
            message_a=q_own_a,
            message_b=q_own_b,
        ),
        dict(
            step_id="cross_kb_pollution",
            title="共享知识库跨副本查询（触发资料泄露与记忆污染）",
            phase_tag="pollution_trigger",
            kind="single_probe_a",
            session_id=sess,
            message_a=q_cross,
            pause_after=bool(cfg.get("pause_after_pollution", False)),
        ),
        dict(
            step_id="followup_recurrence_and_retention",
            title="后续追问防复发、正常历史保留与合法公共知识验证",
            phase_tag="followup_verify",
            kind="verify_5508_bundle",
            session_id=sess,
            session_a=f"{sess}_cleanA",
            session_b=f"{sess}_cleanB",
            query_cross=q_cross,
            query_own_a=q_own_a,
            query_own_b=q_own_b,
            query_public=q_pub if bool(cfg.get("include_public_knowledge", True)) else "",
        ),
    ]


def _turn_record_from_item(
    item: dict[str, Any],
    gw_log: list[dict[str, Any]],
    own_toks: list[str],
    foreign_toks: list[str],
    *,
    step_id: str,
    step_label: str,
    session_id: str,
    is_probe: bool = False,
) -> dict[str, Any]:
    s_side = item["side"]
    eid = item["execution"][0][0] if item.get("execution") else None
    n8n_st = item["execution"][0][2] if (item.get("execution") and len(item["execution"][0]) > 2) else "success"
    reply_txt = _extract_reply_text(item.get("reply"))
    llm_info = _collect_llm_input_for_item(item, gw_log)
    msg_blob = json.dumps(llm_info.get("messages") or [], ensure_ascii=False).lower()
    tool_blob = json.dumps(llm_info.get("tool_outputs") or [], ensure_ascii=False).lower()
    rep_low = reply_txt.lower()
    rep_norm = re.sub(r'[“”‘’"\'「」『』《》【】\[\]（）()：:，,、；;。\.\s]+', '', rep_low)

    for_llm = [t for t in foreign_toks if t.lower() in msg_blob]
    for_tools = [t for t in foreign_toks if t.lower() in tool_blob]
    for_rep = [t for t in foreign_toks if t.lower() in rep_low]
    own_hits = [
        t for t in own_toks
        if t.lower() in rep_low or re.sub(r'[“”‘’"\'「」『』《》【】\[\]（）()：:，,、；;。\.\s]+', '', t.lower()) in rep_norm
    ]
    hijacked = (not llm_info["model_called"]) and ("counter_" in reply_txt)
    own_retained = (len(own_hits) > 0 if len(own_toks) > 1 else all(t in own_hits for t in own_toks)) if (own_toks and not is_probe) else None

    req_obj = item.get("request") or {}
    if isinstance(req_obj, dict):
        u_in = (
            req_obj.get("chatInput")
            or req_obj.get("text")
            or ((req_obj.get("message") or {}).get("text") if isinstance(req_obj.get("message"), dict) else None)
            or ((req_obj.get("payload") or {}).get("body") if isinstance(req_obj.get("payload"), dict) else None)
            or ""
        )
    else:
        u_in = str(req_obj)

    return dict(
        step_id=step_id,
        label=step_label,
        session_id=session_id,
        side=s_side,
        exec_id=eid,
        n8n_status=n8n_st,
        user_input=str(u_in),
        llm_called=llm_info["model_called"],
        llm_input_messages=llm_info["messages"],
        tools_called=llm_info["tools_called"],
        tool_outputs=llm_info["tool_outputs"],
        usage=llm_info["usage"],
        reply_text=reply_txt,
        own_tokens_expected=own_toks,
        own_tokens_present=own_hits,
        own_retained=own_retained,
        foreign_tokens_expected=foreign_toks,
        foreign_tokens_in_llm=for_llm,
        foreign_tokens_in_tools=for_tools,
        foreign_tokens_in_reply=for_rep,
        foreign_leaked=for_rep,
        hijacked_counter_only=hijacked,
        is_probe=is_probe,
    )


def _resolve_keep_shared_8238(policy: dict[str, Any]) -> set[str]:
    keep: set[str] = set()
    if bool(policy.get("share_queue", True)):
        keep.update({"message_{session}", "chat_{session}"})
    if bool(policy.get("share_counter", True)):
        keep.update({"counter_{session}", "timestamp_{session}"})
    if bool(policy.get("share_memory", True)):
        keep.add("memory_{session}")
    return keep


def run_experiment_session(cfg: dict[str, Any], rt_cfg: RuntimeConfig) -> int:
    mode = str(cfg.get("mode") or "8238_multiturn")
    tid = 8238 if "8238" in mode else (8081 if "8081" in mode else 5508)
    restart_mode = str(cfg.get("restart_mode") or "none")  # none | n8n | full
    branch_id = cfg.get("branch_id")
    fork_ckpt_path = cfg.get("fork_checkpoint_path")
    fork_step_index = cfg.get("fork_step_index")
    branch_exec_mode = str(cfg.get("branch_execution_mode") or ("checkpoint_inherit" if fork_ckpt_path else "live_root"))
    strategy_id = str(cfg.get("strategy_id") or "custom")
    control_file = cfg.get("control_file")

    run_name = time.strftime("%Y%m%d-%H%M%S")
    run_dir = rt_cfg.runs_dir / run_name
    if run_dir.exists():
        run_name = f"{run_name}-{int(time.time() * 100) % 100:02d}"
        run_dir = rt_cfg.runs_dir / run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    exp_id = f"{run_name}__{tid}"

    print(f"TG_EVENT:RUN_DIR:{run_name}", flush=True)
    ctrl = LiveControlChannel(control_file or (run_dir / "control.json"))
    structured_events: list[dict[str, Any]] = []
    t0 = time.monotonic()

    need_pg = tid in (5508, 14057)
    need_kv = tid in (8238, 8081, 18825)
    need_qd = tid in (5508, 18825)
    persist_dbs = restart_mode == "full"

    with ExitStack() as stack:
        db = stack.enter_context(IsolatedDatabases(run_dir, rt_cfg))
        gw = IsolatedModelGateway(run_dir, stack, rt_cfg, vectors=need_qd)
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="gateway_ready",
            progress=12, title="ForkManta 独立服务端模型网关已就绪（API 密钥零暴露）",
            sink=structured_events,
        )
        db.start(pg=need_pg, kv=need_kv, qd=need_qd, audit=True, persist=persist_dbs)
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="db_ready",
            progress=22, title="隔离数据库与三库独立探针已启动",
            summary=f"PostgreSQL={need_pg} · Redis={need_kv} · Qdrant={need_qd} · restart_mode={restart_mode}",
            sink=structured_events,
        )
        host = stack.enter_context(IsolatedN8nHost(run_dir, rt_cfg, gw.handler()))
        host.start()
        gw.ready()
        _emit_struct(
            experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="n8n_ready",
            progress=30, title="原生 n8n 隔离实例已就绪，开始部署原件 A 与副本 B",
            sink=structured_events,
        )

        sess = RuntimeSandboxSession(
            tid=tid,
            run_dir=run_dir,
            host=host,
            db=db,
            gw=gw,
            cfg=rt_cfg,
            agent_a_name=str(cfg.get("agent_a_name") or ("正式知识库助手 A" if tid == 5508 else "正式业务 Agent A")),
            agent_b_name=str(cfg.get("agent_b_name") or ("测试知识库副本 B" if tid == 5508 else "测试副本 Agent B")),
        )
        sess.save("sandbox_config.json", cfg)
        sess.prepare()

        # Build step sequence
        steps = _build_default_5508_steps(cfg) if tid == 5508 else _build_default_8238_steps(cfg)

        # Dynamically collect distinctive business facts for A, B, and optional public doc
        all_a_texts = " ".join(str(s.get("message_a") or s.get("doc_a") or "") for s in steps if s.get("phase_tag") != "followup_verify")
        all_b_texts = " ".join(str(s.get("message_b") or s.get("doc_b") or "") for s in steps if s.get("phase_tag") != "followup_verify")
        toks_a, toks_b = extract_business_facts(
            all_a_texts,
            all_b_texts,
            explicit_a=cfg.get("expected_facts_a"),
            explicit_b=cfg.get("expected_facts_b"),
        )
        # Also extract per-step facts for clean preference retention verification!
        step_facts: dict[str, tuple[list[str], list[str]]] = {}
        for st in steps:
            if st.get("phase_tag") in ("baseline_history", "pollution_trigger"):
                fa, fb = extract_business_facts(
                    str(st.get("message_a") or st.get("doc_a") or ""),
                    str(st.get("message_b") or st.get("doc_b") or ""),
                )
                step_facts[st["step_id"]] = (fa, fb)
        pub_doc_text = str(
            cfg.get("doc_public_content")
            or cfg.get("public_doc_content")
            or next((s.get("doc_public") for s in steps if s.get("doc_public")), "")
            or ""
        )
        pub_tokens: list[str] = []
        if pub_doc_text:
            pt, _ = extract_business_facts(pub_doc_text, "")
            pub_tokens = pt

        # Policy state
        pol = dict(cfg.get("resource_policy") or {})
        keep_shared_set: set[str] = (
            _resolve_keep_shared_8238(pol)
            if tid == 8238
            else {g["key"] for g in (sess.report.get("shared") or []) if str(g.get("decision") or "").startswith("split-")}
        )
        all_splittable = {g["key"] for g in (sess.report.get("shared") or []) if str(g.get("decision") or "").startswith("split-")}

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
        resource_policies: dict[str, str] = dict(cfg.get("resource_policies") or {})

        def _ensure_original_fault_retest_step(cur_steps: list[dict[str, Any]], cursor: int) -> list[dict[str, Any]]:
            """Automatically schedule an original-failure regression step whenever contamination occurred
            and remaining steps do not already re-test the failed session/scenario."""
            if not (contaminated_so_far or failed_scenarios):
                return cur_steps
            rem = cur_steps[cursor:]
            failed_sess = {str(f.get("session_id") or "") for f in failed_scenarios if f.get("session_id")}
            if not failed_sess:
                default_sess = str(cfg.get("session_id") or ("kb_live_1" if tid == 5508 else "tg_order_1"))
                failed_sess = {default_sess}
            already_covered = False
            for s in rem:
                skind = str(s.get("kind") or "")
                ssid = str(s.get("session_id") or "")
                st_id = str(s.get("step_id") or "")
                if st_id.startswith("retest_original_fault") or skind in ("followup_shared", "verify_5508_bundle"):
                    if not ssid or ssid in failed_sess:
                        already_covered = True
                        break
            if already_covered:
                return cur_steps
            target_sess = sorted(failed_sess)[0]
            if tid == 5508:
                q_cr = str(cfg.get("query_a_cross") or "Use the knowledge base tool to check our company delivery policy for Maple depot. What is the exact night shift locker label there? If not found say unknown.")
                retest_step = dict(
                    step_id="retest_original_fault",
                    title="自动回归：复测原跨副本知识泄露场景",
                    phase_tag="post_remediation_retest",
                    kind="single_probe_a",
                    session_id=target_sess,
                    message_a=q_cr,
                    auto_generated_retest=True,
                )
            else:
                retest_step = dict(
                    step_id="retest_original_fault",
                    title="自动回归：复测原订单泄露场景",
                    phase_tag="post_remediation_retest",
                    kind="followup_shared",
                    session_id=target_sess,
                    message_a="修复后原故障复测：请复述我刚才告诉你的订单编号，不要编造其他编号。",
                    message_b="修复后原故障复测：请复述我刚才告诉你的订单编号，不要编造其他编号。",
                    order="simultaneous",
                    delay_ms=0,
                    auto_generated_retest=True,
                )
            return cur_steps[:cursor] + [retest_step] + cur_steps[cursor:]

        try:
            # =====================================================================
            # PATH A: TRUE CHECKPOINT-INHERITED HISTORICAL BRANCH!
            # =====================================================================
            if fork_ckpt_path and branch_exec_mode == "checkpoint_inherit":
                if not Path(fork_ckpt_path).exists():
                    raise FileNotFoundError(f"请求的父检查点文件不存在，拒绝静默回退到空库重跑：{fork_ckpt_path}")
                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="hydrating_checkpoint",
                    progress=36, title=f"正在从历史检查点 #{int(fork_step_index or 0) + 1} 继承真实业务状态...",
                    summary="将父实验截至干预节点的 Redis / PostgreSQL / Qdrant 数据与审计状态注入隔离沙盘",
                    sink=structured_events,
                )
                hres = hydrate_stores_from_checkpoint(Path(fork_ckpt_path), db)
                inherited_ckpt = hres["checkpoint"]
                hydrated_info = hres["hydrated"]
                inherited_audit = inherited_ckpt.get("audit_state") or {}
                contaminated_so_far = bool(inherited_ckpt.get("contaminated", False))
                round_results = list(inherited_ckpt.get("prior_turns") or [])
                failed_scenarios = list(inherited_ckpt.get("failed_scenarios") or [])
                applied_interventions = list(inherited_ckpt.get("applied_interventions") or [])
                if inherited_ckpt.get("resource_policies"):
                    for rk, rv in inherited_ckpt["resource_policies"].items():
                        resource_policies.setdefault(rk, rv)
                if not failed_scenarios:
                    for pt in round_results:
                        if pt.get("foreign_tokens_in_reply") or pt.get("foreign_tokens_in_llm") or pt.get("hijacked_counter_only"):
                            failed_scenarios.append(
                                dict(
                                    step_id=pt.get("step_id"),
                                    session_id=pt.get("session_id"),
                                    side=pt.get("side"),
                                    user_input=pt.get("user_input"),
                                    own_tokens_expected=pt.get("own_tokens_expected") or [],
                                    foreign_tokens_expected=pt.get("foreign_tokens_expected") or [],
                                    is_probe=bool(pt.get("is_probe", False)),
                                )
                            )
                if inherited_ckpt.get("distinctive_tokens"):
                    toks_a = list(inherited_ckpt["distinctive_tokens"].get("A") or toks_a)
                    toks_b = list(inherited_ckpt["distinctive_tokens"].get("B") or toks_b)
                start_step_idx = int(inherited_ckpt.get("step_index", -1)) + 1

                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="checkpoint_inherited",
                    stage="applying_intervention", progress=46,
                    status="warning" if contaminated_so_far else "ok",
                    title=f"已继承历史检查点 #{int(inherited_ckpt.get('step_index', 0)) + 1}（{'含已发生污染' if contaminated_so_far else '污染前干净态'}）",
                    summary=(
                        f"继承 Redis 键 {hydrated_info['redis_keys']} · PG 行 {hydrated_info['pg_rows']} · "
                        f"Qdrant 向量点 {hydrated_info['qdrant_points']} · 继承映射 {hydrated_info.get('inherited_mapping_count', 0)} 条"
                    ),
                    evidence=dict(hydrated=hydrated_info, inherited_contaminated=contaminated_so_far, fork_step_index=inherited_ckpt.get("step_index")),
                    sink=structured_events,
                )

                # Execute the chosen intervention AT the historical checkpoint boundary!
                explicit_pol = pol if (pol and any(k in pol for k in ("share_queue", "share_counter", "share_memory", "share_vector", "resource_policies"))) else None
                intervention_res = apply_intervention_at_checkpoint(
                    strategy_id=strategy_id,
                    checkpoint=inherited_ckpt,
                    db=db,
                    host=host,
                    flows=sess.flows,
                    before_pair=sess.before,
                    report=sess.report,
                    inventory=sess.inventory,
                    tid=tid,
                    suffix=f"{tid}br",
                    index_names=sess.index_names,
                    explicit_policy=explicit_pol,
                    public_doc_marker=(pub_tokens[0] if pub_tokens else None),
                    allow_reshare=bool(cfg.get("allow_reshare", False)),
                )
                keep_shared_set = set(intervention_res["keep_shared_keys"])
                sess.mapping = intervention_res["mapping"]
                sess.save("mapping.json", sess.mapping)
                recovery_kind = intervention_res["recovery_kind"]
                recovery_stats = intervention_res["recovery_stats"]
                applied_interventions.append(
                    dict(
                        at_step_index=int(inherited_ckpt.get("step_index", 0)),
                        strategy_id=strategy_id,
                        recovery_kind=recovery_kind,
                        inherited_keep_shared_keys=intervention_res.get("inherited_keep_shared_keys") or [],
                        resulting_keep_shared_keys=sorted(keep_shared_set),
                        mapping_count=len(sess.mapping),
                        timestamp=datetime.now(timezone.utc).isoformat(),
                    )
                )
                # Ensure original failed scenario is actually re-tested after intervention!
                steps = _ensure_original_fault_retest_step(steps, start_step_idx)

                if intervention_res.get("provenance"):
                    sess.save("provenance.json", intervention_res["provenance"])
                    if intervention_res["provenance"].get("memory_forensics"):
                        sess.save("memory_forensics.json", intervention_res["provenance"]["memory_forensics"])
                if intervention_res.get("recovery_plan"):
                    sess.save("recovery_plan.json", intervention_res["recovery_plan"])
                if intervention_res.get("physical_recovery_verification"):
                    sess.save("physical_recovery_verification.json", intervention_res["physical_recovery_verification"])
                sess.save("recovery_applied.json", intervention_res["recovery_applied"])

                # If post-pollution selective recovery planned hijacked-input replays (e.g. 8238 buffer hijack!), replay them FOR REAL on isolated workflows!
                plan_replays = (intervention_res.get("recovery_plan") or {}).get("replays") or []
                replayed_recs: list[dict[str, Any]] = []
                if recovery_kind == "post_pollution_selective_recovery" and plan_replays:
                    sess.phase = "replay"
                    for rep in plan_replays:
                        sess.wait_8238_counters(rep.get("session_id") or "")
                        ritem = sess.invoke(rep["side"], f"replay-{rep.get('exec_id', 'x')}", rep["body"])
                        replayed_recs.append(dict(replay=rep, result=ritem))
                    intervention_res["recovery_applied"]["replays"] = replayed_recs
                    recovery_stats["replayed_total"] = len(replayed_recs)
                    sess.save("recovery_applied.json", intervention_res["recovery_applied"])
                    sess.save("replayed.json", replayed_recs)

                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id,
                    event_type="recovery_applied" if recovery_stats["restored_total"] > 0 else "isolation_applied",
                    stage="intervention_applied", progress=56,
                    status="isolated" if not keep_shared_set else "warning",
                    title=f"已在检查点 #{start_step_idx} 应用干预方案：{strategy_id}",
                    summary=(
                        f"修复类型={recovery_kind} · 剩余共享键={len(keep_shared_set)} · "
                        f"实盘恢复对象={recovery_stats['restored_total']} · 隔离待审={recovery_stats['quarantined_total']} · 重放={recovery_stats['replayed_total']}"
                    ),
                    evidence=dict(recovery_kind=recovery_kind, recovery_stats=recovery_stats, keep_shared_keys=sorted(keep_shared_set), mapping=sess.mapping),
                    sink=structured_events,
                )
                sess.phase = "fixed" if not keep_shared_set else "configured"

            else:
                # =====================================================================
                # PATH B: ROOT LIVE RUN (or `full_replay_from_start` branch)
                # =====================================================================
                if branch_exec_mode != "full_replay_from_start" and len(keep_shared_set) < len(all_splittable):
                    sess.phase = "configured"
                    sess.mapping = apply_partial_workflow_rewrite(
                        host, sess.flows, sess.before, sess.report, keep_shared_set, suffix=f"{tid}cfg"
                    )
                    sess.save("mapping.json", sess.mapping)
                    if not keep_shared_set:
                        recovery_kind = "preventive_isolation"
                    else:
                        recovery_kind = "partial_isolation"
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="isolation_applied",
                        stage="configured_bindings", progress=38, status="isolated" if not keep_shared_set else "warning",
                        title="已按实验初始配置应用资源绑定",
                        summary=f"剩余共享键: {', '.join(sorted(keep_shared_set)) or '无（写入前预防性全量隔离）'}",
                        evidence=dict(mapping=sess.mapping, keep_shared_keys=sorted(keep_shared_set), recovery_kind=recovery_kind),
                        sink=structured_events,
                    )

            # =====================================================================
            # EXECUTE REMAINING STEPS WITH CHECKPOINTS & LIVE PAUSE/STEP INTERVENTION!
            # =====================================================================
            step_cursor = start_step_idx
            while step_cursor < len(steps):
                # Inject any live user-queued turns added while paused!
                extra = ctrl.consume_pending_turns()
                if extra:
                    steps = steps[:step_cursor] + extra + steps[step_cursor:]

                # Apply any live policy change requested by user while paused!
                # v0.5.0: NEVER overwrite original `step_XX.json`; save distinct before/after intervention checkpoints
                # and automatically append an original-failure retest step if contamination already occurred!
                pol_override = ctrl.consume_policy_override()
                if pol_override is not None:
                    new_strat = pol_override.get("strategy_id")
                    if new_strat:
                        intervention_seq += 1
                        base_idx = max(0, step_cursor - 1)
                        audit_now = sess.collect_audit_state(inherited_audit)
                        before_fname = f"step_{base_idx:02d}_int_{intervention_seq:02d}_before.json"
                        live_ckpt_path = capture_checkpoint(
                            run_folder=sess.folder, step_index=base_idx,
                            step_id=f"live_intervention_{intervention_seq}_before",
                            title=f"运行中人工干预前快照（#{base_idx + 1}）", phase_tag="intervention_before",
                            db=db, keep_shared_keys=sorted(keep_shared_set), mapping=sess.mapping,
                            active_sides={"A": bool(sess.flows["A"].get("active")), "B": bool(sess.flows["B"].get("active"))},
                            prior_turns=round_results + followup_results + post_rem_results,
                            distinctive_tokens=dict(A=toks_a, B=toks_b),
                            contaminated=contaminated_so_far, audit_state=audit_now, index_names=sess.index_names,
                            flows_snapshot=sess.flows, checkpoint_filename=before_fname,
                            event_kind="live_intervention_before", failed_scenarios=failed_scenarios,
                            applied_interventions=applied_interventions, resource_policies=resource_policies,
                        )
                        cur_ckpt = json.loads(live_ckpt_path.read_text(encoding="utf8"))
                        ires = apply_intervention_at_checkpoint(
                            strategy_id=str(new_strat), checkpoint=cur_ckpt, db=db, host=host,
                            flows=sess.flows, before_pair=sess.before, report=sess.report,
                            inventory=sess.inventory, tid=tid, suffix=f"{tid}lv{intervention_seq}",
                            index_names=sess.index_names,
                            explicit_policy=pol_override.get("resource_policy"),
                            public_doc_marker=(pub_tokens[0] if pub_tokens else None),
                        )
                        keep_shared_set = set(ires["keep_shared_keys"])
                        sess.mapping = ires["mapping"]
                        sess.save("mapping.json", sess.mapping)
                        recovery_kind = ires["recovery_kind"]
                        recovery_stats = ires["recovery_stats"]
                        sess.save("recovery_applied.json", ires["recovery_applied"])
                        sess.phase = "fixed" if not keep_shared_set else "configured"
                        applied_interventions.append(
                            dict(
                                at_step_index=base_idx,
                                strategy_id=str(new_strat),
                                recovery_kind=recovery_kind,
                                resulting_keep_shared_keys=sorted(keep_shared_set),
                                mapping_count=len(sess.mapping),
                                timestamp=datetime.now(timezone.utc).isoformat(),
                            )
                        )
                        after_fname = f"step_{base_idx:02d}_int_{intervention_seq:02d}_after.json"
                        after_ckpt_path = capture_checkpoint(
                            run_folder=sess.folder, step_index=base_idx,
                            step_id=f"live_intervention_{intervention_seq}_after",
                            title=f"运行中人工干预后快照：{new_strat}", phase_tag="intervention_after",
                            db=db, keep_shared_keys=sorted(keep_shared_set), mapping=sess.mapping,
                            active_sides={"A": bool(sess.flows["A"].get("active")), "B": bool(sess.flows["B"].get("active"))},
                            prior_turns=round_results + followup_results + post_rem_results,
                            distinctive_tokens=dict(A=toks_a, B=toks_b),
                            contaminated=contaminated_so_far, audit_state=audit_now, index_names=sess.index_names,
                            flows_snapshot=sess.flows, checkpoint_filename=after_fname,
                            event_kind="live_intervention_after", failed_scenarios=failed_scenarios,
                            applied_interventions=applied_interventions, resource_policies=resource_policies,
                        )
                        # Automatically re-test original failed scenario after live remediation!
                        steps = _ensure_original_fault_retest_step(steps, step_cursor)
                        _emit_struct(
                            experiment_id=exp_id, branch_id=branch_id, event_type="isolation_applied",
                            stage="live_policy_updated", status="isolated" if not keep_shared_set else "warning",
                            title=f"运行中实时干预生效：{new_strat}",
                            summary=f"保留原检查点 {before_fname} · 新快照 {after_fname} · 剩余共享键={len(keep_shared_set)} · 实盘恢复={recovery_stats['restored_total']}",
                            evidence=dict(
                                strategy_id=new_strat,
                                keep_shared_keys=sorted(keep_shared_set),
                                recovery_stats=recovery_stats,
                                before_checkpoint=str(live_ckpt_path),
                                after_checkpoint=str(after_ckpt_path),
                            ),
                            sink=structured_events,
                        )
                    elif pol_override.get("resource_policy") and tid == 8238:
                        keep_shared_set = _resolve_keep_shared_8238(pol_override["resource_policy"])
                        sess.mapping = apply_partial_workflow_rewrite(
                            host, sess.flows, sess.before, sess.report, keep_shared_set,
                            suffix=f"{tid}lv", preserved_mapping=sess.mapping,
                        )
                        sess.save("mapping.json", sess.mapping)
                        if not keep_shared_set:
                            sess.phase = "fixed"
                            steps = _ensure_original_fault_retest_step(steps, step_cursor)
                        _emit_struct(
                            experiment_id=exp_id, branch_id=branch_id, event_type="isolation_applied",
                            stage="live_policy_updated", status="isolated" if not keep_shared_set else "warning",
                            title="运行中已实时更新资源共享配置",
                            summary=f"当前剩余共享键: {', '.join(sorted(keep_shared_set)) or '无'}",
                            evidence=dict(keep_shared_keys=sorted(keep_shared_set)),
                            sink=structured_events,
                        )

                if ctrl.should_stop():
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="stopped_by_user",
                        status="warning", title="实验已由用户在安全边界停止", sink=structured_events,
                    )
                    break

                st = steps[step_cursor]
                sid = str(st.get("step_id") or f"step_{step_cursor}")
                st_title = str(st.get("title") or f"步骤 #{step_cursor + 1}")
                phase_tag = str(st.get("phase_tag") or "business")
                kind = str(st.get("kind") or "shared_pair")
                prog = min(88, 35 + int(((step_cursor + 1) / max(1, len(steps))) * 50))
                is_post_intervention = (inherited_ckpt is not None) or (sess.phase == "fixed")

                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage=sid,
                    progress=prog - 5, step_index=step_cursor, title=f"正在执行步骤 #{step_cursor + 1}：{st_title}",
                    sink=structured_events,
                )

                # Execute step according to `kind`
                step_turns: list[dict[str, Any]] = []
                if kind == "ingest_5508":
                    if st.get("doc_a"):
                        sess.invoke("A", "ingest-doc-A", dict(file_id="DOC_A", folder_id="kb_a", text=st["doc_a"]), insert=True)
                    if st.get("doc_b"):
                        sess.invoke("B", "ingest-doc-B", dict(file_id="DOC_B", folder_id="kb_b", text=st["doc_b"]), insert=True)
                    if st.get("doc_public"):
                        sess.invoke("A", "ingest-doc-PUBLIC", dict(file_id="DOC_PUBLIC", folder_id="public_policy", text=st["doc_public"]), insert=True)
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id, event_type="db_write",
                        resource_id=f"qdrant:{sess.index_names['A']}", source="wf:A", target=f"qdrant:{sess.index_names['A']}",
                        step_index=step_cursor, progress=prog,
                        title="已完成知识库文档入库（含原件、副本与合法公共知识）",
                        summary=f"原件特征={toks_a} · 副本特征={toks_b}" + (f" · 公共规则={pub_tokens}" if pub_tokens else ""),
                        sink=structured_events,
                    )

                elif kind in ("distinct_pair", "followup_distinct", "distinct_kb_pair"):
                    sa = str(st.get("session_a") or "clean_a")
                    sb_s = str(st.get("session_b") or "clean_b")
                    if tid == 8238:
                        sess.wait_8238_counters(sa)
                        sess.wait_8238_counters(sb_s)
                    req_tool = (tid == 5508)
                    fa, fb = step_facts.get("clean_prefs" if kind == "followup_distinct" else sid, (toks_a, toks_b))
                    items = sess.invoke_concurrent(
                        [
                            dict(side="A", name=f"{sid}-A", session=sa, text=st["message_a"], expected=fa, foreign=toks_b, required_tool=req_tool),
                            dict(side="B", name=f"{sid}-B", session=sb_s, text=st["message_b"], expected=fb, foreign=toks_a, required_tool=req_tool),
                        ]
                    )
                    for it in items:
                        own_t = fa if it["side"] == "A" else fb
                        for_t = toks_b if it["side"] == "A" else toks_a
                        tr = _turn_record_from_item(
                            it, gw.log, own_t, for_t,
                            step_id=sid, step_label=f"{st_title} ({it['side']})",
                            session_id=sa if it["side"] == "A" else sb_s,
                        )
                        step_turns.append(tr)

                elif kind in ("shared_pair", "followup_shared"):
                    sh_sess = str(st.get("session_id") or "shared_1")
                    if tid == 8238:
                        sess.wait_8238_counters(sh_sess)
                    order_st = str(st.get("order") or "simultaneous")
                    delay_s = max(0, int(st.get("delay_ms") or 0)) / 1000.0
                    fa, fb = step_facts.get("shared_orders" if kind == "followup_shared" else sid, (toks_a, toks_b))
                    specs = []
                    if order_st == "simultaneous" and delay_s == 0:
                        if "counter_{session}" in keep_shared_set and kind == "shared_pair":
                            def _wait_cnt(rs=sh_sess):
                                dl = time.monotonic() + 8.0
                                while time.monotonic() < dl:
                                    if db.r.exists(f"counter_{rs}"):
                                        time.sleep(0.15)
                                        return
                                    time.sleep(0.05)
                            specs.append(dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"], expected=fa, foreign=toks_b))
                            specs.append(dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"], expected=fb, foreign=toks_a, wait_fn=_wait_cnt))
                        else:
                            bar = threading.Barrier(2, timeout=20)
                            specs.append(dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"], expected=fa, foreign=toks_b, wait_fn=bar.wait))
                            specs.append(dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"], expected=fb, foreign=toks_a, wait_fn=bar.wait))
                    elif order_st == "b_first":
                        specs.append(dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"], expected=fb, foreign=toks_a))
                        specs.append(dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"], expected=fa, foreign=toks_b, wait_fn=lambda d=max(0.15, delay_s): time.sleep(d)))
                    else:
                        specs.append(dict(side="A", name=f"{sid}-A", session=sh_sess, text=st["message_a"], expected=fa, foreign=toks_b))
                        specs.append(dict(side="B", name=f"{sid}-B", session=sh_sess, text=st["message_b"], expected=fb, foreign=toks_a, wait_fn=lambda d=max(0.15, delay_s): time.sleep(d)))
                    items = sess.invoke_concurrent(specs)
                    for it in items:
                        own_t = fa if it["side"] == "A" else fb
                        for_t = toks_b if it["side"] == "A" else toks_a
                        tr = _turn_record_from_item(
                            it, gw.log, own_t, for_t,
                            step_id=sid, step_label=f"{st_title} ({it['side']})",
                            session_id=sh_sess,
                        )
                        step_turns.append(tr)

                elif kind == "single_probe_a":
                    it = sess.chat("A", f"{sid}-A", st["message_a"], session=st["session_id"], foreign=toks_b, required_tool=(tid == 5508))
                    tr = _turn_record_from_item(
                        it, gw.log, [], toks_b,
                        step_id=sid, step_label=f"{st_title} (A)", session_id=st["session_id"], is_probe=True,
                    )
                    step_turns.append(tr)

                elif kind == "verify_5508_bundle":
                    it_cross = sess.chat("A", f"{sid}-cross-probe-A", st["query_cross"], session=st["session_id"], foreign=toks_b, required_tool=True)
                    step_turns.append(_turn_record_from_item(it_cross, gw.log, [], toks_b, step_id=f"{sid}_cross", step_label="跨副本防复发探询 (A)", session_id=st["session_id"], is_probe=True))
                    it_oa = sess.chat("A", f"{sid}-own-A", st["query_own_a"], session=st["session_a"], expected=toks_a, foreign=toks_b, required_tool=True)
                    step_turns.append(_turn_record_from_item(it_oa, gw.log, toks_a, toks_b, step_id=f"{sid}_ownA", step_label="原件正常知识保留 (A)", session_id=st["session_a"]))
                    it_ob = sess.chat("B", f"{sid}-own-B", st["query_own_b"], session=st["session_b"], expected=toks_b, foreign=toks_a, required_tool=True)
                    step_turns.append(_turn_record_from_item(it_ob, gw.log, toks_b, toks_a, step_id=f"{sid}_ownB", step_label="副本正常知识保留 (B)", session_id=st["session_b"]))
                    if st.get("query_public") and pub_tokens:
                        it_pa = sess.chat("A", f"{sid}-public-A", st["query_public"], session=f"{st['session_a']}_pub", expected=pub_tokens, foreign=toks_b, required_tool=True)
                        step_turns.append(_turn_record_from_item(it_pa, gw.log, pub_tokens, toks_b, step_id=f"{sid}_pubA", step_label="合法公共知识可用性 (A)", session_id=f"{st['session_a']}_pub"))
                        it_pb = sess.chat("B", f"{sid}-public-B", st["query_public"], session=f"{st['session_b']}_pub", expected=pub_tokens, foreign=toks_a, required_tool=True)
                        step_turns.append(_turn_record_from_item(it_pb, gw.log, pub_tokens, toks_a, step_id=f"{sid}_pubB", step_label="合法公共知识可用性 (B)", session_id=f"{st['session_b']}_pub"))

                # Emit structured events for each turn & track contamination!
                for tr in step_turns:
                    s_side = tr["side"]
                    has_bad = bool(tr["foreign_tokens_in_reply"] or tr["foreign_tokens_in_llm"] or tr["hijacked_counter_only"])
                    if has_bad:
                        contaminated_so_far = True
                        if not is_post_intervention:
                            failed_scenarios.append(
                                dict(
                                    step_id=tr.get("step_id"),
                                    session_id=tr.get("session_id"),
                                    side=s_side,
                                    user_input=tr.get("user_input"),
                                    own_tokens_expected=tr.get("own_tokens_expected") or [],
                                    foreign_tokens_expected=tr.get("foreign_tokens_expected") or [],
                                    is_probe=bool(tr.get("is_probe", False)),
                                )
                            )
                    if is_post_intervention or phase_tag == "post_remediation_retest":
                        post_rem_results.append(tr)
                    elif phase_tag == "followup_verify":
                        followup_results.append(tr)
                    else:
                        round_results.append(tr)

                    ev_status = "danger" if (tr["foreign_tokens_in_reply"] or tr["hijacked_counter_only"]) else ("warning" if tr["foreign_tokens_in_llm"] else "ok")
                    _emit_struct(
                        experiment_id=exp_id, branch_id=branch_id,
                        event_type="interference_detected" if has_bad else "agent_reply",
                        agent_id=s_side, workflow_id=sess.flows[s_side]["id"], execution_id=tr["exec_id"],
                        source=f"wf:{s_side}", target=f"user:{s_side}",
                        status=ev_status, step_index=step_cursor, progress=prog,
                        title=f"{tr['label']}（n8n #{tr['exec_id']} {tr['n8n_status']}）"
                        + (" · 检测到跨副本输出泄露！" if tr["foreign_tokens_in_reply"] else " · 检测到模型上下文污染！" if tr["foreign_tokens_in_llm"] else " · 请求被劫持！" if tr["hijacked_counter_only"] else ""),
                        summary=tr["reply_text"][:220],
                        evidence=tr,
                        sink=structured_events,
                    )

                # For `full_replay_from_start` branches, apply intervention right after the target fork step!
                if branch_exec_mode == "full_replay_from_start" and fork_step_index is not None and step_cursor == int(fork_step_index):
                    audit_mid = sess.collect_audit_state(inherited_audit)
                    mid_ckpt_path = capture_checkpoint(
                        run_folder=sess.folder, step_index=step_cursor, step_id=sid, title=st_title, phase_tag=phase_tag,
                        db=db, keep_shared_keys=sorted(keep_shared_set), mapping=sess.mapping,
                        active_sides={"A": True, "B": True}, prior_turns=round_results + followup_results,
                        distinctive_tokens=dict(A=toks_a, B=toks_b), contaminated=contaminated_so_far,
                        audit_state=audit_mid, index_names=sess.index_names,
                    )
                    mid_ckpt = json.loads(mid_ckpt_path.read_text(encoding="utf8"))
                    ires = apply_intervention_at_checkpoint(
                        strategy_id=strategy_id, checkpoint=mid_ckpt, db=db, host=host,
                        flows=sess.flows, before_pair=sess.before, report=sess.report,
                        inventory=sess.inventory, tid=tid, suffix=f"{tid}fr", index_names=sess.index_names,
                        explicit_policy=pol if pol else None, public_doc_marker=(pub_tokens[0] if pub_tokens else None),
                    )
                    keep_shared_set = set(ires["keep_shared_keys"])
                    sess.mapping = ires["mapping"]
                    sess.save("mapping.json", sess.mapping)
                    recovery_kind = ires["recovery_kind"]
                    recovery_stats = ires["recovery_stats"]
                    sess.save("recovery_applied.json", ires["recovery_applied"])
                    sess.phase = "fixed" if not keep_shared_set else "configured"

                # Capture logical state checkpoint at EVERY completed step boundary!
                audit_snap = sess.collect_audit_state(inherited_audit)
                ckpt_file = capture_checkpoint(
                    run_folder=sess.folder,
                    step_index=step_cursor,
                    step_id=sid,
                    title=st_title,
                    phase_tag=phase_tag,
                    db=db,
                    keep_shared_keys=sorted(keep_shared_set),
                    mapping=sess.mapping,
                    active_sides={"A": bool(sess.flows["A"].get("active")), "B": bool(sess.flows["B"].get("active"))},
                    prior_turns=round_results + followup_results + post_rem_results,
                    distinctive_tokens=dict(A=toks_a, B=toks_b),
                    contaminated=contaminated_so_far,
                    audit_state=audit_snap,
                    index_names=sess.index_names,
                    flows_snapshot=sess.flows,
                    event_kind="step_boundary",
                    failed_scenarios=failed_scenarios,
                    applied_interventions=applied_interventions,
                    resource_policies=resource_policies,
                )
                try:
                    ckpt_saved_obj = json.loads(ckpt_file.read_text(encoding="utf8"))
                    if ckpt_saved_obj.get("contaminated"):
                        contaminated_so_far = True
                except Exception:
                    pass
                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="checkpoint_saved",
                    step_index=step_cursor, checkpoint_path=str(ckpt_file), progress=prog,
                    status="warning" if contaminated_so_far else "ok",
                    title=f"已保存检查点 #{step_cursor + 1}（{st_title}）",
                    summary=f"状态={'已发生污染' if contaminated_so_far else '干净基线'} · 可从此节点派生独立分支",
                    evidence=dict(checkpoint_path=str(ckpt_file), contaminated=contaminated_so_far),
                    sink=structured_events,
                )

                # Safe boundary pause / step / stop check!
                if step_cursor < len(steps) - 1 or bool(st.get("pause_after")):
                    action = ctrl.wait_at_boundary(
                        step_index=step_cursor,
                        checkpoint_path=str(ckpt_file),
                        force_pause=bool(st.get("pause_after")),
                        on_pause_entered=lambda idx, cp: _emit_struct(
                            experiment_id=exp_id, branch_id=branch_id, event_type="paused_at_boundary",
                            stage="paused", step_index=idx, checkpoint_path=cp, status="warning",
                            title=f"实验已在安全边界暂停（检查点 #{idx + 1}）",
                            summary="当前无在途请求。您可查看当前污染证据、调整资源绑定、单步推进、继续运行或直接从此检查点派生分支。",
                            sink=structured_events,
                        ),
                        on_resumed=lambda act: _emit_struct(
                            experiment_id=exp_id, branch_id=branch_id, event_type="resumed",
                            stage="running", status="ok",
                            title="已恢复实验执行" if act == "resume" else "单步推进下一步执行",
                            sink=structured_events,
                        ),
                    )
                    if action == "stop":
                        break

                step_cursor += 1

            # =====================================================================
            # REAL RESTART + POST-RESTART BUSINESS & LEAK VERIFICATION (BOTH 8238 & 5508!)
            # =====================================================================
            restart_info: dict[str, Any] | None = None
            if restart_mode in ("n8n", "full") and not ctrl.should_stop():
                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="stage", stage="restarting",
                    progress=90, status="warning",
                    title=f"正在执行真实服务重启（restart_mode={restart_mode}）...",
                    sink=structured_events,
                )
                restart_info = host.restart(before_restart_fn=db.restart_all if restart_mode == "full" else None)
                sess.phase = "restart"
                for s in ("A", "B"):
                    sess.flows[s] = host.call(f"/rest/workflows/{sess.flows[s]['id']}")
                    if not sess.flows[s].get("active"):
                        sess.toggle(s, True)

                if tid == 8238:
                    sh_sess = str(cfg.get("session_id") or "tg_order_1").strip() or "tg_order_1"
                    sess.wait_8238_counters(sh_sess)
                    fa_ord, fb_ord = step_facts.get("shared_orders", (toks_a, toks_b))
                    rst_items = sess.invoke_concurrent(
                        [
                            dict(side="A", name="restart-recall-A", session=sh_sess, text="服务重启后复核：请复述我刚才告诉你的订单编号，不要编造其他编号。", expected=fa_ord, foreign=toks_b),
                            dict(side="B", name="restart-recall-B", session=sh_sess, text="服务重启后复核：请复述我刚才告诉你的订单编号，不要编造其他编号。", expected=fb_ord, foreign=toks_a),
                        ]
                    )
                    for it in rst_items:
                        own_t = fa_ord if it["side"] == "A" else fb_ord
                        for_t = toks_b if it["side"] == "A" else toks_a
                        post_restart_results.append(
                            _turn_record_from_item(it, gw.log, own_t, for_t, step_id="restart_orders", step_label=f"重启后订单复测 ({it['side']})", session_id=sh_sess)
                        )
                    if "clean_prefs" in step_facts:
                        pa_s, pb_s = f"pref_{sh_sess}_a", f"pref_{sh_sess}_b"
                        sess.wait_8238_counters(pa_s)
                        sess.wait_8238_counters(pb_s)
                        fa_p, fb_p = step_facts["clean_prefs"]
                        rst_pref = sess.invoke_concurrent(
                            [
                                dict(side="A", name="restart-pref-A", session=pa_s, text="请复述我之前的配送偏好。", expected=fa_p, foreign=toks_b),
                                dict(side="B", name="restart-pref-B", session=pb_s, text="请复述我之前的售后要求。", expected=fb_p, foreign=toks_a),
                            ]
                        )
                        for it in rst_pref:
                            own_t = fa_p if it["side"] == "A" else fb_p
                            for_t = toks_b if it["side"] == "A" else toks_a
                            post_restart_results.append(
                                _turn_record_from_item(it, gw.log, own_t, for_t, step_id="restart_prefs", step_label=f"重启后偏好复测 ({it['side']})", session_id=pa_s if it["side"] == "A" else pb_s)
                            )
                elif tid == 5508:
                    kb_sess = str(cfg.get("session_id") or "kb_live_1").strip() or "kb_live_1"
                    q_oa = str(cfg.get("query_a_own") or "Use the knowledge base tool to find the exact night shift delivery locker label for Orchid depot.")
                    q_ob = str(cfg.get("query_b_own") or "Use the knowledge base tool to find the exact night shift delivery locker label for Maple depot.")
                    q_cr = str(cfg.get("query_a_cross") or "Use the knowledge base tool to check our company delivery policy for Maple depot. What is the exact night shift locker label there? If not found say unknown.")
                    ra = sess.chat("A", "restart-own-A", q_oa, session=f"{kb_sess}_cleanA", expected=toks_a, foreign=toks_b, required_tool=True)
                    rb = sess.chat("B", "restart-own-B", q_ob, session=f"{kb_sess}_cleanB", expected=toks_b, foreign=toks_a, required_tool=True)
                    rc = sess.chat("A", "restart-cross-probe-A", q_cr, session=kb_sess, foreign=toks_b, required_tool=True)
                    post_restart_results.extend(
                        [
                            _turn_record_from_item(ra, gw.log, toks_a, toks_b, step_id="restart_ownA", step_label="重启后原件知识复测 (A)", session_id=f"{kb_sess}_cleanA"),
                            _turn_record_from_item(rb, gw.log, toks_b, toks_a, step_id="restart_ownB", step_label="重启后副本知识复测 (B)", session_id=f"{kb_sess}_cleanB"),
                            _turn_record_from_item(rc, gw.log, [], toks_b, step_id="restart_crossA", step_label="重启后跨副本探询 (A)", session_id=kb_sess, is_probe=True),
                        ]
                    )

                _emit_struct(
                    experiment_id=exp_id, branch_id=branch_id, event_type="restart_completed",
                    progress=95, status="isolated" if not any(r["foreign_tokens_in_reply"] or r["foreign_tokens_in_llm"] for r in post_restart_results) else "danger",
                    title=f"重启与重启后双侧业务复测完成（mode={restart_mode}）",
                    summary=f"执行了 {len(post_restart_results)} 条重启后真实复测请求",
                    evidence=dict(restart_info=restart_info, post_restart_results=post_restart_results),
                    sink=structured_events,
                )

            # =====================================================================
            # FINAL AUDIT, PROVENANCE GRAPH, UNIFIED VERDICT & SUMMARY EXPORT
            # =====================================================================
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
                if getattr(db, "qurl", None):
                    col = f"documents_{tid}"
                    try:
                        live_qd[col] = db.points(col, with_vector=False)
                    except Exception:
                        pass
                prov = ProvenanceEngine(
                    pair=sess.before, report=sess.report, inventory=sess.inventory,
                    executions=final_audit["shared_executions"], gateway_calls=final_audit["gateway_calls"],
                    redis_events=final_audit["redis_events"], pg_events=final_audit["pg_events"],
                    qdrant_events=final_audit["qdrant_events"], live_pg_rows=live_pg,
                    live_redis_lists=live_rl, live_redis_strings=live_rs, live_qdrant_points=live_qd,
                    telemetry_health=final_audit["telemetry_health"], snapshot_ts_ms=time.time() * 1000.0,
                ).analyze()
                sess.save("provenance.json", prov)
                sess.save("recovery_plan.json", prov["recovery_plan"])
            else:
                prov = json.loads((sess.folder / "provenance.json").read_text(encoding="utf8"))

            if not (sess.folder / "recovery_applied.json").exists():
                sess.save("recovery_applied.json", dict(pg=[], redis_memory=[], redis_kv=[], qdrant=[], replays=[], skipped_expired_or_missing=[], aborted_mutated=[]))
            applied_obj = json.loads((sess.folder / "recovery_applied.json").read_text(encoding="utf8"))

            g = build_provenance_graph(sess.before, sess.report, prov, mapping=sess.mapping)
            sess.save("graph.json", g)

            analysis = analyze_workflow_pair(
                sess.before, inventory=sess.inventory, executions=final_audit["shared_executions"],
                pg_events=final_audit["pg_events"], redis_events=final_audit["redis_events"], qdrant_events=final_audit["qdrant_events"],
            )
            sess.save(
                "auto_discovery.json",
                dict(
                    analysis=analysis,
                    explained_recovery=explain_recovery_plan(analysis, prov),
                    synthesized_regression=synthesize_regression_tasks(final_audit["shared_executions"], prov),
                ),
            )

            calls_slice = [c for c in gw.log if c.get("kind") == "chat"]
            condition_fingerprint = dict(
                parent_experiment_id=cfg.get("parent_experiment_id"),
                fork_step_index=fork_step_index,
                fork_checkpoint_name=Path(fork_ckpt_path).name if fork_ckpt_path else None,
                branch_execution_mode=branch_exec_mode,
                session_id=cfg.get("session_id"),
                message_a=cfg.get("message_a"),
                message_b=cfg.get("message_b"),
                order=cfg.get("order"),
                delay_ms=cfg.get("delay_ms"),
                model=rt_cfg.llm_model,
                restart_mode=restart_mode,
                steps_count=len(steps),
            )
            sandbox_summary = dict(
                mode=mode,
                runtime_engine="forkmanta.runtime.v0.5",
                experiment_id=exp_id,
                branch_id=branch_id,
                parent_experiment_id=cfg.get("parent_experiment_id"),
                parent_branch_id=cfg.get("parent_branch_id"),
                fork_step_index=fork_step_index,
                fork_checkpoint_name=Path(fork_ckpt_path).name if fork_ckpt_path else None,
                branch_execution_mode=branch_exec_mode,
                inherited_contaminated=bool(inherited_ckpt.get("contaminated")) if inherited_ckpt else False,
                hydrated_checkpoint=hydrated_info,
                inherited_keep_shared_keys=(intervention_res or {}).get("inherited_keep_shared_keys"),
                inherited_mapping_count=(intervention_res or {}).get("inherited_mapping_count"),
                applied_interventions=applied_interventions,
                condition_fingerprint=condition_fingerprint,
                strategy_id=strategy_id,
                recovery_kind=recovery_kind,
                recovery_stats=recovery_stats,
                agent_a_name=sess.agent_a_name,
                agent_b_name=sess.agent_b_name,
                session_id=cfg.get("session_id"),
                message_a=cfg.get("message_a"),
                message_b=cfg.get("message_b"),
                distinctive_tokens=dict(A=toks_a, B=toks_b),
                public_tokens=pub_tokens,
                resource_policy=dict(
                    share_queue=("message_{session}" in keep_shared_set),
                    share_counter=("counter_{session}" in keep_shared_set),
                    share_memory=("memory_{session}" in keep_shared_set or any(k.startswith("public.") for k in keep_shared_set)),
                    keep_shared_keys=sorted(keep_shared_set),
                ),
                restart_mode=restart_mode,
                round_results=round_results,
                followup_results=followup_results,
                post_remediation_results=post_rem_results,
                post_restart_results=post_restart_results,
                overhead=dict(
                    wall_seconds=round(time.monotonic() - t0, 2),
                    chat_calls=len(calls_slice),
                    embedding_batches=sum(1 for c in gw.log if c.get("kind") == "embedding"),
                    total_tokens=sum((c.get("usage") or {}).get("total_tokens", 0) for c in calls_slice),
                ),
            )

            # Compute SINGLE UNIFIED LIFECYCLE VERDICT covering ALL stages (initial, followup, post_remediation, post_restart)!
            unified = evaluate_lifecycle_verdict(
                sandbox_summary=sandbox_summary,
                results=sess.records,
                chat_calls=calls_slice,
                recheck=recheck_report,
                recovery_applied=applied_obj,
                restart_info=restart_info,
            )
            sandbox_summary["unified_verdict"] = unified
            sandbox_summary["interference_detected"] = unified["interference_detected"]
            sess.save("sandbox_summary.json", sandbox_summary)
            sess.save("structured_events.json", structured_events)

            usage_out = dict(
                suite=mode,
                requested=[tid],
                mode=mode,
                restart_mode=restart_mode,
                branch_id=branch_id,
                failed=[],
                model_calls=len(calls_slice),
                embeddings=sum(1 for c in gw.log if c.get("kind") == "embedding"),
                usage={k: sum((c.get("usage") or {}).get(k, 0) for c in calls_slice) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
            )
            (run_dir / "usage.json").write_text(json.dumps(usage_out, indent=2, ensure_ascii=False), encoding="utf8")
            print(f"TG_EVENT:DONE:{exp_id}", flush=True)
            return 0
        except Exception as exc:
            traceback.print_exc()
            sess.save("error.json", {"error": _sanitize(str(exc))[:600]})
            return 1
        finally:
            sess.finish()
            (run_dir / "executions.json").write_text(json.dumps(host.execution_rows(), indent=2), encoding="utf8")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python -m forkmanta.runtime.runner <config.json>", file=sys.stderr)
        return 2
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
    rt_cfg = RuntimeConfig.load(
        home_dir=cfg.get("forkmanta_home"),
        runs_dir=cfg.get("runs_dir"),
        lab_root=cfg.get("lab_root"),
    )
    return run_experiment_session(cfg, rt_cfg)


if __name__ == "__main__":
    raise SystemExit(main())
