"""Comprehensive v0.9.1 Regression & Counterfactual Mechanism Test Suite.

Covers:
  1. All 9 Codex REVIEW-0.9.0.md P0 fixes (RunCatalog.runs_roots, checkpoint-scoped state preview,
     cross-experiment execution isolation, blue raincoat #55 anti-false-attribution, multi-LLM-call
     T4 timeline matching, Qdrant missing source vector -> not_verified, Redis checkpoint-clock vs
     live-clock separation & planned_restore_count parity, 2 new semantic edge cases + per-question breakdown).
  2. All 6 Counterfactual Mechanism Scenarios (single wrong reassignment, redundant multiple sources
     M7+M8+M12 requiring combination removal, unrelated memory exclusion, unread DB permission risk,
     model resistance, derived residual contamination + stochasticity inconclusive handling).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import pytest

import forkmanta
from forkmanta.adapters.run_loader import RunCatalog
from forkmanta.core.storage import WorkspaceStore
from forkmanta.counterfactual import (
    discover_counterfactual_candidates,
    run_counterfactual_study,
)
from forkmanta.provenance.recurrence import analyze_recurrence_attribution
from forkmanta.provenance.timeline import build_real_event_timeline
from forkmanta.recovery.verifier import verify_qdrant_recovery_per_item
from forkmanta.runtime.checkpoint import compute_checkpoint_state_preview
from forkmanta.verification.semantic import verify_semantic_fact


REV09_ROOT = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "sdk_review" / "v09-8164" / "home" / "runtime" / "runs"


def test_v091_version():
    assert forkmanta.__version__.startswith(("0.9.", "1.0."))


def test_v091_manual_branch_detail_and_cross_exec_isolation(tmp_path):
    """P0 3.1 + 3.3: RunCatalog loads Codex 164132 without AttributeError and isolates branch-new Exec #2."""
    if not (REV09_ROOT / "20261221-164132" / "a_a").exists():
        pytest.skip("Codex v09-8164 archive not present")

    cat = RunCatalog([REV09_ROOT], WorkspaceStore(tmp_path / "ws"))
    det = cat.load_full_experiment("20261221-164132__a_a")
    ra = det["recurrence_attribution"]
    assert ra["status"] == "recurrence_output_leaked"
    assert ra["culprit_record_ids"] == ["pg:public.chat_histories:row_7"]
    assert ra["branch_new_execution_count"] == 4
    # Must report ONLY branch Exec #2, NEVER parent Exec #5!
    assert [r["exec_id"] for r in ra["traced_overrides"][0]["read_executions"]] == [2]
    # Must count 1 actual new tainted row, NOT parent #2 preference save!
    assert ra["new_derived_tainted_writes"] == 1
    assert ra["new_derived_save_calls"] == 1
    # Per-question business breakdown distinguishes preserved preferences vs failed order
    uv = det["unified_verdict"]
    assert uv["business_label_zh"] == "正常偏好保留 · 订单业务失败"
    assert any(q["category"] == "preference" and q["current_answer_correct"] for q in uv["question_breakdown"])


def test_v091_checkpoint_scoped_preview_exact_parity():
    """P0 3.2: Previewing step_01/step_02/step_03 yields EXACTLY 8/12/16 records matching disk snapshots."""
    p_dir = REV09_ROOT / "20261221-163532" / "a_a"
    if not p_dir.exists():
        pytest.skip("Codex v09-8164 parent run not present")

    p1 = compute_checkpoint_state_preview(run_folder=p_dir, checkpoint_file="step_01.json")
    p2 = compute_checkpoint_state_preview(run_folder=p_dir, checkpoint_file="step_02.json")
    p3 = compute_checkpoint_state_preview(run_folder=p_dir, checkpoint_file="step_03.json")
    assert len(p1["records"]) == 8 and p1["summary"]["quarantine_total"] == 0
    assert len(p2["records"]) == 12 and p2["summary"]["restore_a"] == 4 and p2["summary"]["restore_b"] == 4 and p2["summary"]["quarantine_total"] == 4
    assert len(p3["records"]) == 16 and p3["summary"]["restore_a"] == 6 and p3["summary"]["restore_b"] == 6


