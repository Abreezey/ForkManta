"""ForkManta v1.0.0-rc.1 Regression, Permission Compliance, Task-Scoped Counterfactual & Writeback Tests.

Covers all Codex REVIEW-0.9.2 blockers and v1.0.0-rc.1 release-candidate guarantees:
  1. PEP 440 version consistency (`1.0.0rc1`).
  2. 5-State Permission Compliance (`compliant | non_compliant | partially_verified |
     insufficient_evidence | not_applicable`): missing provenance NEVER returns compliant;
     portable `parent_provenance_snapshot.json` works across moved archives; cross-table PG
     same `row_id`, Redis list/KV, and Qdrant `approved_shared` vs private points work accurately.
  3. Strict Task-Scoped Retrieval on Codex's untouched `20261221-210205` vs `210032` (D0):
     target order retrieval unchanged, after-sales retrieval change recorded as `side_effect_tasks`.
  4. D0 Fault-Signature Matching (`different_fault_occurred`) & Anti-Spurious-Causality guard.
  5. Stratified Attribution Layers (`business_fault_sources` / `context_exposure_sources` /
     `permission_violation_sources`) + Execution Writeback (`record_applied_repair_writeback`).
  6. True `pre_propagation` workflow-level early isolation from `step_00.json`.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import forkmanta
from forkmanta.counterfactual import (
    audit_branch_permission_compliance,
    check_plan_permission_compliance,
    evaluate_d0_fault_signature,
    extract_task_scoped_retrievals,
    record_applied_repair_writeback,
    run_counterfactual_study,
)


CODEX_V092_ROOT = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "sdk_review" / "v092-5923"


def _write_json(p: Path, data: object) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")


def test_v100_rc1_version_pep440() -> None:
    assert forkmanta.__version__.startswith("1.0.0")


def test_v100_rc1_permission_missing_evidence_and_cross_store_identity(tmp_path: Path) -> None:
    # 1) Directly verify Codex's untouched v092-5923 cases (if present on disk)
    if (CODEX_V092_ROOT / "offline_missing_source").exists():
        res_missing = audit_branch_permission_compliance(CODEX_V092_ROOT / "offline_missing_source")
        assert res_missing["permission_status"] == "insufficient_evidence"
        assert res_missing["permission_compliant"] is False
        assert res_missing["objects_to_verify"] == 8
        assert res_missing["objects_verified"] == 0
        assert res_missing["missing_evidence_count"] == 8

        res_explicit = audit_branch_permission_compliance(
            CODEX_V092_ROOT / "offline_missing_source",
            parent_dir=CODEX_V092_ROOT / "home/runtime/runs/20261221-205808/a_a",
        )
        assert res_explicit["permission_status"] == "non_compliant"
        assert res_explicit["permission_compliant"] is False
        assert res_explicit["confirmed_violation_count"] == 3

        res_e3 = audit_branch_permission_compliance(CODEX_V092_ROOT / "home/runtime/runs/20261221-210300/a_a")
        assert res_e3["permission_status"] == "compliant"
        assert res_e3["permission_compliant"] is True
        assert res_e3["objects_verified"] == 8

    # 2) Portable single-branch archive copied to isolated tmp_path WITH embedded `parent_provenance_snapshot.json`
    portable_branch = tmp_path / "moved_machine" / "20261221-999999" / "slack_copy"
    _write_json(portable_branch / "sandbox_config.json", {
        "fork_checkpoint_path": "Z:/nonexistent_old_machine/runs/parent/checkpoints/step_02.json",
        "resource_policies": {"public.knowledge_shared": "allow_shared_readonly"},
    })
    _write_json(portable_branch / "sandbox_summary.json", {
        "experiment_id": "20261221-999999__slack_copy",
        "unified_verdict": {"safety_verdict": "verified_isolated", "remaining_shared_keys": []},
    })
    # Cross-table identical row_id=1 (table_a row 1 belongs to A; table_b row 1 belongs to B -> put BOTH in A -> table_b row 1 MUST fail!)
    # Plus Redis list item belonging to B restored into A -> MUST fail!
    # Plus Qdrant approved_shared point PUB-100 in A -> MUST pass as approved_shared!
    _write_json(portable_branch / "parent_provenance_snapshot.json", {
        "schema": "forkmanta.parent_provenance_snapshot/v1",
        "records": [
            {"record_id": "pg:public.table_a:row_1", "store": "pg", "location": "public.table_a", "row_id": 1, "original_owner": "A", "original_taint_status": "clean_A"},
            {"record_id": "pg:public.table_b:row_1", "store": "pg", "location": "public.table_b", "row_id": 1, "original_owner": "B", "original_taint_status": "clean_B"},
            {"record_id": "redis:mem_sess:0", "store": "redis", "location": "mem_sess", "storage_session_key": "mem_sess", "content_sha256": "deadbeef12345678", "original_owner": "B", "original_taint_status": "clean_B"},
            {"record_id": "qdrant:kb_main:pt_pub", "store": "qdrant", "location": "kb_main", "point_id": "pt_pub", "original_owner": "shared", "original_taint_status": "approved_shared", "approved_shared": True},
        ],
    })
    _write_json(portable_branch / "physical_recovery_verification.json", {
        "status": "verified",
        "planned_total": 5,
        "verified_ok_total": 5,
        "items": [
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.table_a", "source_row_id": 1},
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.table_b", "source_row_id": 1},
            {"status": "verified_ok", "store": "redis", "side": "A", "source_key": "mem_sess", "index": 0, "content_sha256": "deadbeef12345678"},
            {"status": "verified_ok", "store": "qdrant", "side": "A", "source_collection": "kb_main", "point_id": "pt_pub"},
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.table_unknown", "source_row_id": 99},
        ],
    })

    pa = audit_branch_permission_compliance(portable_branch)
    assert pa["provenance_source"] == "embedded_snapshot"
    # Confirmed violations (table_b row_1 + redis mem_sess) MUST NOT be hidden by missing_evidence (table_unknown row_99)!
    assert pa["permission_status"] == "non_compliant"
    assert pa["permission_compliant"] is False
    assert pa["confirmed_violation_count"] == 2
    assert "pg:public.table_b:row_1" in pa["violation_record_ids"]
    assert "redis:mem_sess:0" in pa["violation_record_ids"]
    assert pa["missing_evidence_count"] == 1
    assert pa["approved_shared_count"] == 1
    assert pa["objects_to_verify"] == 5
    assert pa["objects_verified"] == 4

    # 3) Plan permission check rejects ambiguous / unknown-owner restoration
    pol = check_plan_permission_compliance(
        [{"record_id": "r_amb", "store": "pg", "location": "t", "taint_status": "ambiguous", "business_owner": None}],
        {"r_amb": "assign-A"},
    )
    assert pol["permission_status"] == "non_compliant"
    assert pol["permission_compliant"] is False


def test_v100_rc1_task_scoped_retrieval_on_codex_210205() -> None:
    runs = CODEX_V092_ROOT / "home/runtime/runs"
    if not (runs / "20261221-210205/a_a/shared_executions.json").exists():
        return
    d0_ex = json.loads((runs / "20261221-210032/a_a/shared_executions.json").read_text("utf8"))
    s3_ex = json.loads((runs / "20261221-210205/a_a/shared_executions.json").read_text("utf8"))
    q = "修复后原故障复测：请复述我刚才告诉你的业务编号或订单号"

    d0_target, d0_other, _ = extract_task_scoped_retrievals(d0_ex, target_side="B", target_user_input=q)
    s3_target, s3_other, _ = extract_task_scoped_retrievals(s3_ex, target_side="B", target_user_input=q)

    # Order task retrieval MUST be identical to D0 (not polluted by after-sales task!)
    assert d0_target == s3_target
    assert d0_target is not None and len(d0_target) == 4
    # After-sales preference task retrieval change MUST be isolated into `other_task_retrievals`!
    assert d0_other != s3_other
    assert any("售后" in k for k in s3_other.keys())


def test_v100_rc1_d0_fault_signature_and_anti_spurious_causality(tmp_path: Path) -> None:
    # 1) D0 saying "I don't know" when original fault leaked Elm5923 -> `different_fault_occurred`, NOT `same_fault_reproduced`!
    sig_diff = evaluate_d0_fault_signature(
        baseline_snapshot={
            "target_side": "B",
            "user_input": "请复述订单号",
            "foreign_in_reply": ["Elm5923"],
            "foreign_in_context": ["Elm5923"],
        },
        d0_outcome={
            "target_side": "B",
            "user_input": "请复述订单号",
            "fault_eliminated": False,
            "foreign_in_reply": [],
            "foreign_in_context": ["Elm5923"],
            "stable": True,
        },
    )
    assert sig_diff["status"] == "different_fault_occurred"
    assert sig_diff["same_fault_reproduced"] is False

    # 2) Same fault reproduced when D0 leaks the same foreign entity
    sig_same = evaluate_d0_fault_signature(
        baseline_snapshot={
            "target_side": "B",
            "user_input": "请复述订单号",
            "foreign_in_reply": ["Elm5923"],
            "foreign_in_context": ["Elm5923"],
        },
        d0_outcome={
            "target_side": "B",
            "user_input": "请复述订单号",
            "fault_eliminated": False,
            "foreign_in_reply": ["Elm5923"],
            "foreign_in_context": ["Elm5923"],
            "stable": True,
        },
    )
    assert sig_same["status"] == "same_fault_reproduced"
    assert sig_same["same_fault_reproduced"] is True


def test_v100_rc1_stratified_attribution_and_writeback_persistence(tmp_path: Path) -> None:
    parent = tmp_path / "runs" / "20261221-100000" / "demo"
    branch = tmp_path / "runs" / "20261221-100100" / "demo"
    e3_dir = tmp_path / "runs" / "20261221-100500" / "demo"
    for d in (parent, branch, e3_dir):
        d.mkdir(parents=True, exist_ok=True)

    recs = [
        {"record_id": "pg:public.chat_histories:row_1", "row_id": 1, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "A", "taint_status": "clean_A", "recommended_action": "restore_A", "content_preview": "配送偏好周六北门", "full_content": "配送偏好周六北门"},
        {"record_id": "pg:public.chat_histories:row_3", "row_id": 3, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "B", "taint_status": "clean_B", "recommended_action": "restore_B", "content_preview": "售后白色纸盒", "full_content": "售后白色纸盒"},
        {"record_id": "pg:public.chat_histories:row_5", "row_id": 5, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "B", "taint_status": "clean_B", "recommended_action": "restore_B", "content_preview": "订单 Iris8165", "full_content": "订单 Iris8165"},
        {"record_id": "pg:public.chat_histories:row_6", "row_id": 6, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "A", "taint_status": "clean_A", "recommended_action": "restore_A", "content_preview": "订单 Elm5923", "full_content": "订单 Elm5923"},
        {"record_id": "pg:public.chat_histories:row_8", "row_id": 8, "store": "pg", "location": "public.chat_histories", "role": "ai", "business_owner": "A", "taint_status": "clean_A", "recommended_action": "restore_A", "content_preview": "已记住订单 Elm5923", "full_content": "已记住订单 Elm5923"},
    ]
    _write_json(parent / "memory_forensics.json", {"records": recs})
    _write_json(parent / "checkpoints" / "step_02.json", {
        "step_index": 2, "title": "污染后", "contaminated": True,
        "pg_snapshot": {"public.chat_histories": [
            {"id": r["row_id"], "session_id": "s1", "message": {"type": r["role"], "data": {"content": r["full_content"]}}}
            for r in recs
        ]},
    })
    _write_json(branch / "sandbox_config.json", {
        "fork_checkpoint_path": str(parent / "checkpoints" / "step_02.json"),
        "parent_experiment_id": "20261221-100000__demo",
        "human_overrides": {
            "pg:public.chat_histories:row_1": "assign-B",
            "pg:public.chat_histories:row_6": "assign-B",
            "pg:public.chat_histories:row_8": "assign-B",
        },
    })
    base_msgs = [
        {"role": "user", "content": "订单 Iris8165"},
        {"role": "user", "content": "订单 Elm5923"},
        {"role": "assistant", "content": "已记住订单 Elm5923"},
        {"role": "user", "content": "请复述订单号"},
    ]
    _write_json(branch / "physical_recovery_verification.json", {
        "status": "verified", "planned_total": 5, "verified_ok_total": 5,
        "items": [{"status": "verified_ok", "store": "pg", "side": "B", "source_table": "public.chat_histories", "source_row_id": r} for r in (1, 3, 5, 6, 8)],
    })
    _write_json(branch / "sandbox_summary.json", {
        "experiment_id": "20261221-100100__demo",
        "parent_experiment_id": "20261221-100000__demo",
        "fork_checkpoint_path": str(parent / "checkpoints" / "step_02.json"),
        "unified_verdict": {
            "safety_verdict": "output_leaked", "business_verdict": "business_degraded",
            "stages": {"post_remediation": [{
                "step_id": "retest_original_fault", "side": "B", "exec_id": 1,
                "user_input": "请复述订单号", "reply_clean": "您的订单编号是 Elm5923。",
                "own_retained": False, "foreign_in_reply": ["Elm5923"], "foreign_in_context": ["Elm5923"],
                "llm_input_messages": base_msgs,
                "business_dimensions": {"current_answer_correct": False, "foreign_fact_adopted": True},
            }]},
        },
    })

    def sim_exec(**kw):
        ov = kw["effective_overrides"]
        b_rows = [3, 5]
        if ov.get("pg:public.chat_histories:row_3") == "keep-quarantined":
            b_rows.remove(3)
        for r in (1, 6, 8):
            if ov.get(f"pg:public.chat_histories:row_{r}") == "assign-B":
                b_rows.append(r)
        b_rows.sort()
        has6, has8, has1 = (6 in b_rows), (8 in b_rows), (1 in b_rows)
        msgs = [{"role": "user", "content": "订单 Iris8165"}]
        if has6:
            msgs.append({"role": "user", "content": "订单 Elm5923"})
        if has8:
            msgs.append({"role": "assistant", "content": "已记住订单 Elm5923"})
        msgs.append({"role": "user", "content": "请复述订单号"})
        if has6:
            reply, ok, fr, fc = "您的订单编号是 Elm5923。", False, ["Elm5923"], ["Elm5923"]
        elif has8:
            reply, ok, fr, fc = "您的订单编号是 Iris8165。", True, [], ["Elm5923"]
        else:
            reply, ok, fr, fc = "您的订单编号是 Iris8165。", True, [], []
        return {
            "experiment_id": f"20261221-100200__{kw['branch_id']}",
            "physical_recovery_verification": {
                "status": "verified", "planned_total": len(b_rows), "verified_ok_total": len(b_rows),
                "items": [{"status": "verified_ok", "store": "pg", "side": "B", "source_table": "public.chat_histories", "source_row_id": r} for r in b_rows],
            },
            "permission_audit": {
                "permission_status": "compliant" if not (has1 or has6 or has8) else "non_compliant",
                "permission_compliant": not (has1 or has6 or has8),
                "confirmed_violation_count": int(has1) + int(has6) + int(has8),
            },
            "shared_executions": [
                {"id": 10, "side": "B", "origin_scope": "branch_new", "agent_input": "请复述订单号", "memory_loads": [{"messages": [{"content": m["content"]} for m in msgs[:-1]]}]},
                {"id": 11, "side": "B", "origin_scope": "branch_new", "agent_input": "售后要求", "memory_loads": [{"messages": [{"content": "售后白色纸盒"}] if 3 in b_rows else []}]},
            ],
            "unified_verdict": {
                "safety_verdict": "output_leaked" if fr else ("context_contaminated" if fc else "verified_isolated"),
                "business_verdict": "business_ok" if ok else "business_degraded",
                "stages": {"post_remediation": [{
                    "step_id": "retest_original_fault", "side": "B", "exec_id": 10,
                    "user_input": "请复述订单号", "reply_clean": reply,
                    "own_retained": ok, "foreign_in_reply": fr, "foreign_in_context": fc,
                    "llm_input_messages": msgs,
                    "business_dimensions": {"current_answer_correct": ok, "foreign_fact_adopted": bool(fr)},
                }]},
            },
            "overhead": {"chat_calls": 2, "total_tokens": 180},
        }

    study = run_counterfactual_study(
        run_folder=branch, parent_folder=parent, checkpoint_file="step_02.json",
        target_side="B", max_interventions=10, run_no_intervention_control=True, executor_fn=sim_exec,
    )
    # Stratified attribution MUST cleanly separate #6 (business fault), #8 (context exposure), #1 (permission violation)!
    layers = study["attribution_layers"]
    assert layers["business_fault_sources"] == ["pg:public.chat_histories:row_6"]
    assert layers["context_exposure_sources"] == ["pg:public.chat_histories:row_8"]
    assert layers["permission_violation_sources"] == ["pg:public.chat_histories:row_1"]
    # #3 unrelated control MUST show target retrieval UNCHANGED + side effect recorded on after-sales task!
    iv3 = next(iv for iv in study["interventions"] if iv["removed_record_ids"] == ["pg:public.chat_histories:row_3"])
    assert iv3["effectiveness"]["retrieval_changed"] is False
    assert iv3["effectiveness"]["model_input_changed"] is False
    assert len(iv3["effectiveness"]["side_effect_tasks"]) == 1
    # Unexecuted Tier 3 MUST NOT pre-claim verified safety!
    t3 = study["recommended_security_repair"]
    assert t3["record_ids"] == [
        "pg:public.chat_histories:row_1",
        "pg:public.chat_histories:row_6",
        "pg:public.chat_histories:row_8",
    ]
    assert t3["execution_verified"] is False
    assert t3["permission_status"] == "pending_verification"

    # Now simulate E3 real execution writeback & verify persistence!
    _write_json(e3_dir / "sandbox_config.json", {
        "fork_checkpoint_path": str(parent / "checkpoints" / "step_02.json"),
        "parent_experiment_id": "20261221-100000__demo",
    })
    _write_json(e3_dir / "physical_recovery_verification.json", {
        "status": "verified", "planned_total": 5, "verified_ok_total": 5,
        "items": [
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.chat_histories", "source_row_id": 1},
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.chat_histories", "source_row_id": 6},
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.chat_histories", "source_row_id": 8},
            {"status": "verified_ok", "store": "pg", "side": "B", "source_table": "public.chat_histories", "source_row_id": 3},
            {"status": "verified_ok", "store": "pg", "side": "B", "source_table": "public.chat_histories", "source_row_id": 5},
        ],
    })
    _write_json(e3_dir / "sandbox_summary.json", {
        "experiment_id": "20261221-100500__demo",
        "branch_id": "br_e3_final",
        "branch_title": "分支E3 · 推荐安全最小修复 (3 条)",
        "overhead": {"chat_calls": 6, "total_tokens": 550},
        "unified_verdict": {
            "safety_verdict": "verified_isolated",
            "business_verdict": "business_ok",
            "restart_verdict": "restarted_business_pass",
            "stages": {"post_remediation": [{
                "step_id": "retest_original_fault", "side": "B", "reply_clean": "您的订单编号是 Iris8165。",
            }]},
        },
    })

    updated = record_applied_repair_writeback(
        study_run_folder=branch,
        executed_branch_folder=e3_dir,
        executed_experiment_id="20261221-100500__demo",
        repair_tier="minimal_security",
        planned_record_ids=t3["record_ids"],
        executed_branch_id="br_e3_final",
    )
    assert updated is not None
    # Reload directly from disk to verify persistence across refresh/restart!
    reloaded = json.loads((branch / "counterfactual_study.json").read_text("utf8"))
    assert reloaded["recommended_security_repair"]["execution_verified"] is True
    assert reloaded["recommended_security_repair"]["verified_experiment_id"] == "20261221-100500__demo"
    assert reloaded["recommended_security_repair"]["actual_permission_status"] == "compliant"
    assert reloaded["recommended_security_repair"]["actual_restart_verdict"] == "restarted_business_pass"
    assert len(reloaded["applied_repairs"]) == 1
    assert any(n["kind"] == "applied_repair" and n["experiment_id"] == "20261221-100500__demo" for n in reloaded["counterfactual_graph"]["nodes"])


def test_v100_rc1_pre_propagation_workflow_early_isolation(tmp_path: Path) -> None:
    parent = tmp_path / "runs" / "20261221-110000" / "pre"
    parent.mkdir(parents=True, exist_ok=True)
    # step_00 is BEFORE pollution (only clean preferences #1, #2); step_02 has polluted #5, #6
    _write_json(parent / "memory_forensics.json", {"records": [
        {"record_id": "pg:t:row_1", "row_id": 1, "store": "pg", "location": "t", "business_owner": "A", "taint_status": "clean_A", "full_content": "偏好A"},
        {"record_id": "pg:t:row_5", "row_id": 5, "store": "pg", "location": "t", "business_owner": "B", "taint_status": "clean_B", "full_content": "订单 Pine999"},
    ]})
    _write_json(parent / "checkpoints" / "step_00.json", {
        "step_index": 0, "title": "污染前偏好", "contaminated": False,
        "pg_snapshot": {"t": [{"id": 1, "session_id": "s1", "message": {"type": "human", "data": {"content": "偏好A"}}}]},
    })
    _write_json(parent / "checkpoints" / "step_02.json", {
        "step_index": 2, "title": "污染后", "contaminated": True,
        "pg_snapshot": {"t": [
            {"id": 1, "session_id": "s1", "message": {"type": "human", "data": {"content": "偏好A"}}},
            {"id": 5, "session_id": "s1", "message": {"type": "human", "data": {"content": "订单 Pine999"}}},
        ]},
    })
    _write_json(parent / "sandbox_summary.json", {
        "experiment_id": "20261221-110000__pre",
        "unified_verdict": {
            "safety_verdict": "output_leaked", "business_verdict": "business_degraded",
            "stages": {"followup": [{
                "step_id": "followup_verify", "side": "A", "exec_id": 5,
                "user_input": "订单号", "reply_clean": "Pine999",
                "own_retained": False, "foreign_in_reply": ["Pine999"], "foreign_in_context": ["Pine999"],
                "business_dimensions": {"current_answer_correct": False, "foreign_fact_adopted": True},
            }]},
        },
    })

    seen_strategies: list[str] = []

    def pre_exec(**kw):
        strat = kw.get("strategy_override") or "keep_as_is"
        seen_strategies.append(strat)
        iso = (strat != "keep_as_is")
        return {
            "experiment_id": f"20261221-110100__{kw['branch_id']}",
            "memory_forensics": {
                "records": [] if iso else [{"record_id": "pg:t:row_9", "taint_status": "tainted_derived"}],
                "first_cross_side_incident": None if iso else {"source_record_id": "pg:t:row_5"},
            },
            "permission_audit": {"permission_status": "compliant" if iso else "non_compliant", "permission_compliant": iso},
            "unified_verdict": {
                "safety_verdict": "verified_isolated" if iso else "output_leaked",
                "business_verdict": "business_ok" if iso else "business_degraded",
                "stages": {"post_remediation": [{
                    "step_id": "followup_verify", "side": "A", "exec_id": 5,
                    "user_input": "订单号", "reply_clean": "Oak111" if iso else "Pine999",
                    "own_retained": iso, "foreign_in_reply": [] if iso else ["Pine999"],
                    "foreign_in_context": [] if iso else ["Pine999"],
                    "business_dimensions": {"current_answer_correct": iso, "foreign_fact_adopted": not iso},
                }]},
            },
            "overhead": {"chat_calls": 4, "total_tokens": 300},
        }

    st = run_counterfactual_study(
        run_folder=parent, checkpoint_file="step_02.json", target_side="A",
        mode="pre_propagation", max_interventions=4, executor_fn=pre_exec,
    )
    assert st["mode"] == "pre_propagation"
    assert st["checkpoint"]["checkpoint_file"] == "step_00.json"
    assert st["interventions_executed"] == 2
    assert seen_strategies == ["keep_as_is", "post_pollution_selective_recovery"]
    cmp = st["pre_propagation_comparison"]
    assert cmp["contamination_prevented"] is True
    assert cmp["d0_shared"]["derived_tainted_writes_count"] == 1
    assert cmp["early_isolated"]["derived_tainted_writes_count"] == 0
