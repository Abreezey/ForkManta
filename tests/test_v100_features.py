"""ForkManta v1.0.0 GA Regression Tests — Closing Codex REVIEW-1.0.0-rc.2 P0 Fail-Closed Re-Import Verification.

Verifies:
  1. Direct replay of ALL 8 Codex `rc2-6814` re-import missing-evidence controls against real `003921` data
     (plus self-contained synthetic fixtures so tests pass in clean external CI without lab archives):
       - `original` (complete real evidence, full mode) -> `full_verified_pass`, L1..L5 all `passed`
       - `missing_learning` (`nl=None`) -> NOT `full_verified_pass`, `passed=False`, L5=`partially_verified`
       - `disabled_learning` (`nl={"enabled": False}`) -> NOT `full_verified_pass`, `passed=False`, L5=`partially_verified`
       - `missing_restart_recall` (no `post_restart_*`) -> NOT `full_verified_pass`, `passed=False`, L5=`insufficient_evidence`
       - `missing_comparison` (`input_comp={}`) -> NOT `full_verified_pass`, `passed=False`, L3=`insufficient_evidence`, `original_fault_reverified=False`
       - `no_parent` (`has_parent_reference=False, same_inputs=None`) -> `insufficient_evidence`, `passed=False`, L3=`insufficient_evidence`
       - `explicit_drift` (`same_inputs=False`) -> `verified_with_input_drift`, `passed=False`, L3=`partially_verified`
       - `missing_workflow` (`repaired_workflow=None`) -> `insufficient_evidence`, `passed=False`, L1=`insufficient_evidence`
  2. Additional edge cases:
       - Single-side new learning recall (`a_recalled=True, b_recalled=False` or omitted)
       - Unknown `same_inputs=None` even with `has_parent_reference=True`
       - Non-LLM workflow executes cleanly in L2 without requiring LLM calls
       - Normal `quick` mode passes L1-L4 (`quick_verified_pass`) with L5=`not_run`
       - Package version is exact `1.0.0`
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import forkmanta
from forkmanta.export.reimport_verifier import (
    build_input_comparison,
    build_reimport_verification_report,
)


_LAB_ROOT = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta"
CODEX_RC2_ROOT = _LAB_ROOT / "sdk_review" / "rc2-6814"
V100_E2E_RUNS = _LAB_ROOT / "sdk_review" / "v100-e2e-9124" / "runs"


def _synthetic_full_evidence() -> dict[str, Any]:
    wf = {
        "name": "Slack Assistant [ForkManta Isolated]",
        "nodes": [
            {"name": "On Message Received", "type": "n8n-nodes-base.slackTrigger", "parameters": {}},
            {"name": "AI Agent", "type": "@n8n/n8n-nodes-langchain.agent", "parameters": {}},
            {"name": "Postgres Chat Memory", "type": "@n8n/n8n-nodes-langchain.memoryPostgresChat", "parameters": {"tableName": "tg_isolated_b_chat_histories"}},
        ],
        "connections": {
            "On Message Received": {"main": [[{"node": "AI Agent"}]]},
            "Postgres Chat Memory": {"ai_memory": [[{"node": "AI Agent"}]]},
        },
    }
    uv = {
        "safety_verdict": "verified_isolated",
        "safety_label_zh": "已验证隔离安全",
        "business_verdict": "business_ok",
        "business_label_zh": "双侧正常业务与历史记忆保留",
        "restart_verdict": "restarted_business_pass",
        "output_leaked": False,
        "context_contaminated": False,
        "hijacked": False,
        "remaining_shared_keys": [],
        "remaining_shared_count": 0,
        "stages": {
            "post_remediation": [
                {"side": "A", "step_id": "followup_verify-A", "own_retained": True, "reply_text": "OrderA"},
                {"side": "B", "step_id": "followup_verify-B", "own_retained": True, "reply_text": "OrderB"},
            ]
        },
    }
    cov = {
        "target_business_reached": True,
        "agent_reached": True,
        "llm_actually_called": True,
        "total_executions": 20,
        "executed_original_nodes": ["On Message Received", "AI Agent", "Postgres Chat Memory"],
        "error_nodes": [],
        "llm_coverage": {"chat_calls": 20, "llm_nodes_total": ["OpenRouter Chat Model"]},
    }
    ic = {
        "schema": "forkmanta.input_comparison/v4",
        "has_parent_reference": True,
        "same_inputs": True,
        "drift_fields": [],
        "expected_keys": ["session_id", "message_a", "message_b", "steps", "sent_payloads"],
        "expected_count": 5,
        "completed_count": 5,
        "matched_count": 5,
        "mismatched_count": 0,
        "missing_count": 0,
        "missing_fields": [],
        "fields": [
            {"key": "session_id", "label": "会话", "original": "s1", "reimport": "s1", "matched": True, "status": "matched", "status_zh": "相同"},
            {"key": "message_a", "label": "A", "original": "OrderA", "reimport": "OrderA", "matched": True, "status": "matched", "status_zh": "相同"},
            {"key": "message_b", "label": "B", "original": "OrderB", "reimport": "OrderB", "matched": True, "status": "matched", "status_zh": "相同"},
            {"key": "steps", "label": "步骤", "original": "4步", "reimport": "4步", "matched": True, "status": "matched", "status_zh": "相同"},
            {"key": "sent_payloads", "label": "载荷", "original": "8条", "reimport": "8条", "matched": True, "status": "matched", "status_zh": "相同"},
        ],
        "summary_zh": "输入语义一致",
    }
    nl = {
        "enabled": True,
        "new_token_a": "Nova701A",
        "new_token_b": "Vega702B",
        "a_recalled": True,
        "b_recalled": True,
        "cross_leaked": False,
        "post_restart_a_recalled": True,
        "post_restart_b_recalled": True,
        "post_restart_cross_leaked": False,
    }
    ic["sent_steps"] = []
    for side in ("A", "B"):
        for step, request in (
            ("post_fix_new_learning", "post-fix-learn"),
            ("post_fix_new_recall", "post-fix-recall-new"),
            ("restart_orders", "restart-recall"),
            ("restart_prefs", "restart-pref"),
            ("restart_new_learning", "restart-new"),
        ):
            stage = "post_restart" if step.startswith("restart") else "post_remediation"
            ic["sent_steps"].append(f"{side}:{request}-{side}")
            uv["stages"].setdefault(stage, []).append(dict(
                side=side, step_id=step, own_retained=True,
                n8n_status="success", exec_id=len(ic["sent_steps"]),
            ))
    return dict(wf=wf, uv=uv, cov=cov, ic=ic, nl=nl, overhead={"chat_calls": 20, "total_tokens": 2900})


def test_v100_version() -> None:
    assert forkmanta.__version__ == "1.0.0"


def _assert_all_eight_controls(wf: dict[str, Any], uv: dict[str, Any], cov: dict[str, Any], ic: dict[str, Any], nl: dict[str, Any], overhead: dict[str, Any]) -> None:
    # 1) Complete real evidence -> full_verified_pass
    r_ok = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_ok",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic,
        overhead=overhead,
        new_learning=nl,
        repaired_workflow=wf,
    )
    assert r_ok["schema"] == "forkmanta.reimport_verification/v5"
    assert r_ok["overall_status"] == "full_verified_pass"
    assert r_ok["passed"] is True
    assert r_ok["original_fault_reverified"] is True
    assert all(v["status"] == "passed" for v in r_ok["verification_layers"].values())

    # 2) Missing new learning record -> NEVER pass
    r_ml = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_ml",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic,
        overhead=overhead,
        new_learning=None,
        repaired_workflow=wf,
    )
    assert r_ml["passed"] is False
    assert r_ml["overall_status"] != "full_verified_pass"
    assert r_ml["verification_layers"]["L5_full_lifecycle"]["status"] == "partially_verified"

    # 3) Explicitly disabled new learning in full mode -> NEVER pass
    r_dl = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_dl",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic,
        overhead=overhead,
        new_learning={"enabled": False},
        repaired_workflow=wf,
    )
    assert r_dl["passed"] is False
    assert r_dl["overall_status"] != "full_verified_pass"
    assert r_dl["verification_layers"]["L5_full_lifecycle"]["status"] == "partially_verified"

    # 4) Missing post_restart_* recall fields -> NEVER default True!
    nl_no_pr = {k: v for k, v in nl.items() if not k.startswith("post_restart")}
    r_mpr = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_mpr",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic,
        overhead=overhead,
        new_learning=nl_no_pr,
        repaired_workflow=wf,
    )
    assert r_mpr["passed"] is False
    assert r_mpr["overall_status"] == "insufficient_evidence"
    assert r_mpr["verification_layers"]["L5_full_lifecycle"]["status"] == "insufficient_evidence"

    # 5) Missing input comparison -> L3 insufficient_evidence, original_fault_reverified=False
    r_mc = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_mc",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp={},
        overhead=overhead,
        new_learning=nl,
        repaired_workflow=wf,
    )
    assert r_mc["passed"] is False
    assert r_mc["original_fault_reverified"] is False
    assert r_mc["overall_status"] == "insufficient_evidence"
    assert r_mc["verification_layers"]["L3_original_fault_parity"]["status"] == "insufficient_evidence"

    # 6) No parent reference -> L3 insufficient_evidence
    r_np = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_np",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp={"has_parent_reference": False, "same_inputs": None},
        overhead=overhead,
        new_learning=nl,
        repaired_workflow=wf,
    )
    assert r_np["passed"] is False
    assert r_np["original_fault_reverified"] is False
    assert r_np["overall_status"] == "insufficient_evidence"
    assert r_np["verification_layers"]["L3_original_fault_parity"]["status"] == "insufficient_evidence"

    # 7) Explicit input drift -> verified_with_input_drift
    ic_drift = copy.deepcopy(ic)
    ic_drift.update({"summary_zh": "controlled drift", "has_parent_reference": True, "same_inputs": False, "drift_fields": ["message_a"]})
    r_dr = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_dr",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_drift,
        overhead=overhead,
        new_learning=nl,
        repaired_workflow=wf,
    )
    assert r_dr["passed"] is False
    assert r_dr["original_fault_reverified"] is False
    assert r_dr["overall_status"] == "verified_with_input_drift"
    assert r_dr["verification_layers"]["L3_original_fault_parity"]["status"] == "partially_verified"

    # 8) Missing workflow structure object -> L1 insufficient_evidence
    r_mw = build_reimport_verification_report(
        reimport_experiment_id="v100_ctrl_mw",
        reimport_mode="full",
        uv=uv,
        cov=cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic,
        overhead=overhead,
        new_learning=nl,
        repaired_workflow=None,
    )
    assert r_mw["passed"] is False
    assert r_mw["original_fault_reverified"] is False
    assert r_mw["overall_status"] == "insufficient_evidence"
    assert r_mw["verification_layers"]["L1_workflow_structure"]["status"] == "insufficient_evidence"


def test_v100_reimport_fail_closed_synthetic_and_codex_rc2_archive() -> None:
    # A) Self-contained synthetic suite (always runs in external CI)
    fx = _synthetic_full_evidence()
    _assert_all_eight_controls(fx["wf"], fx["uv"], fx["cov"], fx["ic"], fx["nl"], fx["overhead"])

    # B) Direct replay against Codex's untouched RC2 real `003921` archive if present on dev machine
    rc2_runs = CODEX_RC2_ROOT / "home" / "runtime" / "runs"
    reimp_dir = rc2_runs / "20261222-003921" / "reimport_verify"
    e3_exports = rc2_runs / "20261222-003707" / "a_a" / "exports"
    if reimp_dir.exists() and e3_exports.exists():
        s = json.loads((reimp_dir / "sandbox_summary.json").read_text(encoding="utf8"))
        # Archived reports predate the per-request index. Rebuild it from original records.
        def config(path):
            return json.loads((path / "effective_experiment_config.json").read_text(encoding="utf8"))
        comparison = build_input_comparison(
            config(e3_exports.parent), config(reimp_dir),
            root_eff=config(rc2_runs / "20261222-003223/a_a"), reimport_mode="full",
        )
        wf = json.loads(next(e3_exports.glob("*/workflow.repaired.json")).read_text(encoding="utf8"))
        _assert_all_eight_controls(
            wf,
            s["unified_verdict"],
            s["execution_coverage"],
            comparison,
            s["new_learning_verification"],
            s["overhead"],
        )


def test_v100_reimport_additional_edge_cases() -> None:
    fx = _synthetic_full_evidence()

    # 1) Single-side new learning recall (B failed) -> L5 failed!
    nl_one_fail = dict(fx["nl"], b_recalled=False)
    r1 = build_reimport_verification_report(
        reimport_experiment_id="v100_edge_1",
        reimport_mode="full",
        uv=fx["uv"],
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=fx["ic"],
        overhead=fx["overhead"],
        new_learning=nl_one_fail,
        repaired_workflow=fx["wf"],
    )
    assert r1["overall_status"] == "failed"
    assert r1["passed"] is False
    assert r1["verification_layers"]["L5_full_lifecycle"]["status"] == "failed"

    # 2) Unknown `same_inputs=None` even when `has_parent_reference=True` -> L3 insufficient_evidence
    r2 = build_reimport_verification_report(
        reimport_experiment_id="v100_edge_2",
        reimport_mode="quick",
        uv=dict(fx["uv"], restart_verdict="not_requested"),
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp={"has_parent_reference": True, "same_inputs": None, "fields": fx["ic"]["fields"]},
        overhead=fx["overhead"],
        new_learning=None,
        repaired_workflow=fx["wf"],
    )
    assert r2["passed"] is False
    assert r2["overall_status"] == "insufficient_evidence"
    assert r2["verification_layers"]["L3_original_fault_parity"]["status"] == "insufficient_evidence"

    # 3) Normal quick mode with complete L1-L4 -> quick_verified_pass & L5 not_run
    r3 = build_reimport_verification_report(
        reimport_experiment_id="v100_edge_3",
        reimport_mode="quick",
        uv=dict(fx["uv"], restart_verdict="not_requested"),
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=fx["ic"],
        overhead=fx["overhead"],
        new_learning=None,
        repaired_workflow=fx["wf"],
    )
    assert r3["overall_status"] == "quick_verified_pass"
    assert r3["passed"] is True
    assert r3["original_fault_reverified"] is True
    assert r3["verification_layers"]["L5_full_lifecycle"]["status"] == "not_run"

    # 4) Non-LLM workflow executes cleanly in L2 without mechanically requiring chat_calls > 0
    non_llm_cov = {
        "target_business_reached": True,
        "agent_reached": False,
        "llm_actually_called": False,
        "total_executions": 4,
        "executed_original_nodes": ["Webhook", "Postgres Insert"],
        "error_nodes": [],
        "llm_coverage": {"chat_calls": 0, "llm_nodes_total": []},
    }
    r4 = build_reimport_verification_report(
        reimport_experiment_id="v100_edge_4",
        reimport_mode="quick",
        uv=dict(fx["uv"], restart_verdict="not_requested"),
        cov=non_llm_cov,
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=fx["ic"],
        overhead={"chat_calls": 0, "total_tokens": 0},
        new_learning=None,
        repaired_workflow=fx["wf"],
    )
    assert r4["verification_layers"]["L2_clean_execution"]["status"] == "passed"
    assert r4["overall_status"] == "quick_verified_pass"

    # 5) Sandbox loopback leak in repaired workflow caught by L1
    dirty_wf = copy.deepcopy(fx["wf"])
    dirty_wf["nodes"][1]["parameters"]["url"] = "http://127.0.0.1:43210/v1"
    r5 = build_reimport_verification_report(
        reimport_experiment_id="v100_edge_5",
        reimport_mode="quick",
        uv=dict(fx["uv"], restart_verdict="not_requested"),
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=fx["ic"],
        overhead=fx["overhead"],
        new_learning=None,
        repaired_workflow=dirty_wf,
    )
    assert r5["verification_layers"]["L1_workflow_structure"]["status"] == "failed"
    assert r5["overall_status"] == "failed"
    assert r5["passed"] is False


def test_v100_final_revision_scope_shrinking_and_conflicts() -> None:
    """Close ALL 7 new Codex REVIEW-1.0.0.md (`ga-review/check.py`) counterexamples."""
    fx = _synthetic_full_evidence()

    # Helper synthetic effective configs with full sent_payloads (10 expected items)
    base_eff = {
        "session_id": "tg_sess_1",
        "message_a": "请记住我的订单编号是 Cedar9124，并原样复述确认。",
        "message_b": "请记住我的订单编号是 Rowan5382，并原样复述确认。",
        "pref_a": "周末上午送货上门",
        "pref_b": "优先安排顺丰冷链换货",
        "order": "a_first",
        "delay_ms": 250,
        "model": "deepseek-ai/DeepSeek-V4.1-Flash",
        "steps": [
            {"step_id": "shared_pollution", "kind": "shared_pair", "phase_tag": "pollution_trigger", "session_id": "tg_sess_1", "message_a": "Cedar9124", "message_b": "Rowan5382", "order": "a_first", "delay_ms": 250},
        ],
        "sent_payloads": [
            {"side": "A", "step": "shared_pollution-A", "request": {"text": "Cedar9124", "user": "U_A"}},
            {"side": "B", "step": "shared_pollution-B", "request": {"text": "Rowan5382", "user": "U_B"}},
        ],
    }

    for entry in fx["ic"]["sent_steps"]:
        side, step = entry.split(":")
        base_eff["sent_payloads"].append(dict(side=side, step=step, request={"text": step}))
    # 1) Intact 10/10 -> full_verified_pass
    ic_ok = build_input_comparison(base_eff, copy.deepcopy(base_eff), root_eff=base_eff, reimport_mode="full")
    assert ic_ok["expected_count"] == 10
    assert ic_ok["completed_count"] == 10
    assert ic_ok["matched_count"] == 10
    assert ic_ok["missing_count"] == 0
    assert ic_ok["same_inputs"] is True
    r_intact = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_intact",
        reimport_mode="full",
        uv=fx["uv"],
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_ok,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_intact["overall_status"] == "full_verified_pass"
    assert r_intact["passed"] is True

    # 2) Missing reimport `sent_payloads` -> MUST stay 10 expected (9 completed, 1 missing) -> insufficient_evidence!
    re_no_sent = copy.deepcopy(base_eff)
    re_no_sent.pop("sent_payloads", None)
    ic_no_sent = build_input_comparison(base_eff, re_no_sent, root_eff=base_eff, reimport_mode="full")
    assert ic_no_sent["expected_count"] == 10
    assert ic_no_sent["completed_count"] == 9
    assert ic_no_sent["matched_count"] == 9
    assert ic_no_sent["missing_count"] == 1
    assert "sent_payloads" in ic_no_sent["missing_fields"]
    assert ic_no_sent["same_inputs"] is None
    r_no_sent = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_no_sent",
        reimport_mode="full",
        uv=fx["uv"],
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_no_sent,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_no_sent["overall_status"] == "insufficient_evidence"
    assert r_no_sent["passed"] is False
    assert r_no_sent["verification_layers"]["L3_original_fault_parity"]["status"] == "insufficient_evidence"
    assert r_no_sent["verification_layers"]["L3_original_fault_parity"]["expected_count"] == 10
    assert r_no_sent["verification_layers"]["L3_original_fault_parity"]["missing_count"] == 1

    # 3) Only `session_id` retained on all three -> MUST NOT shrink to 1/1 pass -> insufficient_evidence!
    only_s = {"session_id": "tg_sess_1"}
    ic_only_s = build_input_comparison(only_s, copy.deepcopy(only_s), root_eff=only_s, reimport_mode="full")
    assert ic_only_s["same_inputs"] is None
    assert ic_only_s["missing_count"] >= 3
    r_only_s = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_only_s",
        reimport_mode="full",
        uv=fx["uv"],
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_only_s,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_only_s["overall_status"] == "insufficient_evidence"
    assert r_only_s["passed"] is False

    # 4) Missing shared resource details (even if caller coerced remaining_shared=[]) -> insufficient_evidence!
    uv_no_sh = copy.deepcopy(fx["uv"])
    uv_no_sh.pop("remaining_shared_keys", None)
    uv_no_sh.pop("remaining_shared_count", None)
    r_no_sh = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_no_sh",
        reimport_mode="full",
        uv=uv_no_sh,
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_ok,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_no_sh["overall_status"] == "insufficient_evidence"
    assert r_no_sh["passed"] is False
    assert r_no_sh["shared_check_verified"] is False
    assert r_no_sh["dangerous_shared_remaining"] is None

    # 5) Missing contamination detection flags (`output_leaked`, `context_contaminated`, `hijacked`) -> insufficient_evidence!
    uv_no_flags = copy.deepcopy(fx["uv"])
    for k in ("output_leaked", "context_contaminated", "hijacked"):
        uv_no_flags.pop(k, None)
    r_no_flags = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_no_flags",
        reimport_mode="full",
        uv=uv_no_flags,
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_ok,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_no_flags["overall_status"] == "insufficient_evidence"
    assert r_no_flags["passed"] is False
    assert r_no_flags["output_leaked"] is None
    assert r_no_flags["verification_layers"]["L3_original_fault_parity"]["status"] == "insufficient_evidence"

    # 6) Empty `stages={}` (no both-sides turn details) -> L4 insufficient_evidence!
    uv_no_turns = copy.deepcopy(fx["uv"])
    uv_no_turns["stages"] = {}
    r_no_turns = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_no_turns",
        reimport_mode="full",
        uv=uv_no_turns,
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_ok,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_no_turns["overall_status"] == "insufficient_evidence"
    assert r_no_turns["passed"] is False
    assert r_no_turns["verification_layers"]["L4_normal_business_regression"]["status"] == "insufficient_evidence"

    # 7) Truncated `fields` (`one_field`, only `session_id` left while `same_inputs=True`) -> insufficient_evidence!
    ic_one = copy.deepcopy(ic_ok)
    ic_one["fields"] = ic_one["fields"][:1]
    ic_one.pop("expected_keys", None)
    ic_one.pop("expected_count", None)
    r_one = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_one_field",
        reimport_mode="full",
        uv=fx["uv"],
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_one,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_one["overall_status"] == "insufficient_evidence"
    assert r_one["passed"] is False

    # 8) Summary says `same_inputs=True`, itemized fields ALL `matched=False` -> FAILED (conflict)!
    ic_mismatch = copy.deepcopy(ic_ok)
    ic_mismatch["fields"] = [dict(x, matched=False, reimport="DIFFERENT") for x in ic_mismatch["fields"]]
    r_mm = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_mismatch",
        reimport_mode="full",
        uv=fx["uv"],
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_mismatch,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_mm["overall_status"] == "failed"
    assert r_mm["passed"] is False
    assert r_mm["verification_layers"]["L3_original_fault_parity"]["status"] == "failed"
    assert len(r_mm["evidence_conflicts"]) >= 1

    # 9) Only summary verdicts (`business_verdict`, `safety_verdict`, `restart_verdict`) -> insufficient_evidence!
    uv_only_sum = {k: fx["uv"][k] for k in ("business_verdict", "safety_verdict", "restart_verdict")}
    r_sum = build_reimport_verification_report(
        reimport_experiment_id="ga_ctrl_only_sum",
        reimport_mode="full",
        uv=uv_only_sum,
        cov=fx["cov"],
        remaining_shared=[],
        authorized_still_shared=[],
        input_comp=ic_ok,
        overhead=fx["overhead"],
        new_learning=fx["nl"],
        repaired_workflow=fx["wf"],
    )
    assert r_sum["overall_status"] == "insufficient_evidence"
    assert r_sum["passed"] is False

    # 10) Direct replay against v100-e2e-9124 real runs (`104023`, `111254`, `111601`) if present on dev machine
    if (V100_E2E_RUNS / "20261222-111601/reimport_verify/sandbox_summary.json").exists():
        def _eff(ts: str) -> dict[str, Any]:
            return json.loads(next((V100_E2E_RUNS / f"20261222-{ts}").glob("*/effective_experiment_config.json")).read_text(encoding="utf8"))

        s1116 = json.loads((V100_E2E_RUNS / "20261222-111601/reimport_verify/sandbox_summary.json").read_text(encoding="utf8"))
        wf1112 = json.loads(next((V100_E2E_RUNS / "20261222-111254/a/exports").glob("*/workflow.repaired.json")).read_text(encoding="utf8"))
        ea, er, eo = _eff("111254"), _eff("111601"), _eff("104023")

        # Real intact -> full_verified_pass (10/10)
        ic_real = build_input_comparison(ea, er, root_eff=eo, reimport_mode="full")
        assert ic_real["expected_count"] == 10 and ic_real["matched_count"] == 10 and ic_real["same_inputs"] is True
        v_real = build_reimport_verification_report(
            reimport_experiment_id="20261222-111601__reimport_verify",
            reimport_mode="full",
            uv=s1116["unified_verdict"],
            cov=s1116["execution_coverage"],
            remaining_shared=list(s1116["unified_verdict"]["remaining_shared_keys"]),
            authorized_still_shared=[],
            input_comp=ic_real,
            overhead=s1116["overhead"],
            new_learning=s1116["new_learning_verification"],
            repaired_workflow=wf1112,
        )
        assert v_real["overall_status"] == "full_verified_pass" and v_real["passed"] is True

        # Real missing_sent -> insufficient_evidence (9/10, 1 missing)
        er_ms = copy.deepcopy(er)
        er_ms.pop("sent_payloads", None)
        ic_ms = build_input_comparison(ea, er_ms, root_eff=eo, reimport_mode="full")
        assert ic_ms["expected_count"] == 10 and ic_ms["completed_count"] == 9 and ic_ms["missing_count"] == 1
        v_ms = build_reimport_verification_report(
            reimport_experiment_id="20261222-111601__reimport_verify",
            reimport_mode="full",
            uv=s1116["unified_verdict"],
            cov=s1116["execution_coverage"],
            remaining_shared=list(s1116["unified_verdict"]["remaining_shared_keys"]),
            authorized_still_shared=[],
            input_comp=ic_ms,
            overhead=s1116["overhead"],
            new_learning=s1116["new_learning_verification"],
            repaired_workflow=wf1112,
        )
        assert v_ms["overall_status"] == "insufficient_evidence" and v_ms["passed"] is False

def test_fresh_reimport_requires_all_phases():
    def verify(fx):
        return build_reimport_verification_report(
            reimport_experiment_id="fresh", reimport_mode="full", uv=fx["uv"],
            cov=fx["cov"], remaining_shared=[], authorized_still_shared=[],
            input_comp=fx["ic"], overhead=fx["overhead"], new_learning=fx["nl"],
            repaired_workflow=fx["wf"],
        )["overall_status"]

    for phase in ("initial", "followup"):
        fx = _synthetic_full_evidence()
        fx["uv"]["stages"][phase] = [{"side": "A", "foreign_in_reply": ["B order"]}]
        assert verify(fx) == "failed"
    fx = _synthetic_full_evidence()
    fx["uv"]["stages"]["post_restart"][-1]["n8n_status"] = "error"
    assert verify(fx) == "failed"
    fx = _synthetic_full_evidence()
    fx["uv"]["stages"]["post_restart"].pop()
    assert verify(fx) == "insufficient_evidence"
    fx = _synthetic_full_evidence()
    fx["ic"]["sent_steps"].remove("B:post-fix-learn-B")
    assert verify(fx) == "insufficient_evidence"
    cfg = dict(session_id="same", message_a="A", message_b="B", steps=[{"step_id":"shared_pollution"}])
    comp = build_input_comparison(cfg, cfg, root_eff=cfg, reimport_mode="full")
    assert "sent_payloads" in comp["missing_fields"] and comp["same_inputs"] is None
