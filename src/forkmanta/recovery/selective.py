"""Selective recovery plan execution and non-destructive operator quarantine resolution."""
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from ..provenance.engine import apply_recovery_plan


def load_resolutions(target_dir: str | Path) -> list[dict[str, Any]]:
    p = Path(target_dir) / "resolutions.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def record_resolution(
    target_dir: str | Path,
    item_id: str,
    action: str,
    quarantine_queue: list[dict[str, Any]],
    recovery_plan: dict[str, Any],
    provenance: dict[str, Any] | None = None,
    operator: str = "operator",
    note: str = "",
    allow_tainted: bool = False,
) -> dict[str, Any]:
    """Record a non-destructive operator decision on a quarantined item and write resolved_recovery_plan.json.

    Never writes to external production databases; only updates local `resolutions.json`
    and `resolved_recovery_plan.json` for auditability and draft review.
    """
    if action not in ("assign-A", "assign-B", "keep-quarantined"):
        raise ValueError(f"Unsupported action: {action}")

    qitem = next((q for q in quarantine_queue if q.get("item_id") == item_id), None)
    if qitem is None:
        raise KeyError(f"Quarantined item not found: {item_id}")

    is_tainted = str(qitem.get("reason") or "").startswith("tainted:")
    if action in ("assign-A", "assign-B") and is_tainted and not allow_tainted:
        raise PermissionError(
            f"Refusing to restore causally tainted item '{item_id}' ({qitem.get('reason')}) without allow_tainted=True."
        )

    tdir = Path(target_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    resolutions = load_resolutions(tdir)
    rec = dict(
        item_id=item_id,
        store=qitem.get("store"),
        location=qitem.get("location"),
        action=action,
        operator=operator or "operator",
        note=note or "",
        allow_tainted=bool(allow_tainted),
        previous_status=qitem.get("status"),
        previous_reason=qitem.get("reason"),
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
    # Keep full append-only audit log
    resolutions.append(rec)
    (tdir / "resolutions.json").write_text(json.dumps(resolutions, indent=2, ensure_ascii=False), encoding="utf8")

    # Apply latest decision per item_id onto a fresh copy of recovery_plan
    latest_by_id = {r["item_id"]: r for r in resolutions}
    resolved_plan = json.loads(json.dumps(recovery_plan or {"restore": {}, "quarantine": {}, "replays": [], "retain_shared": []}))
    resolved_plan.setdefault("restore", {})
    for k in ("pg", "redis_memory", "redis_kv", "qdrant"):
        resolved_plan["restore"].setdefault(k, [])
    resolved_plan.setdefault("quarantine", {})
    for k in ("pg", "redis_memory", "redis_kv", "qdrant"):
        resolved_plan["quarantine"].setdefault(k, [])
    resolved_plan["operator_resolutions"] = resolutions

    prov = provenance or {}
    for iid, decision in latest_by_id.items():
        act = decision["action"]
        if act not in ("assign-A", "assign-B"):
            continue
        qi = next((q for q in quarantine_queue if q.get("item_id") == iid), None)
        if not qi:
            continue
        side = "A" if act == "assign-A" else "B"
        st = qi.get("store")
        if st == "qdrant":
            pid = qi.get("point_id") or iid.split(":", 1)[-1]
            col = qi.get("location")
            resolved_plan["quarantine"]["qdrant"] = [
                x for x in resolved_plan["quarantine"]["qdrant"] if str(x.get("point_id")) != str(pid)
            ]
            bucket = next((b for b in resolved_plan["restore"]["qdrant"] if b.get("side") == side and b.get("collection") == col), None)
            if bucket is None:
                bucket = dict(side=side, collection=col, point_ids=[], count=0, operator_resolved=True)
                resolved_plan["restore"]["qdrant"].append(bucket)
            if pid not in bucket["point_ids"]:
                bucket["point_ids"].append(pid)
                bucket["count"] = len(bucket["point_ids"])
        elif st == "pg":
            rid = qi.get("row_id")
            sel = qi.get("location")
            resolved_plan["quarantine"]["pg"] = [
                x for x in resolved_plan["quarantine"]["pg"] if not (x.get("selector") == sel and x.get("row_id") == rid)
            ]
            bucket = next((b for b in resolved_plan["restore"]["pg"] if b.get("side") == side and b.get("selector") == sel), None)
            if bucket is None:
                bucket = dict(side=side, selector=sel, row_ids=[], count=0, operator_resolved=True)
                resolved_plan["restore"]["pg"].append(bucket)
            if rid is not None and rid not in bucket["row_ids"]:
                bucket["row_ids"].append(rid)
                bucket["row_ids"].sort()
                bucket["count"] = len(bucket["row_ids"])
        elif st == "redis_memory":
            pos = qi.get("pos")
            key = qi.get("location")
            raw_rec = next((x for x in (prov.get("redis_memory_records") or []) if x.get("key") == key and x.get("pos") == pos), None)
            sel = raw_rec.get("selector") if raw_rec else key
            resolved_plan["quarantine"]["redis_memory"] = [
                x for x in resolved_plan["quarantine"]["redis_memory"] if not (x.get("key") == key and x.get("pos") == pos)
            ]
            if raw_rec:
                bucket = next((b for b in resolved_plan["restore"]["redis_memory"] if b.get("side") == side and b.get("key") == key), None)
                if bucket is None:
                    bucket = dict(side=side, selector=sel, key=key, count=0, messages_oldest_first=[], operator_resolved=True)
                    resolved_plan["restore"]["redis_memory"].append(bucket)
                if raw_rec.get("raw") not in bucket["messages_oldest_first"]:
                    bucket["messages_oldest_first"].append(raw_rec["raw"])
                    bucket["count"] = len(bucket["messages_oldest_first"])
        elif st == "redis_kv":
            seq = qi.get("seq")
            key = qi.get("location")
            raw_rec = next((x for x in (prov.get("kv_events") or []) if x.get("key") == key and x.get("seq") == seq), None)
            sel = raw_rec.get("selector") if raw_rec else key
            resolved_plan["quarantine"]["redis_kv"] = [
                x for x in resolved_plan["quarantine"]["redis_kv"] if not (x.get("key") == key and x.get("seq") == seq)
            ]
            resolved_plan["restore"]["redis_kv"].append(dict(
                side=side, selector=sel, key=key, value=qi.get("value"),
                exec_id=qi.get("exec_id"), seq=seq, operator_resolved=True,
            ))

    out_path = tdir / "resolved_recovery_plan.json"
    out_path.write_text(json.dumps(resolved_plan, indent=2, ensure_ascii=False), encoding="utf8")
    return dict(
        resolution=rec,
        resolutions_count=len(resolutions),
        resolved_plan_path=str(out_path),
        resolved_plan=resolved_plan,
    )


__all__ = ["apply_recovery_plan", "load_resolutions", "record_resolution"]
