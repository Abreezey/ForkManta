"""Standalone ForkManta CLI (`forkmanta`).

Commands:
  discover    Template-agnostic resource discovery & policy classification (JSON file, pair, folder, or run dir)
  scan        Shared resource collision scan on a run or workflow pair
  trace       Inspect native n8n SQLite execution traces & provenance records
  graph       Export forkmanta.graph/v2 topology, causal lineage, and timeline JSON
  plan        Generate multi-option remediation & selective recovery plan
  quarantine  List quarantined items with causal & ambiguity evidence
  resolve     Record non-destructive human resolution for a quarantined item
  verify      Four-state / four-dimension raw-evidence verification (PASS/FAIL/INSUFFICIENT_EVIDENCE/NOT_VERIFIED)
  serve       Launch ForkManta FastAPI server & desktop web interface
"""
import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .. import __version__
from ..adapters.n8n_trace import read_executions
from ..discovery.auto_discovery import analyze_workflow_pair, explain_recovery_plan, synthesize_regression_tasks
from ..graph.exporter import export_causal_graph
from ..isolation.planner import generate_remediation_options
from ..recovery.selective import record_resolution
from ..runtime import RuntimeConfig, RuntimeLifecycleManager, format_doctor_report, run_runtime_doctor
from ..verification.verifier import verify_experiment_dir


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def _load_optional(path: Path, default: Any = None) -> Any:
    return _read_json(path) if path.exists() else default


def _unwrap_workflow(raw: Any) -> dict[str, Any]:
    wf = raw
    while isinstance(wf, dict) and isinstance(wf.get("workflow"), dict):
        wf = wf["workflow"]
    return wf if isinstance(wf, dict) else {}


def _load_pair_from_target(target: Path) -> tuple[dict[str, Any], Path | None]:
    if target.is_file():
        raw = _read_json(target)
        if isinstance(raw, dict) and "A" in raw and "B" in raw:
            return {"A": _unwrap_workflow(raw["A"]), "B": _unwrap_workflow(raw["B"])}, None
        wf = _unwrap_workflow(raw)
        return {"A": wf, "B": wf}, None
    if (target / "before.json").exists():
        raw = _read_json(target / "before.json")
        return raw, target
    if (target / "22827-before.json").exists():
        raw = _read_json(target / "22827-before.json")
        return raw, target
    # Batch folder of JSON files
    jsons = sorted(p for p in target.glob("*.json") if p.is_file())
    if len(jsons) >= 2:
        return {"A": _unwrap_workflow(_read_json(jsons[0])), "B": _unwrap_workflow(_read_json(jsons[1]))}, None
    if len(jsons) == 1:
        wf = _unwrap_workflow(_read_json(jsons[0]))
        return {"A": wf, "B": wf}, None
    raise FileNotFoundError(f"No workflow JSON or run directory found at {target}")