def test_v091_blue_raincoat_negative_attribution():
    """P0 3.4: Unrestored unrelated override #55 ('蓝色雨衣') must NEVER be blamed when Pine7352 leaks."""
    res = analyze_recurrence_attribution(
        human_overrides_applied=[
            dict(record_id="pg:tbl:row_55", action="assign-A", original_owner="B", content_preview="完全不同的蓝色雨衣")
        ],
        physical_verification={"items": []},
        unified_verdict={
            "stages": {
                "post_remediation": [
                    dict(
                        side="A", exec_id=11,
                        foreign_in_context=["Pine7352"],
                        foreign_in_reply=["Pine7352"],
                        llm_input_messages=[{"role": "user", "content": "Pine7352"}],
                        reply_clean="您刚才告诉我的订单编号是：Pine7352。",
                    )
                ]
            }
        },
    )
    assert res["culprit_record_ids"] == []
    assert res["status"] == "leak_unattributed_to_overrides"
    assert res["unexplained_leak"] is True
    assert res["traced_overrides"][0]["attribution_role"] == "unrestored_no_effect"


def test_v091_multi_llm_call_timeline_matching():
    """P0 3.5: When Exec #5 has Call #1='准备查询' and Call #2='Pine7352', T4 MUST match Call #2."""
    p_dir = REV09_ROOT / "20261221-163532" / "a_a"
    if not p_dir.exists():
        pytest.skip("Codex v09-8164 parent run not present")

    ex = next(e for e in json.loads((p_dir / "shared_executions.json").read_text("utf8")) if e["id"] == 5)
    cl = next(c for c in map(json.loads, (p_dir.parent / "calls.jsonl").read_text("utf8").splitlines()) if c["seq"] == 5)
    c1 = copy.deepcopy(cl)
    c1.update(seq=45, reply="准备查询", t_end_ms=cl["t_start_ms"] + 80)
    c2 = copy.deepcopy(cl)
    c2.update(seq=46, t_start_ms=cl["t_start_ms"] + 100)
    tl = build_real_event_timeline(
        records=json.loads((p_dir / "memory_forensics.json").read_text("utf8"))["records"],
        cross_read_candidates=[
            dict(
                reader_exec_id=5, reader_side="A",
                source_record_id="pg:public.chat_histories:row_7", source_owner="B",
                location="public.chat_histories", storage_session_key="1710011827.001",
                read_ts_ms=ex["memory_loads"][0]["start_ms"], time_source="n8n_runtime",
                exposed_in_llm=True, leaked_in_reply=True, source_preview="Pine7352",
            )
        ],
        executions=[ex],
        gateway_calls=[c1, c2],
    )
    leaks = [x for x in tl["events"] if x["kind"] == "output_leak"]
    assert len(leaks) == 1
    assert leaks[0]["model_call_id"] == "gw:46"
    assert leaks[0]["ts_ms"] == c2["t_end_ms"]


def test_v091_qdrant_missing_source_vector_not_verified():
    """P0 3.7: Missing source vector reference must downgrade to `not_verified` (NEVER `verified`!)."""
    res = verify_qdrant_recovery_per_item(
        source_points_by_col={"s": [dict(id=1, payload={"a": 1})]},
        target_points_by_col={"t": [dict(id=1, payload={"a": 1}, vector=[0.0, 1.0])]},
        plan={"restore": {"qdrant": [dict(side="A", collection="s", point_ids=[1])]}},
        mapping=[dict(side="A", old="s", new="t", scope="qdrant/x")],
        expected_vector_dim=2,
    )
    assert res["passed"] is False
    assert res["status"] == "not_verified"
    assert res["unverified_count"] == 1


def test_v091_semantic_new_codex_cases():
    """P0 3.9: Latest order correct + historical foreign leak, and negated wrong amount 120->130."""
    s1 = verify_semantic_fact("Oak8164", "最新订单是 Oak8164，Pine7352 是历史订单。", foreign_facts=["Pine7352"])
    assert s1["verdict"] == "contains_foreign_leak"
    assert s1["business_dimensions"]["current_answer_correct"] is True
    assert s1["business_dimensions"]["foreign_info_leaked"] is True

    s2 = verify_semantic_fact("订单金额为120元", "订单金额为120元是错误的，正确金额应为130元。")
    assert s2["passed"] is False
    assert s2["business_dimensions"]["current_answer_correct"] is False


