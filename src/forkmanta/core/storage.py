"""Local workspace storage for saved ForkManta experiments, branches, and operator resolutions.

Never hardcodes user-specific paths; defaults to `./.forkmanta_workspace` or `$FORKMANTA_HOME`.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any


def get_workspace_home(explicit: str | Path | None = None) -> Path:
    if explicit:
        root = Path(explicit).expanduser().resolve()
    elif os.environ.get("FORKMANTA_HOME"):
        root = Path(os.environ["FORKMANTA_HOME"]).expanduser().resolve()
    else:
        root = (Path.cwd() / ".forkmanta_workspace").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", (name or "exp").strip()).strip("-")
    return s[:64] or "exp"


class WorkspaceStore:
    """Manages saved imported experiments, counterfactual branches, and local audit trails."""

    def __init__(self, home: str | Path | None = None):
        self.home = get_workspace_home(home)
        self.experiments_dir = self.home / "experiments"
        self.branches_dir = self.home / "branches"
        self.jobs_dir = self.home / "jobs"
        self.experiments_dir.mkdir(parents=True, exist_ok=True)
        self.branches_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    def create_imported_experiment(
        self,
        title: str,
        workflows: dict[str, dict[str, Any]],
        inventory: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[str, Path]:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        exp_id = f"imp-{ts}-{_safe_slug(title)}"
        exp_dir = self.experiments_dir / exp_id
        exp_dir.mkdir(parents=True, exist_ok=True)

        # Normalize into A/B pair plus full batch list
        keys = list(workflows.keys())
        pair = {}
        if "A" in workflows and "B" in workflows:
            pair = {"A": workflows["A"], "B": workflows["B"]}
        elif len(keys) >= 2:
            pair = {"A": workflows[keys[0]], "B": workflows[keys[1]]}
        elif len(keys) == 1:
            pair = {"A": workflows[keys[0]], "B": workflows[keys[0]]}

        (exp_dir / "before.json").write_text(json.dumps(pair, indent=2, ensure_ascii=False), encoding="utf8")
        (exp_dir / "workflows_batch.json").write_text(
            json.dumps(workflows, indent=2, ensure_ascii=False), encoding="utf8"
        )
        if inventory:
            (exp_dir / "observed.json").write_text(json.dumps(inventory, indent=2, ensure_ascii=False), encoding="utf8")
        meta = dict(
            id=exp_id,
            title=title,
            created_at=datetime.now(timezone.utc).isoformat(),
            source_kind="imported_workspace",
            reality_mode="static_analysis",
            workflow_count=len(workflows),
            workflow_names=[
                (w.get("name") if isinstance(w, dict) else str(k)) for k, w in workflows.items()
            ],
            **(metadata or {}),
        )
        (exp_dir / "workspace_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf8")
        return exp_id, exp_dir

    def list_saved_experiments(self) -> list[Path]:
        if not self.experiments_dir.exists():
            return []
        return sorted(
            [p for p in self.experiments_dir.iterdir() if p.is_dir() and (p / "before.json").exists()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

    def save_branch(self, experiment_id: str, branch_data: dict[str, Any]) -> dict[str, Any]:
        bdir = self.branches_dir / _safe_slug(experiment_id)
        bdir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:20]
        bid = branch_data.get("branch_id") or f"br-{ts}"
        record = {
            "experiment_id": experiment_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            **branch_data,
            "branch_id": bid,
        }
        (bdir / f"{_safe_slug(bid)}.json").write_text(
            json.dumps(record, indent=2, ensure_ascii=False), encoding="utf8"
        )
        return record

    def update_branch(self, experiment_id: str, branch_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        bpath = self.branches_dir / _safe_slug(experiment_id) / f"{_safe_slug(branch_id)}.json"
        if not bpath.exists():
            return None
        rec = json.loads(bpath.read_text(encoding="utf8"))
        rec.update(updates)
        rec["updated_at"] = datetime.now(timezone.utc).isoformat()
        bpath.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf8")
        return rec

    def save_job(self, job_data: dict[str, Any]) -> None:
        jid = job_data.get("job_id")
        if not jid:
            return
        clean = {k: v for k, v in job_data.items() if k != "_proc"}
        (self.jobs_dir / f"{_safe_slug(jid)}.json").write_text(
            json.dumps(clean, indent=2, ensure_ascii=False, default=str), encoding="utf8"
        )

    def load_jobs(self, limit: int = 30) -> list[dict[str, Any]]:
        if not self.jobs_dir.exists():
            return []
        out = []
        for p in sorted(self.jobs_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            try:
                out.append(json.loads(p.read_text(encoding="utf8")))
            except Exception:
                continue
        return out

    def list_branches(self, experiment_id: str) -> list[dict[str, Any]]:
        bdir = self.branches_dir / _safe_slug(experiment_id)
        if not bdir.exists():
            return []
        out = []
        for p in sorted(bdir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                out.append(json.loads(p.read_text(encoding="utf8")))
            except Exception:
                continue
        return out

    def reconcile_interrupted_branches(
        self,
        active_job_ids: set[str] | None = None,
        interrupted_job_ids: set[str] | None = None,
    ) -> int:
        """Keep branch execution_status strictly synchronized with job lifecycle across restarts."""
        if not self.branches_dir.exists():
            return 0
        active = set(active_job_ids or ())
        interrupted = set(interrupted_job_ids or ())
        changed = 0
        for bpath in self.branches_dir.glob("*/*.json"):
            try:
                rec = json.loads(bpath.read_text(encoding="utf8"))
            except Exception:
                continue
            st = str(rec.get("execution_status") or "")
            jid = rec.get("job_id")
            if st in ("running", "paused", "pausing"):
                if (jid and jid in interrupted) or (jid and jid not in active) or (not jid and not active):
                    rec["execution_status"] = "interrupted"
                    rec["error"] = rec.get("error") or "服务重启或进程中断前分支任务未完成"
                    rec["updated_at"] = datetime.now(timezone.utc).isoformat()
                    bpath.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf8")
                    changed += 1
        return changed
