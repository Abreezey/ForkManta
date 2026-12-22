"""Isolated live experiment, multi-turn sandbox & live-intervention job manager for ForkManta v0.4.0.

Key v0.4.0 upgrades:
  - Uses self-contained `forkmanta.runtime.runner` (ZERO `ai_lab` / `lab.py` import!) for all
    interactive, multi-turn, and checkpoint-inherited counterfactual branch executions — works
    even from a standalone installed wheel once runtime binaries & LLM env are configured.
  - Supports real live execution intervention via `LiveControlChannel` (`pause`, `resume`, `step`,
    `stop`, `update_policy`, `inject_turn`), truthfully distinguishing in-flight wait vs paused boundary.
  - Strict `job_id`, `experiment_id`, and `branch_id` isolation persisted to WorkspaceStore so browser
    refreshes reconnect cleanly with zero cross-experiment bleed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
from typing import Any, Callable

from ..core.storage import WorkspaceStore
from ..runtime.config import RuntimeConfig
from ..runtime.control import LiveControlChannel
from ..runtime.doctor import run_runtime_doctor

SUPPORTED_LIVE_SCENARIOS = {
    8238: dict(
        template_id=8238,
        mode="suite_8238",
        title="8238 智能消息缓冲并发干扰与自动重放（完整实测套件）",
        description="在隔离沙盘启动真实 n8n + Redis + DeepSeek V4.1 Flash：复现 A/B 订单消息合并 -> 因果溯源 -> 自动拆分与重放 -> 隔离后业务复测。",
        estimated_seconds=110,
        supports_interactive=True,
        supports_restart_modes=["none", "n8n", "full"],
    ),
    8081: dict(
        template_id=8081,
        mode="suite_8081",
        title="8081 固定键工具竞争、TTL 保留与同文歧义（完整实测套件）",
        description="在隔离沙盘启动真实 n8n + Redis + DeepSeek V4.1 Flash：复现固定键覆盖、同文并发歧义、TTL 过期防护与选择性恢复。",
        estimated_seconds=65,
        supports_interactive=False,
        supports_restart_modes=["none", "n8n", "full"],
    ),
    5508: dict(
        template_id=5508,
        mode="suite_5508",
        title="5508 Qdrant 知识库 + PG 记忆污染溯源与歧义隔离（完整实测套件）",
        description="在隔离沙盘启动真实 n8n + PostgreSQL + Qdrant + MiniLM + DeepSeek V4.1 Flash：复现跨副本检索泄露、Barrier(2) 同文档并发歧义与隔离队列。",
        estimated_seconds=85,
        supports_interactive=True,
        supports_restart_modes=["none", "n8n", "full"],
    ),
}


def detect_lab_environment(
    explicit_lab_root: str | Path | None = None,
    workspace_home: str | Path | None = None,
) -> dict[str, Any]:
    """Inspect self-contained ForkManta Runtime readiness (plus optional legacy suite runner)."""
    rt_cfg = RuntimeConfig.load(home_dir=workspace_home, lab_root=explicit_lab_root)
    doc = run_runtime_doctor(rt_cfg)

    # Check optional sibling lab harness ONLY for legacy `suite_*` benchmark scripts
    legacy_root: Path | None = None
    cands: list[Path] = []
    if explicit_lab_root:
        cands.append(Path(explicit_lab_root))
    if os.environ.get("FORKMANTA_LAB_ROOT"):
        cands.append(Path(os.environ["FORKMANTA_LAB_ROOT"]))
    for anc in Path(__file__).resolve().parents:
        c = anc / "control_code" / "forkmanta"
        if (c / "ai_lab" / "reliability_suite.py").exists():
            cands.append(c)
            break
    legacy_root = next((c.resolve() for c in cands if (c / "ai_lab" / "reliability_suite.py").exists()), None)
    legacy_py: Path | None = None
    if legacy_root:
        for rel in ("ai_lab/.venv/Scripts/python.exe", "ai_lab/.venv/bin/python"):
            if (legacy_root / rel).exists():
                legacy_py = legacy_root / rel
                break

    return dict(
        available=bool(doc["ok"] or (legacy_root and legacy_py)),
        runtime_native_available=bool(doc["ok"]),
        ready_8238=doc["ready_8238"],
        ready_5508=doc["ready_5508"],
        runs_dir=str(rt_cfg.runs_dir),
        lab_root=str(legacy_root) if legacy_root else None,
        lab_python=str(legacy_py) if legacy_py else None,
        reason=doc["summary"],
        doctor=doc,
        scenarios=list(SUPPORTED_LIVE_SCENARIOS.values()),
    )


class ActiveJobConflictError(RuntimeError):
    """Raised when a sandbox job is already active so callers can guide users back cleanly."""

    def __init__(self, active_job: dict[str, Any]):
        self.active_job = active_job
        jid = active_job.get("job_id")
        st = active_job.get("status")
        ttl = active_job.get("title") or jid
        super().__init__(
            f"已有隔离实机任务「{ttl}」正在运行 ({jid}, status={st})，请前往任务面板查看进度或停止后再启动新任务。"
        )


class LiveJobManager:
    """Runs isolated ForkManta Runtime experiments & branches with real live intervention and SSE streaming."""

    def __init__(self, explicit_lab_root: str | Path | None = None, workspace: WorkspaceStore | None = None):
        self.explicit_lab_root = str(explicit_lab_root) if explicit_lab_root else None
        self.workspace = workspace
        self.env_info = detect_lab_environment(
            explicit_lab_root,
            workspace_home=workspace.home if workspace else None,
        )
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._subscribers: dict[str, list[queue.Queue]] = {}
        self._on_complete_callbacks: dict[str, Callable[[dict[str, Any]], None]] = {}

        if self.workspace:
            interrupted_ids: set[str] = set()
            for saved in self.workspace.load_jobs(limit=60):
                jid = saved.get("job_id")
                if not jid:
                    continue
                if saved.get("status") in ("running", "paused", "pausing"):
                    saved["status"] = "interrupted"
                    saved["error"] = "服务重启前任务未完成"
                    self.workspace.save_job(saved)
                    interrupted_ids.add(jid)
                self._jobs[jid] = saved
            self.workspace.reconcile_interrupted_branches(active_job_ids=set(), interrupted_job_ids=interrupted_ids)

    def active_job_ids(self) -> set[str]:
        with self._lock:
            return {
                jid
                for jid, j in self._jobs.items()
                if j.get("status") in ("running", "paused", "pausing")
            }

    def get_active_job(self) -> dict[str, Any] | None:
        with self._lock:
            for j in self._jobs.values():
                if j.get("status") in ("running", "paused", "pausing"):
                    return self._public_job(j)
        return None

    def is_available(self) -> bool:
        return bool(self.env_info.get("available"))

    def doctor(self) -> dict[str, Any]:
        rt_cfg = RuntimeConfig.load(
            home_dir=self.workspace.home if self.workspace else None,
            lab_root=self.explicit_lab_root,
        )
        return run_runtime_doctor(rt_cfg)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [self._public_job(j) for j in self._jobs.values()]
        jobs.sort(key=lambda x: str(x.get("started_at") or ""), reverse=True)
        return jobs

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return self._public_job(j) if j else None

    def _public_job(self, j: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in j.items() if k not in ("_proc", "_control")}

    def _persist(self, job_id: str) -> None:
        if not self.workspace:
            return
        with self._lock:
            job = self._jobs.get(job_id)
            snap = self._public_job(job) if job else None
        if snap:
            self.workspace.save_job(snap)

    def _emit(self, job_id: str, event_type: str, payload: dict[str, Any]) -> None:
        evt = dict(
            type=event_type,
            job_id=job_id,
            timestamp=payload.get("timestamp") or datetime.now(timezone.utc).isoformat(),
            **{k: v for k, v in payload.items() if k != "timestamp"},
        )
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["events"].append(evt)
                if len(job["events"]) > 500:
                    job["events"] = job["events"][-500:]
                if event_type == "struct":
                    job["structured_events"].append(payload)
                    if len(job["structured_events"]) > 300:
                        job["structured_events"] = job["structured_events"][-300:]
                    et = payload.get("event_type")
                    if et == "paused_at_boundary":
                        job["status"] = "paused"
                        job["paused_step_index"] = payload.get("step_index")
                        job["paused_checkpoint"] = payload.get("checkpoint_path")
                    elif et == "resumed":
                        job["status"] = "running"
                    elif et == "checkpoint_saved":
                        job.setdefault("checkpoints", []).append(
                            dict(step_index=payload.get("step_index"), checkpoint_path=payload.get("checkpoint_path"), title=payload.get("title"))
                        )
                if payload.get("progress") is not None:
                    job["progress"] = int(payload["progress"])
                if payload.get("stage"):
                    job["stage"] = str(payload["stage"])
            subs = list(self._subscribers.get(job_id) or [])
        for q in subs:
            try:
                q.put_nowait(evt)
            except Exception:
                pass
        if event_type in ("stage", "struct", "control", "completed", "error"):
            self._persist(job_id)

    def subscribe(self, job_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                for ev in job["events"]:
                    q.put_nowait(ev)
            self._subscribers.setdefault(job_id, []).append(q)
        return q

    def unsubscribe(self, job_id: str, q: queue.Queue) -> None:
        with self._lock:
            subs = self._subscribers.get(job_id) or []
            if q in subs:
                subs.remove(q)

    def send_control(
        self,
        job_id: str,
        action: str,
        *,
        policy_override: dict[str, Any] | None = None,
        extra_turn: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send live pause / resume / step / stop / update_policy / inject_turn to an active sandbox job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f"Live job not found: {job_id}")
            if job["status"] not in ("running", "paused", "pausing"):
                raise RuntimeError(f"任务 {job_id} 当前状态为 {job['status']}，不支持运行中干预。")
            ctrl: LiveControlChannel | None = job.get("_control")
            if ctrl is None:
                raise RuntimeError("当前任务模式（旧套件脚本）不支持运行中安全边界暂停，请使用多轮交互式沙盘。")
            cur_status = job["status"]

        st = ctrl.send_command(action, policy_override=policy_override, extra_turn=extra_turn)
        if action == "pause" and cur_status == "running":
            with self._lock:
                self._jobs[job_id]["status"] = "pausing"
            self._emit(
                job_id,
                "control",
                dict(
                    action="pause_requested",
                    stage="waiting_in_flight",
                    message="已收到暂停请求，正在等待当前在途工作流/模型请求安全完成后停在检查点边界…",
                ),
            )
        elif action in ("resume", "step"):
            with self._lock:
                self._jobs[job_id]["status"] = "running"
            self._emit(
                job_id,
                "control",
                dict(
                    action=action,
                    stage="running",
                    message="已下发继续执行指令" if action == "resume" else "已下发单步推进 (+1 步) 指令",
                ),
            )
        elif action == "stop":
            self._emit(job_id, "control", dict(action="stop", stage="stopping", message="已下发安全停止指令，将在当前请求结束后保存已有检查点并退出。"))
        elif action == "update_policy":
            self._emit(job_id, "control", dict(action="update_policy", policy_override=policy_override, message="已更新后续步骤资源隔离策略，恢复执行时将立即生效。"))
        elif action == "inject_turn":
            self._emit(job_id, "control", dict(action="inject_turn", extra_turn=extra_turn, message="已向后续执行队列插入自定义业务轮次。"))
        return dict(ok=True, control=st, job=self.get_job(job_id))

    def start_sandbox_run(
        self,
        config: dict[str, Any],
        title: str | None = None,
        on_complete: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        self.env_info = detect_lab_environment(
            self.explicit_lab_root,
            workspace_home=self.workspace.home if self.workspace else None,
        )
        if not self.is_available():
            raise RuntimeError(self.env_info.get("reason") or "ForkManta Runtime not available")
        mode = str(config.get("mode") or "8238_multiturn")
        restart_mode = str(config.get("restart_mode") or "none")
        if restart_mode not in ("none", "n8n", "full"):
            raise ValueError(f"Unsupported restart_mode: {restart_mode}")

        is_generic = mode in ("generic_workflow_sandbox", "export_reimport_verify")
        slug_or_tid: Any = (
            str(config.get("workflow_slug") or "user_wf")
            if is_generic
            else (8238 if "8238" in mode else (8081 if "8081" in mode else 5508))
        )
        is_legacy_suite = mode.startswith("suite_")
        if not is_legacy_suite and not self.env_info.get("runtime_native_available"):
            raise RuntimeError(self.env_info.get("reason") or "ForkManta native Runtime dependencies incomplete")
        if is_legacy_suite and not (self.env_info.get("lab_root") and self.env_info.get("lab_python")):
            raise RuntimeError("完整基准套件模式需要本地研究基座（FORKMANTA_LAB_ROOT）；多轮交互沙盘可直接使用内置 ForkManta Runtime。")

        with self._lock:
            active = [j for j in self._jobs.values() if j["status"] in ("running", "paused", "pausing")]
            if active:
                raise ActiveJobConflictError(self._public_job(active[0]))
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            prefix = "reverify" if mode == "export_reimport_verify" else ("branch" if config.get("branch_id") else ("generic" if is_generic else ("live" if is_legacy_suite else "sandbox")))
            job_id = f"{prefix}-{slug_or_tid}-{ts}"
            ctrl_dir = (self.workspace.home / "controls") if self.workspace else Path(tempfile.gettempdir()) / "forkmanta_controls"
            ctrl_dir.mkdir(parents=True, exist_ok=True)
            ctrl_file = ctrl_dir / f"{job_id}.control.json"
            ctrl = None if is_legacy_suite else LiveControlChannel(ctrl_file)
            run_cfg = dict(config)
            if ctrl is not None:
                run_cfg["control_file"] = str(ctrl_file)
                if self.workspace:
                    run_cfg["forkmanta_home"] = str(self.workspace.home)
                if self.explicit_lab_root:
                    run_cfg["lab_root"] = self.explicit_lab_root
                run_cfg["runs_dir"] = self.env_info["runs_dir"]

            job = dict(
                job_id=job_id,
                mode=mode,
                template_id=slug_or_tid,
                title=title or config.get("branch_title") or f"{mode} 实时沙盘实验",
                restart_mode=restart_mode,
                parent_experiment_id=config.get("parent_experiment_id"),
                branch_id=config.get("branch_id"),
                strategy_id=config.get("strategy_id"),
                fork_step_index=config.get("fork_step_index"),
                branch_execution_mode=config.get("branch_execution_mode"),
                config={k: v for k, v in run_cfg.items() if k not in ("workflow_a", "workflow_b")},
                status="running",
                stage="initializing",
                progress=5,
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=None,
                run_name=None,
                experiment_id=None,
                paused_step_index=None,
                paused_checkpoint=None,
                checkpoints=[],
                error=None,
                events=[],
                structured_events=[],
                _control=ctrl,
            )
            self._jobs[job_id] = job
            if on_complete is not None:
                self._on_complete_callbacks[job_id] = on_complete
        self._persist(job_id)

        t = threading.Thread(target=self._run_worker, args=(job_id, run_cfg, slug_or_tid, is_legacy_suite), daemon=True)
        t.start()
        return self.get_job(job_id) or {}

    def start_live_experiment(
        self,
        template_id: int,
        custom_title: str | None = None,
        restart_mode: str = "none",
    ) -> dict[str, Any]:
        if template_id not in SUPPORTED_LIVE_SCENARIOS:
            raise ValueError(f"Unsupported live scenario template: {template_id}")
        spec = SUPPORTED_LIVE_SCENARIOS[template_id]
        cfg = dict(mode=spec["mode"], template_id=template_id, restart_mode=restart_mode)
        title = custom_title or (spec["title"] + (f" · 重启模式={restart_mode}" if restart_mode != "none" else ""))
        return self.start_sandbox_run(cfg, title=title)

    def _run_worker(self, job_id: str, config: dict[str, Any], template_id: int, is_legacy_suite: bool) -> None:
        runs_dir = Path(self.env_info["runs_dir"])
        before_runs = {p.name for p in runs_dir.iterdir() if p.is_dir()} if runs_dir.exists() else set()

        self._emit(
            job_id,
            "stage",
            dict(
                stage="booting_sandbox",
                progress=8,
                message=f"正在启动 ForkManta 独立隔离沙盘（{config.get('mode')}，restart={config.get('restart_mode', 'none')}）...",
            ),
        )

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        # CRITICAL (RC2): Forward discovered `.env` (e.g. `cwd:.env`) into child sandbox subprocesses
        # because child workers run with `cwd = workspace.home` instead of the user's launch directory!
        if not env.get("FORKMANTA_ENV_FILE"):
            try:
                rt_snap = RuntimeConfig.load(
                    home_dir=self.workspace.home if self.workspace else None,
                    lab_root=self.explicit_lab_root,
                )
                if rt_snap.llm_env_file:
                    env["FORKMANTA_ENV_FILE"] = str(rt_snap.llm_env_file)
            except Exception:
                pass
        run_name = None
        exp_id = None
        cfg_file: Path | None = None

        try:
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf8") as tf:
                json.dump(config, tf, ensure_ascii=False, indent=2)
                cfg_file = Path(tf.name)

            if is_legacy_suite:
                lab_root = Path(self.env_info["lab_root"])
                lab_python = Path(self.env_info["lab_python"])
                worker_script = Path(__file__).resolve().parent / "sandbox_worker.py"
                env["PYTHONPATH"] = str(lab_root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
                cmd = [str(lab_python), str(worker_script), str(cfg_file)]
                cwd = str(lab_root)
            elif str(config.get("mode") or "") in ("generic_workflow_sandbox", "export_reimport_verify"):
                cmd = [sys.executable, "-m", "forkmanta.generic.runner", str(cfg_file)]
                cwd = str(self.workspace.home if self.workspace else Path.cwd())
            else:
                # 100% self-contained ForkManta Runtime runner — ZERO ai_lab or lab.py import!
                cmd = [sys.executable, "-m", "forkmanta.runtime.runner", str(cfg_file)]
                cwd = str(self.workspace.home if self.workspace else Path.cwd())

            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf8",
                errors="replace",
                env=env,
            )
            with self._lock:
                self._jobs[job_id]["_proc"] = proc

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                safe_line = re.sub(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{8,}", "sk-***REDACTED***", line)
                if safe_line.startswith("TG_EVENT:RUN_DIR:"):
                    run_name = safe_line.split(":", 2)[2].strip()
                    with self._lock:
                        self._jobs[job_id]["run_name"] = run_name
                        self._jobs[job_id]["experiment_id"] = f"{run_name}__{template_id}"
                    self._emit(job_id, "run_dir", dict(run_name=run_name, experiment_id=f"{run_name}__{template_id}", message=f"已创建隔离运行目录 {run_name}"))
                elif safe_line.startswith("TG_STRUCT:"):
                    try:
                        sevt = json.loads(safe_line[len("TG_STRUCT:"):])
                        self._emit(job_id, "struct", sevt)
                    except Exception:
                        self._emit(job_id, "log", dict(message=safe_line[:300]))
                elif safe_line.startswith("TG_EVENT:DONE:"):
                    exp_id = safe_line.split(":", 2)[2].strip()
                else:
                    self._emit(job_id, "log", dict(message=safe_line[:300]))

            rc = proc.wait()
            if rc != 0:
                err_detail = f"隔离实机运行以非零状态退出 (exit={rc})"
                if run_name and (runs_dir / run_name / str(template_id) / "error.json").exists():
                    try:
                        ej = json.loads((runs_dir / run_name / str(template_id) / "error.json").read_text(encoding="utf8"))
                        err_detail = f"{err_detail}: {ej.get('error')}"
                    except Exception:
                        pass
                raise RuntimeError(err_detail)

            if not run_name and runs_dir.exists():
                after_runs = {p.name for p in runs_dir.iterdir() if p.is_dir()} - before_runs
                if after_runs:
                    run_name = sorted(after_runs)[-1]
            if not exp_id and run_name:
                exp_id = f"{run_name}__{template_id}"

            if run_name:
                tdir = runs_dir / run_name / str(template_id)
                if tdir.exists():
                    mode = str(config.get("mode") or "")
                    reality = "executed_branch" if config.get("branch_id") else "live_execution"
                    title = self._jobs[job_id]["title"]
                    meta = dict(
                        id=exp_id,
                        title=f"{title} ({run_name})",
                        created_at=datetime.now(timezone.utc).isoformat(),
                        source_kind="recorded_ai_run",
                        reality_mode=reality,
                        template_id=str(template_id),
                        sandbox_mode=mode,
                        restart_mode=config.get("restart_mode", "none"),
                        parent_experiment_id=config.get("parent_experiment_id"),
                        parent_branch_id=config.get("parent_branch_id"),
                        branch_id=config.get("branch_id"),
                        strategy_id=config.get("strategy_id"),
                        fork_step_index=config.get("fork_step_index"),
                        branch_execution_mode=config.get("branch_execution_mode"),
                        live_job_id=job_id,
                    )
                    (tdir / "workspace_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf8")

            with self._lock:
                self._jobs[job_id]["status"] = "completed"
                self._jobs[job_id]["stage"] = "completed"
                self._jobs[job_id]["progress"] = 100
                self._jobs[job_id]["experiment_id"] = exp_id
                self._jobs[job_id]["finished_at"] = datetime.now(timezone.utc).isoformat()
                cb = self._on_complete_callbacks.pop(job_id, None)
                snap = self._public_job(self._jobs[job_id])
            self._persist(job_id)
            if cb:
                try:
                    cb(snap)
                except Exception:
                    pass
            self._emit(
                job_id,
                "completed",
                dict(
                    stage="completed",
                    progress=100,
                    experiment_id=exp_id,
                    run_name=run_name,
                    branch_id=config.get("branch_id"),
                    message=f"真实隔离实验完成！已保存为 {exp_id}，可立即查看因果图谱、检查点与多分支横向对比。",
                ),
            )
        except Exception as exc:
            err_msg = re.sub(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{8,}", "sk-***REDACTED***", str(exc))
            with self._lock:
                self._jobs[job_id]["status"] = "failed"
                self._jobs[job_id]["stage"] = "failed"
                self._jobs[job_id]["error"] = err_msg
                self._jobs[job_id]["finished_at"] = datetime.now(timezone.utc).isoformat()
                cb = self._on_complete_callbacks.pop(job_id, None)
                snap = self._public_job(self._jobs[job_id])
            self._persist(job_id)
            if cb:
                try:
                    cb(snap)
                except Exception:
                    pass
            self._emit(job_id, "error", dict(stage="failed", error=err_msg, message=f"实验执行失败: {err_msg}"))
        finally:
            if cfg_file and cfg_file.exists():
                try:
                    cfg_file.unlink()
                except Exception:
                    pass