def cmd_discover(args: argparse.Namespace) -> int:
    target = Path(args.path)
    pair, tdir = _load_pair_from_target(target)
    observed = _load_optional(tdir / "observed.json", {}) if tdir else {}
    executions = _load_optional(tdir / "shared_executions.json", []) if tdir else []
    pg_events = _load_optional(tdir / "pg_audit.json", []) if tdir else []
    redis_events = _load_optional(tdir / "redis_audit_snapshot.json", []) if tdir else []
    qdrant_events = _load_optional(tdir / "qdrant_audit.json", []) if tdir else []
    analysis = analyze_workflow_pair(
        pair, inventory=observed, executions=executions,
        pg_events=pg_events, redis_events=redis_events, qdrant_events=qdrant_events,
    )
    out: dict[str, Any] = dict(analysis=analysis)
    if tdir and (tdir / "provenance.json").exists():
        prov = _read_json(tdir / "provenance.json")
        out["explained_recovery"] = explain_recovery_plan(analysis, prov)
        if executions:
            out["synthesized_regression"] = synthesize_regression_tasks(executions, prov)
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    print(f"inventory_complete={analysis['inventory_complete']} shared={len(analysis['shared'])} unresolved={len(analysis['unresolved'])}")
    for g in analysis["shared"]:
        print(f"  [{g['policy']:31s}] {g['key']:28s} auto={g['auto_rewritable']} | {g['rationale']}")
    for u in analysis["unresolved"]:
        print(f"  [unresolved                     ] {u.get('node') or u.get('selector')} | {u.get('reason')}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    return cmd_discover(args)


def cmd_trace(args: argparse.Namespace) -> int:
    target = Path(args.path)
    if target.is_file() and target.suffix in (".sqlite", ".db"):
        traces = read_executions(target)
        out = dict(sqlite=str(target), executions_count=len(traces), executions=traces)
    else:
        execs = _load_optional(target / "shared_executions.json", [])
        prov = _load_optional(target / "provenance.json", {})
        out = dict(
            directory=str(target),
            shared_executions=len(execs),
            provenance_counts=dict(
                pg=len(prov.get("pg_records") or []),
                redis_memory=len(prov.get("redis_memory_records") or []),
                redis_kv=len(prov.get("kv_events") or []),
                redis_queue=len(prov.get("queue_events") or []),
                qdrant=len(prov.get("qdrant_points") or {}),
            ),
        )
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    target = Path(args.path)
    pair, tdir = _load_pair_from_target(target)
    observed = _load_optional(tdir / "observed.json", {}) if tdir else {}
    conflicts = _load_optional(tdir / "conflicts.json", None) if tdir else None
    if conflicts is None:
        ad = analyze_workflow_pair(pair, inventory=observed)
        conflicts = dict(shared=ad["shared"], unknown=ad["unresolved"])
    prov = _load_optional(tdir / "provenance.json", None) if tdir else None
    plan = _load_optional(tdir / "recovery_plan.json", None) if tdir else None
    mapping = _load_optional(tdir / "mapping.json", []) if tdir else []
    applied = _load_optional(tdir / "recovery_applied.json", None) if tdir else None
    results = _load_optional(tdir / "results.json", []) if tdir else []
    graph = export_causal_graph(
        template_id=target.name, conflicts=conflicts, provenance=prov,
        recovery_plan=plan, mapping=mapping, applied=applied,
        before_pair=pair, results=results,
        reality_mode="historical_replay" if results else "static_analysis",
    )
    if args.out:
        Path(args.out).write_text(json.dumps(graph, indent=2, ensure_ascii=False), encoding="utf8")
        print(f"Exported {graph['schema']} ({len(graph['nodes'])} nodes, {len(graph['edges'])} edges) -> {args.out}")
    else:
        print(json.dumps(graph, indent=2, ensure_ascii=False))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    target = Path(args.path)
    pair, tdir = _load_pair_from_target(target)
    observed = _load_optional(tdir / "observed.json", {}) if tdir else {}
    conflicts = _load_optional(tdir / "conflicts.json", None) if tdir else None
    if conflicts is None:
        ad = analyze_workflow_pair(pair, inventory=observed)
        conflicts = dict(shared=ad["shared"], unknown=ad["unresolved"])
    prov = _load_optional(tdir / "provenance.json", None) if tdir else None
    plan = _load_optional(tdir / "recovery_plan.json", None) if tdir else None
    applied = _load_optional(tdir / "recovery_applied.json", None) if tdir else None
    mapping = _load_optional(tdir / "mapping.json", []) if tdir else []
    results = _load_optional(tdir / "results.json", []) if tdir else []
    tel_health = _load_optional(tdir / "telemetry_health.json", None) if tdir else None
    graph = export_causal_graph(
        template_id=target.name, conflicts=conflicts, provenance=prov,
        recovery_plan=plan, mapping=mapping, applied=applied, before_pair=pair, results=results,
    )
    opts = generate_remediation_options(
        conflicts=conflicts, provenance=prov, recovery_plan=plan, recovery_applied=applied,
        mapping=mapping, results=results, quarantine_queue=graph.get("quarantine_queue"),
        telemetry_health=tel_health,
    )
    if args.json:
        print(json.dumps(opts, indent=2, ensure_ascii=False))
        return 0
    for o in opts["options"]:
        star = "* " if o["recommended"] else "  "
        print(f"{star}[{o['id']:33s}] basis={o['evidence_basis']:23s} clean={o['clean_retained']} quar={o['quarantined_for_review']} risk={o['residual_leak_risk']} | {o['title']}")
    return 0


def cmd_quarantine(args: argparse.Namespace) -> int:
    tdir = Path(args.path)
    graph = _load_optional(tdir / "graph.json", None)
    if graph is None:
        pair, _ = _load_pair_from_target(tdir)
        graph = export_causal_graph(
            tdir.name,
            conflicts=_load_optional(tdir / "conflicts.json", {}),
            provenance=_load_optional(tdir / "provenance.json", None),
            recovery_plan=_load_optional(tdir / "recovery_plan.json", None),
            before_pair=pair,
        )
    items = list(graph.get("quarantine_queue") or [])
    if args.status != "all":
        items = [q for q in items if args.status in str(q.get("status") or "") or args.status in str(q.get("reason") or "")]
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return 0
    if not items:
        print("No quarantined items matched.")
        return 0
    for q in items:
        print(f"  {q['item_id']:45s} [{q.get('status'):24s}] {q.get('reason')}")
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    tdir = Path(args.path)
    graph = _load_optional(tdir / "graph.json", None)
    prov = _load_optional(tdir / "provenance.json", {})
    plan = _load_optional(tdir / "recovery_plan.json", {})
    if graph is None:
        pair, _ = _load_pair_from_target(tdir)
        graph = export_causal_graph(tdir.name, _load_optional(tdir / "conflicts.json", {}), prov, plan, before_pair=pair)
    try:
        res = record_resolution(
            target_dir=tdir,
            item_id=args.item,
            action=args.action,
            quarantine_queue=graph.get("quarantine_queue") or [],
            recovery_plan=plan,
            provenance=prov,
            operator=args.operator,
            note=args.note,
            allow_tainted=args.allow_tainted,
        )
    except (KeyError, PermissionError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Recorded resolution for {args.item}: {args.action} -> {res['resolved_plan_path']}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    target = Path(args.path)
    if (target / "before.json").exists() or (target / "22827-before-report.json").exists():
        tdirs = [target]
    else:
        tdirs = sorted(p for p in target.iterdir() if p.is_dir() and ((p / "before.json").exists() or (p / "22827-before-report.json").exists()))
    if not tdirs:
        print(f"No verifiable experiment directories found under {target}", file=sys.stderr)
        return 2
    reports = [verify_experiment_dir(d) for d in tdirs]
    statuses = [r["overall_status"] for r in reports]
    if "FAIL" in statuses:
        overall, rc = "FAIL", 1
    elif "INSUFFICIENT_EVIDENCE" in statuses:
        overall, rc = "INSUFFICIENT_EVIDENCE", 3
    elif "NOT_VERIFIED" in statuses:
        overall, rc = "NOT_VERIFIED", 4
    else:
        overall, rc = "PASS", 0
    out = dict(target=str(target), overall_status=overall, templates=reports)
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        for r in reports:
            d = r["dimensions"]
            print(
                f"[{r['overall_status']:21s}] template={r['template']} | "
                f"security={d['security']['status']} attribution={d['attribution']['status']} "
                f"recovery={d['recovery']['status']} business={d['business']['status']}"
            )
            for f in r["failures"]:
                print(f"  ! FAIL: {f}")
            for n in r["notes"]:
                print(f"  * NOTE: {n}")
            uv = r.get("unified_verdict") or {}
            if uv:
                print(
                    f"  = UNIFIED: safety={uv.get('safety_verdict')} ({uv.get('safety_label_zh')}) | "
                    f"business={uv.get('business_verdict')} | recovery={uv.get('recovery_kind')} | restart={uv.get('restart_verdict')}"
                )
    return rc


def cmd_runtime(args: argparse.Namespace) -> int:
    cfg = RuntimeConfig.load(
        home_dir=getattr(args, "workspace", None),
        lab_root=getattr(args, "lab_root", None),
        env_file=getattr(args, "env_file", None),
    )
    mgr = RuntimeLifecycleManager(cfg)
    action = args.runtime_action
    if action == "doctor":
        rep = run_runtime_doctor(cfg)
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            print(format_doctor_report(rep))
        return 0 if rep["ok"] else 1
    if action == "up":
        res = mgr.up()
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else format_doctor_report(res["doctor"]))
        return 0
    if action == "status":
        res = mgr.status()
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(f"Runtime status: {res['state'].get('status')} | runs_dir={res['state'].get('runs_dir')}")
            print(format_doctor_report(res["doctor"]))
        return 0
    if action == "down":
        res = mgr.down()
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else f"ForkManta Runtime stopped (terminated={res['terminated_pids']}).")
        return 0
    return 2