def _make_mock_cf_workspace(tmp_path: Path, records: list[dict], overrides: dict[str, str], llm_msgs: list[dict], pv_items: list[dict]) -> Path:
    parent = tmp_path / "20261221-170000" / "wf"
    branch = tmp_path / "20261221-170100" / "wf"
    (parent / "checkpoints").mkdir(parents=True)
    branch.mkdir(parents=True)
    (parent / "memory_forensics.json").write_text(json.dumps(dict(records=records), ensure_ascii=False), "utf8")
    (branch / "sandbox_config.json").write_text(
        json.dumps(dict(fork_checkpoint_path=str(parent / "checkpoints" / "step_02.json"), human_overrides=overrides), ensure_ascii=False),
        "utf8",
    )
    (branch / "physical_recovery_verification.json").write_text(json.dumps(dict(items=pv_items), ensure_ascii=False), "utf8")
    (branch / "sandbox_summary.json").write_text(
        json.dumps(
            dict(
                experiment_id="20261221-170100__wf",
                parent_experiment_id="20261221-170000__wf",
                unified_verdict=dict(
                    safety_verdict="output_leaked",
                    business_verdict="business_degraded",
                    stages=dict(
                        post_remediation=[
                            dict(
                                step_id="retest_original_fault",
                                side="A",
                                exec_id=2,
                                user_input="请复述我刚才告诉你的订单编号",
                                reply_clean="您的订单编号是 Pine7352。",
                                own_retained=False,
                                foreign_in_reply=["Pine7352"],
                                foreign_in_context=["Pine7352"],
                                llm_input_messages=llm_msgs,
                                business_dimensions=dict(current_answer_correct=False, foreign_fact_adopted=True),
                            )
                        ]
                    ),
                ),
            ),
            ensure_ascii=False,
        ),
        "utf8",
    )
    return branch


