"""Runtime lifecycle commands (`forkmanta runtime up | status | down`)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
from typing import Any

from .config import RuntimeConfig
from .doctor import run_runtime_doctor


class RuntimeLifecycleManager:
    """Manages ForkManta Runtime local state directory, health checks, and clean shutdown."""

    def __init__(self, cfg: RuntimeConfig | None = None):
        self.cfg = cfg or RuntimeConfig.load()
        self.state_dir = self.cfg.home_dir / "runtime"
        self.state_file = self.state_dir / "state.json"

    def _read_state(self) -> dict[str, Any]:
        if not self.state_file.exists():
            return {}
        try:
            return json.loads(self.state_file.read_text(encoding="utf8"))
        except Exception:
            return {}

    def _write_state(self, data: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")

    def up(self) -> dict[str, Any]:
        """Validate isolated runtime dependencies, prepare runtime dirs, and mark runtime ready."""
        doc = run_runtime_doctor(self.cfg)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.runs_dir.mkdir(parents=True, exist_ok=True)
        state = dict(
            status="ready_on_demand" if doc["ok"] else "degraded_offline_only",
            started_at=datetime.now(timezone.utc).isoformat(),
            ready_8238=doc["ready_8238"],
            ready_5508=doc["ready_5508"],
            ready_generic=doc.get("ready_generic", False),
            readiness_stages=doc.get("readiness_stages") or {},
            runs_dir=str(self.cfg.runs_dir),
            tracked_pids=[],
            mode="ephemeral_per_experiment",
        )
        self._write_state(state)
        return dict(state=state, doctor=doc)

    def status(self) -> dict[str, Any]:
        doc = run_runtime_doctor(self.cfg)
        st = self._read_state()
        if not st:
            st = dict(status="stopped", ready_8238=doc["ready_8238"], ready_5508=doc["ready_5508"], runs_dir=str(self.cfg.runs_dir))
        return dict(state=st, doctor=doc)

    def down(self) -> dict[str, Any]:
        st = self._read_state()
        terminated: list[int] = []
        for pid in (st.get("tracked_pids") or []):
            try:
                os.kill(int(pid), signal.SIGTERM)
                terminated.append(int(pid))
            except Exception:
                pass
        st["status"] = "stopped"
        st["stopped_at"] = datetime.now(timezone.utc).isoformat()
        st["tracked_pids"] = []
        self._write_state(st)
        return dict(ok=True, terminated_pids=terminated, state=st)