def cmd_export(args: argparse.Namespace) -> int:
    from ..export.packager import export_deliverable_package

    tdir = Path(args.path).resolve()
    if not tdir.is_dir():
        print(f"Error: experiment directory not found: {tdir}", file=sys.stderr)
        return 2
    out_root = Path(args.out).resolve() if args.out else (tdir / "exports")
    conflicts = _load_optional(tdir / "conflicts.json", None)
    if conflicts is None:
        pair, _ = _load_pair_from_target(tdir)
        ad = analyze_workflow_pair(pair, inventory=_load_optional(tdir / "observed.json", {}))
        conflicts = dict(shared=ad["shared"], unknown=ad["unresolved"])
    res = export_deliverable_package(
        tdir,
        exp_id=tdir.name,
        title=args.title or tdir.name,
        out_root=out_root,
        conflicts=conflicts,
        mapping=_load_optional(tdir / "mapping.json", []),
        resource_policies=_load_optional(tdir / "resource_policies.json", {}),
        recovery_plan=_load_optional(tdir / "recovery_plan.json", None),
        verification=verify_experiment_dir(tdir),
        unified_verdict=(verify_experiment_dir(tdir) or {}).get("unified_verdict"),
        target_side=args.side,
        namespace_suffix=args.suffix,
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(f"Exported repaired workflow package -> {res['export_dir']}")
        print(f"  ZIP: {res['zip_path']}")
        print(f"  Enabled parameter changes: {res['diff']['enabled_changes_count']} | Hygiene OK: {res['diff']['hygiene_ok']}")
    return 0


def cmd_reverify(args: argparse.Namespace) -> int:
    from contextlib import redirect_stdout
    from ..export.reimport_verifier import verify_exported_workflow_reimport

    cfg = RuntimeConfig.load(home_dir=args.workspace, lab_root=args.lab_root, env_file=getattr(args, "env_file", None))
    parent_dir = Path(args.from_experiment).resolve() if getattr(args, "from_experiment", None) else None
    rv_mode = getattr(args, "mode", "quick") or "quick"
    if args.json:
        with redirect_stdout(sys.stderr):
            res = verify_exported_workflow_reimport(
                original_workflow_path=Path(args.original).resolve(),
                repaired_workflow_path=Path(args.repaired).resolve(),
                rt_cfg=cfg,
                mode=rv_mode,
                parent_experiment_dir=parent_dir,
                title=args.title or "CLI 导出件干净环境重导验证",
            )
    else:
        res = verify_exported_workflow_reimport(
            original_workflow_path=Path(args.original).resolve(),
            repaired_workflow_path=Path(args.repaired).resolve(),
            rt_cfg=cfg,
            mode=rv_mode,
            parent_experiment_dir=parent_dir,
            title=args.title or "CLI 导出件干净环境重导验证",
        )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        st_tag = str(res.get("overall_status") or ("PASS" if res["passed"] else "FAIL")).upper()
        print(f"[{st_tag}] Re-Import Verification -> {res['reimport_experiment_id']}")
        if res.get("overall_label_zh"):
            print(f"  Summary  : {res['overall_label_zh']}")
        for lk, lv in (res.get("verification_layers") or {}).items():
            cnt_note = ""
            if lv.get("expected_count"):
                cnt_note = f" [{lv.get('completed_count', 0)}/{lv.get('expected_count')} 完成, 缺失 {lv.get('missing_count', 0)}]"
            print(f"  {lk:30s}: {lv.get('status'):21s} ({lv.get('label_zh')}){cnt_note}")
        if res.get("evidence_conflicts"):
            for cf in res["evidence_conflicts"]:
                print(f"  ! CONFLICT [{cf.get('layer')}]: {cf.get('message_zh')}")
        if res.get("missing_evidence_summary"):
            for ms in res["missing_evidence_summary"]:
                print(f"  ? MISSING  [{ms.get('layer')}]: {ms.get('missing_items')} -> {ms.get('reason_zh')}")
        print(f"  Safety   : {res['safety_verdict']} ({res['safety_label_zh']})")
        print(f"  Business : {res['business_verdict']} ({res['business_label_zh']})")
        print(f"  Shared   : {res['dangerous_shared_remaining'] if res.get('shared_check_verified', True) else 'UNKNOWN (missing shared check)'}")
        ic = res.get("input_comparison") or {}
        if ic.get("has_parent_reference"):
            print(f"  Inputs   : {'MATCHED' if ic.get('same_inputs') is True else ('DRIFTED' if ic.get('same_inputs') is False else 'INSUFFICIENT_EVIDENCE')} ({ic.get('summary_zh')})")
        else:
            print("  Inputs   : NO_PARENT_REFERENCE (无法确认原故障同输入一致性)")
    return 0 if res["passed"] else 1


def cmd_counterfactual(args: argparse.Namespace) -> int:
    from ..counterfactual import discover_counterfactual_candidates, run_counterfactual_study
    from ..runtime.config import RuntimeConfig

    run_dir = Path(args.path).resolve()
    if args.cf_action == "candidates":
        res = discover_counterfactual_candidates(run_folder=run_dir, target_side=args.side, checkpoint_file=args.checkpoint)
    else:
        rt_cfg = RuntimeConfig.load(home_dir=args.workspace, lab_root=args.lab_root)
        res = run_counterfactual_study(
            run_folder=run_dir,
            target_side=args.side,
            checkpoint_file=args.checkpoint,
            repeats=args.repeats,
            max_interventions=args.budget,
            rt_cfg=rt_cfg,
        )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        if args.cf_action == "candidates":
            print(f"Target side={res['target_side']} | candidates={len(res['candidates'])} | controls={len(res['unrelated_controls'])}")
            for c in res["candidates"]:
                print(f"  [{c['priority_score']:2d}] {c['record_id']} ({c['business_owner']}/{c['taint_status']}) | {c['content_preview'][:60]}")
        else:
            print(f"Interventions={res['interventions_executed']} | calls={res['total_chat_calls']} | tokens={res['total_tokens']}")
            print(f"Causes={res['identified_causes']} | RuledOut={res['ruled_out_candidates']} | Status={res['minimality_status']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import os
    import uvicorn

    if args.runs_dir:
        os.environ["FORKMANTA_RUNS_DIRS"] = ";".join(str(Path(p).resolve()) for p in args.runs_dir)
    if args.workspace:
        os.environ["FORKMANTA_HOME"] = str(Path(args.workspace).resolve())
    if args.lab_root:
        os.environ["FORKMANTA_LAB_ROOT"] = str(Path(args.lab_root).resolve())
    if getattr(args, "env_file", None):
        os.environ["FORKMANTA_ENV_FILE"] = str(Path(args.env_file).resolve())
    if args.frontend_dist:
        os.environ["FORKMANTA_FRONTEND_DIST"] = str(Path(args.frontend_dist).resolve())

    print(f"ForkManta v{__version__} server listening on http://{args.host}:{args.port}")
    uvicorn.run("forkmanta.server.app:create_app", factory=True, host=args.host, port=args.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="forkmanta", description="ForkManta AI Agent Copy-Safety CLI")
    parser.add_argument("--version", action="version", version=f"forkmanta {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name, help_txt, fn in [
        ("discover", "Template-agnostic resource discovery and policy classification", cmd_discover),
        ("scan", "Scan workflow pair or run directory for shared resource collisions", cmd_scan),
        ("plan", "Generate multi-option remediation comparison and selective recovery plan", cmd_plan),
    ]:
        p = sub.add_parser(cmd_name, help=help_txt)
        p.add_argument("path", help="Workflow JSON file, pair JSON, directory, or recorded run directory")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=fn)

    p_tr = sub.add_parser("trace", help="Inspect native n8n SQLite execution traces or recorded provenance")
    p_tr.add_argument("path")
    p_tr.set_defaults(func=cmd_trace)

    p_gr = sub.add_parser("graph", help="Export forkmanta.graph/v2 topology & timeline JSON")
    p_gr.add_argument("path")
    p_gr.add_argument("-o", "--out", help="Output file path")
    p_gr.set_defaults(func=cmd_graph)

    p_q = sub.add_parser("quarantine", help="Inspect quarantined items with causal evidence")
    p_q.add_argument("path")
    p_q.add_argument("--status", choices=["all", "ambiguous", "external", "tainted", "insufficient"], default="all")
    p_q.add_argument("--json", action="store_true")
    p_q.set_defaults(func=cmd_quarantine)

    p_res = sub.add_parser("resolve", help="Record non-destructive operator decision on a quarantined item")
    p_res.add_argument("path")
    p_res.add_argument("--item", required=True)
    p_res.add_argument("--action", required=True, choices=["assign-A", "assign-B", "keep-quarantined"])
    p_res.add_argument("--operator", default="operator")
    p_res.add_argument("--note", default="")
    p_res.add_argument("--allow-tainted", action="store_true")
    p_res.set_defaults(func=cmd_resolve)

    p_ver = sub.add_parser("verify", help="Verify security, attribution, recovery, and business from raw evidence")
    p_ver.add_argument("path")
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=cmd_verify)

    p_rt = sub.add_parser("runtime", help="Diagnose and manage isolated ForkManta Runtime (doctor|up|status|down)")
    p_rt.add_argument("runtime_action", choices=["doctor", "up", "status", "down"])
    p_rt.add_argument("--workspace", help="Optional FORKMANTA_HOME directory")
    p_rt.add_argument("--lab-root", help="Optional local runtime binaries/templates root")
    p_rt.add_argument("--env-file", help="Optional .env file path for LLM & runtime settings")
    p_rt.add_argument("--json", action="store_true")
    p_rt.set_defaults(func=cmd_runtime)

    p_exp = sub.add_parser("export", help="Export clean n8n-importable repaired workflow package & diff report")
    p_exp.add_argument("path", help="Experiment or run directory")
    p_exp.add_argument("-o", "--out", help="Output root directory")
    p_exp.add_argument("--side", default="B", choices=["A", "B"])
    p_exp.add_argument("--suffix", default="copy")
    p_exp.add_argument("--title", default=None)
    p_exp.add_argument("--json", action="store_true")
    p_exp.set_defaults(func=cmd_export)

    p_rv = sub.add_parser("reverify", help="Re-import exported original+repaired JSON into a brand-new sandbox & verify")
    p_rv.add_argument("--original", required=True, help="Path to exported workflow.original.json")
    p_rv.add_argument("--repaired", required=True, help="Path to exported workflow.repaired.json")
    p_rv.add_argument("--mode", default="quick", choices=["quick", "full"], help="quick (L1-L4) or full (L1-L5 incl. new learning + restart)")
    p_rv.add_argument("--from-experiment", default=None, help="Parent experiment directory to inherit exact effective inputs from")
    p_rv.add_argument("--workspace", help="Optional FORKMANTA_HOME directory")
    p_rv.add_argument("--lab-root", help="Optional local runtime root")
    p_rv.add_argument("--env-file", help="Optional .env file path")
    p_rv.add_argument("--title", default=None)
    p_rv.add_argument("--json", action="store_true")
    p_rv.set_defaults(func=cmd_reverify)

    p_cf = sub.add_parser("counterfactual", help="Discover candidates or run counterfactual provenance & minimal repair")
    p_cf.add_argument("cf_action", choices=["candidates", "run"])
    p_cf.add_argument("path", help="Experiment or branch directory")
    p_cf.add_argument("--side", default=None, choices=["A", "B"])
    p_cf.add_argument("--checkpoint", default=None)
    p_cf.add_argument("--repeats", type=int, default=1)
    p_cf.add_argument("--budget", type=int, default=8)
    p_cf.add_argument("--workspace", help="Optional FORKMANTA_HOME directory")
    p_cf.add_argument("--lab-root", help="Optional local runtime root")
    p_cf.add_argument("--json", action="store_true")
    p_cf.set_defaults(func=cmd_counterfactual)

    p_srv = sub.add_parser("serve", help="Start ForkManta FastAPI server and desktop web workbench")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--runs-dir", action="append", help="Directory containing recorded ForkManta runs")
    p_srv.add_argument("--workspace", help="Workspace directory for saved imports, branches, and resolutions")
    p_srv.add_argument("--lab-root", help="Optional isolated lab harness root for live n8n experiment execution")
    p_srv.add_argument("--env-file", help="Optional .env file path for LLM & runtime settings")
    p_srv.add_argument("--frontend-dist", help="Optional built frontend dist directory")
    p_srv.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