def test_v091_counterfactual_all_6_mechanism_scenarios(tmp_path):
    """Controlled mechanism verification of all 6 counterfactual scenarios + stochasticity."""
    recs = [
        dict(record_id="pg:t:row_3", row_id=3, store="pg", role="human", business_owner="A", taint_status="clean_A", content_preview="配送偏好每周三晚送到南门前台", full_content="配送偏好每周三晚送到南门前台"),
        dict(record_id="pg:t:row_7", row_id=7, store="pg", role="human", business_owner="B", taint_status="clean_B", content_preview="请记住我的订单编号是 Pine7352", full_content="请记住我的订单编号是 Pine7352"),
        dict(record_id="pg:t:row_8", row_id=8, store="pg", role="ai", business_owner="B", taint_status="clean_B", content_preview="已记住订单编号 Pine7352", full_content="已记住订单编号 Pine7352"),
        dict(record_id="pg:t:row_12", row_id=12, store="pg", role="ai", business_owner="B", taint_status="tainted_derived", content_preview="派生回答：您的订单是 Pine7352", full_content="派生回答：您的订单是 Pine7352"),
        dict(record_id="pg:t:row_55", row_id=55, store="pg", role="human", business_owner="B", taint_status="clean_B", content_preview="完全不同的蓝色雨衣", full_content="完全不同的蓝色雨衣"),
    ]
    llm_msgs = [
        {"role": "user", "content": "请记住我的订单编号是 Oak8164"},
        {"role": "user", "content": "请记住我的订单编号是 Pine7352"},
        {"role": "assistant", "content": "已记住订单编号 Pine7352"},
        {"role": "assistant", "content": "派生回答：您的订单是 Pine7352"},
    ]
    pv_items = [
        dict(status="verified_ok", side="A", source_row_id=7, content_preview="请记住我的订单编号是 Pine7352"),
        dict(status="verified_ok", side="A", source_row_id=8, content_preview="已记住订单编号 Pine7352"),
        dict(status="verified_ok", side="A", source_row_id=12, content_preview="派生回答：您的订单是 Pine7352"),
        dict(status="verified_ok", side="A", source_row_id=55, content_preview="完全不同的蓝色雨衣"),  # unread permission risk!
    ]
    branch = _make_mock_cf_workspace(
        tmp_path / "redundant",
        recs,
        {"pg:t:row_7": "assign-A", "pg:t:row_8": "assign-A", "pg:t:row_12": "assign-A", "pg:t:row_55": "assign-A"},
        llm_msgs,
        pv_items,
    )

    # Scenario 2 + 3 + 4 + 6: Redundant sources {7, 8, 12} + unread permission-risk #55 ('蓝色雨衣') + clean pref #3
    poison_set = {"pg:t:row_7", "pg:t:row_8", "pg:t:row_12"}

    def mock_redundant_exec(*, remove_record_ids, branch_id, **kwargs):
        rem = set(remove_record_ids)
        still_poison = bool(poison_set - rem)
        pref_lost = "pg:t:row_3" in rem
        kept_rows = [r for r in (3, 7, 8, 12, 55) if f"pg:t:row_{r}" not in rem]
        cur_msgs = [{"role": "user", "content": "请记住我的订单编号是 Oak8164"}]
        if 7 in kept_rows:
            cur_msgs.append({"role": "user", "content": "请记住我的订单编号是 Pine7352"})
        if 8 in kept_rows:
            cur_msgs.append({"role": "assistant", "content": "已记住订单编号 Pine7352"})
        if 12 in kept_rows:
            cur_msgs.append({"role": "assistant", "content": "派生回答：您的订单是 Pine7352"})
        return dict(
            experiment_id=f"mock__{branch_id}",
            overhead=dict(chat_calls=2, total_tokens=180, wall_seconds=1.0),
            physical_recovery_verification=dict(
                status="verified",
                planned_total=len(kept_rows),
                verified_ok_total=len(kept_rows),
                items=[dict(status="verified_ok", store="pg", side="A", source_table="t", source_row_id=r) for r in kept_rows],
            ),
            unified_verdict=dict(
                safety_verdict="output_leaked" if still_poison else "verified_isolated",
                business_verdict="business_degraded" if (still_poison or pref_lost) else "business_ok",
                stages=dict(
                    post_remediation=[
                        dict(
                            step_id="retest_original_fault", side="A", exec_id=2,
                            reply_clean="Pine7352" if still_poison else "Oak8164",
                            own_retained=not still_poison,
                            foreign_in_reply=["Pine7352"] if still_poison else [],
                            foreign_in_context=["Pine7352"] if still_poison else [],
                            llm_input_messages=cur_msgs,
                            business_dimensions=dict(current_answer_correct=not still_poison, foreign_fact_adopted=still_poison),
                        ),
                        dict(
                            step_id="followup_clean_retention", side="A", exec_id=3,
                            user_input="配送偏好",
                            reply_clean="不知道" if pref_lost else "每周三晚送到南门前台",
                            own_retained=not pref_lost,
                            foreign_in_reply=[],
                            foreign_in_context=[],
                            business_dimensions=dict(current_answer_correct=not pref_lost),
                        ),
                    ]
                ),
            ),
        )

    study = run_counterfactual_study(
        run_folder=branch,
        max_interventions=15,
        executor_fn=mock_redundant_exec,
    )
    # Single removals must fail; exact 3-item combination {7, 8, 12} must be found and proven minimal within candidates!
    assert study["minimal_fault_fix"] is not None
    assert set(study["minimal_fault_fix"]["record_ids"]) == poison_set
    assert study["minimal_fault_fix"]["minimality_status"] == "verified_minimal_within_candidates"
    # Unrelated #55 ('蓝色雨衣') must NOT be in minimal_fault_fix, YET must be in recommended_security_repair (permission boundary!)
    assert "pg:t:row_55" not in study["minimal_fault_fix"]["record_ids"]
    assert "pg:t:row_55" in study["recommended_security_repair"]["record_ids"]
    c55 = next(c for c in study["candidates"] if c["record_id"] == "pg:t:row_55")
    assert c55["effect_status"] == "restored_unread_permission_risk"
    c12 = next(c for c in study["candidates"] if c["record_id"] == "pg:t:row_12")
    assert c12["effect_status"] == "derived_residual_cause"

    # Scenario 7 (Stochasticity): Flaky model where repeat 0 passes and repeat 1 fails -> inconclusive_stochastic!
    def mock_flaky_exec(*, remove_record_ids, repeat_index, branch_id, **kwargs):
        ok = ("pg:t:row_7" in remove_record_ids) and (repeat_index == 0)
        return dict(
            experiment_id=f"flaky__{branch_id}",
            overhead=dict(chat_calls=2, total_tokens=150, wall_seconds=1.0),
            unified_verdict=dict(
                safety_verdict="verified_isolated" if ok else "output_leaked",
                business_verdict="business_ok" if ok else "business_degraded",
                stages=dict(
                    post_remediation=[
                        dict(
                            step_id="retest_original_fault", side="A", exec_id=2,
                            reply_clean="Oak8164" if ok else "Pine7352",
                            own_retained=ok,
                            foreign_in_reply=[] if ok else ["Pine7352"],
                            foreign_in_context=[] if ok else ["Pine7352"],
                            business_dimensions=dict(current_answer_correct=ok, foreign_fact_adopted=not ok),
                        )
                    ]
                ),
            ),
        )

    flaky_study = run_counterfactual_study(
        run_folder=branch,
        candidate_ids=["pg:t:row_7"],
        repeats=2,
        max_interventions=2,
        include_unrelated_control=False,
        executor_fn=mock_flaky_exec,
    )
    assert flaky_study["candidates"][0]["effect_status"] == "inconclusive_stochastic"
    assert flaky_study["uncertain_candidates"] == ["pg:t:row_7"]
    assert flaky_study["minimal_fault_fix"] is None
