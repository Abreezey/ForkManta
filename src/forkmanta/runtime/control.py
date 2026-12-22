"""Live execution control channel for safe mid-run pause, resume, step, stop, and policy intervention.

Uses atomic JSON file signaling inside the experiment run directory so it works reliably
across Windows subprocesses without socket hangs or signal hazards.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any


class LiveControlChannel:
    """Bidirectional control state shared between FastAPI (`LiveJobManager`) and runtime worker."""

    def __init__(self, control_file: str | Path):
        self.path = Path(control_file)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write(
                dict(
                    command="run",  # run | pause | step | stop
                    step_budget=0,
                    policy_override=None,
                    pending_turns=[],
                    updated_at=datetime.now(timezone.utc).isoformat(),
                    worker_state="running",  # running | waiting_in_flight | paused | stopped
                    paused_at_step=None,
                    paused_checkpoint=None,
                )
            )

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        for _ in range(5):
            try:
                return json.loads(self.path.read_text(encoding="utf8"))
            except Exception:
                time.sleep(0.03)
        return {}

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")
        try:
            tmp.replace(self.path)
        except Exception:
            self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")

    def read_state(self) -> dict[str, Any]:
        return self._read()

    def send_command(
        self,
        action: str,
        *,
        policy_override: dict[str, Any] | None = None,
        extra_turn: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Called by FastAPI when the user clicks Pause / Resume / Step / Stop / Update Policy."""
        st = self._read() or {}
        if action == "pause":
            st["command"] = "pause"
        elif action == "resume":
            st["command"] = "run"
        elif action == "step":
            st["command"] = "step"
            st["step_budget"] = int(st.get("step_budget") or 0) + 1
        elif action == "stop":
            st["command"] = "stop"
        elif action == "update_policy":
            if policy_override is not None:
                st["policy_override"] = policy_override
        elif action == "inject_turn":
            if extra_turn is not None:
                st.setdefault("pending_turns", []).append(extra_turn)
        else:
            raise ValueError(f"Unsupported control action: {action}")
        st["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._write(st)
        return st

    def set_worker_state(
        self,
        worker_state: str,
        *,
        paused_at_step: int | None = None,
        paused_checkpoint: str | None = None,
    ) -> None:
        st = self._read() or {}
        st["worker_state"] = worker_state
        if paused_at_step is not None:
            st["paused_at_step"] = paused_at_step
        if paused_checkpoint is not None:
            st["paused_checkpoint"] = paused_checkpoint
        st["worker_updated_at"] = datetime.now(timezone.utc).isoformat()
        self._write(st)

    def should_stop(self) -> bool:
        return self._read().get("command") == "stop"

    def consume_policy_override(self) -> dict[str, Any] | None:
        st = self._read() or {}
        pol = st.get("policy_override")
        if pol is not None:
            st["policy_override"] = None
            self._write(st)
        return pol

    def consume_pending_turns(self) -> list[dict[str, Any]]:
        st = self._read() or {}
        turns = list(st.get("pending_turns") or [])
        if turns:
            st["pending_turns"] = []
            self._write(st)
        return turns

    def wait_at_boundary(
        self,
        *,
        step_index: int,
        checkpoint_path: str | None = None,
        force_pause: bool = False,
        on_pause_entered=None,
        on_resumed=None,
        max_wait_sec: float = 1800.0,
    ) -> str:
        """Check control channel at a safe step boundary.

        Returns:
          'continue' | 'step' | 'stop'
        """
        st = self._read() or {}
        cmd = str(st.get("command") or "run")
        if cmd == "stop":
            self.set_worker_state("stopped", paused_at_step=step_index, paused_checkpoint=checkpoint_path)
            return "stop"

        if force_pause and cmd == "run":
            st["command"] = "pause"
            self._write(st)
            cmd = "pause"

        if cmd == "step":
            budget = int(st.get("step_budget") or 0)
            if budget > 0:
                st["step_budget"] = budget - 1
                self._write(st)
                self.set_worker_state("running")
                return "step"
            # Step budget exhausted -> pause cleanly!
            st["command"] = "pause"
            self._write(st)
            cmd = "pause"

        if cmd != "pause":
            self.set_worker_state("running")
            return "continue"

        # Enter safe paused boundary!
        self.set_worker_state("paused", paused_at_step=step_index, paused_checkpoint=checkpoint_path)
        if on_pause_entered is not None:
            on_pause_entered(step_index, checkpoint_path)

        deadline = time.monotonic() + max_wait_sec
        while time.monotonic() < deadline:
            time.sleep(0.25)
            cur = self._read() or {}
            c = str(cur.get("command") or "pause")
            if c == "stop":
                self.set_worker_state("stopped", paused_at_step=step_index, paused_checkpoint=checkpoint_path)
                return "stop"
            if c == "run":
                self.set_worker_state("running")
                if on_resumed is not None:
                    on_resumed("resume")
                return "continue"
            if c == "step":
                budget = int(cur.get("step_budget") or 0)
                if budget > 0:
                    cur["step_budget"] = budget - 1
                    cur["command"] = "pause"
                    self._write(cur)
                    self.set_worker_state("running")
                    if on_resumed is not None:
                        on_resumed("step")
                    return "step"
        return "stop"
