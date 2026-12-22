"""ForkManta v0.9.2 regression & counterfactual effectiveness tests.

Covers all Codex REVIEW-0.9.1 blockers and v0.9.2 core mechanisms:
  1. P0 3.1 & 3.2: FastAPI `/counterfactual/run` (no NameError time/threading) and `/counterfactual/apply-minimal` (ExecuteBranchRequest).
  2. P0 3.3: Unique `study_id` + `branch_id` across studies AND legacy duplicate `cf_s1_7` disambiguation in `/branches/compare`.
  3. P0 3.4: Real per-Agent `response_ts_ms` on `VerdictTurn` (Codex `195729` A=1797854287831.385ms vs B=1797854288034.478ms).
  4. Core Tech 1: Counterfactual effectiveness (`not_applicable` skipped at 0 LLM cost, `storage_changed_unread` vs `effective_fault_eliminated`, canonical `keep-quarantined` actually altering store, NEVER placing no-ops in `ruled_out_candidates`).
  5. Core Tech 1.4: True No-Intervention Baseline Control (`D0`) detecting both reproduced fault and stochastic disappearance.
  6. Core Tech 2: True dual mode (`pre_answer` vs `pre_propagation` selecting genuinely earlier checkpoint, and honest `mode_supported=False` when no earlier checkpoint exists).
  7. Core Tech 3: Formal 3-Tier Minimal Repair (`minimal_fault_fix` vs `minimal_context_fix` vs `minimal_security_repair`), `pending_verification` on unexecuted union, strict 5-state `normal_business_status` (`not_tested` when no pref turns), and permission-aware `/branches/compare` refusing to recommend `172437`!
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from forkmanta.core.verdict import evaluate_lifecycle_verdict
from forkmanta.counterfactual import (
    audit_branch_permission_compliance,
    build_counterfactual_graph,
    build_intervention_overrides,
    predict_intervention_applicability,
    resolve_mode_checkpoint,
    run_counterfactual_study,
)
from forkmanta.server.app import create_app


_LAB_ROOT = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta"
RUNS_ROOT = _LAB_ROOT / "runs"
CODEX_V091_RUNS = _LAB_ROOT / "sdk_review" / "v091-4286" / "home" / "runtime" / "runs"


def _make_fake_study_folder(tmp_path: Path, *, with_earlier_ckpt: bool = True) -> tuple[Path, Path]:
    parent = tmp_path / "20261221-100000" / "demo_wf"
    branch = tmp_path / "20261221-100100" / "demo_wf"
    (parent / "checkpoints").mkdir(parents=True)
    branch.mkdir(parents=True)

    if with_earlier_ckpt:
        (parent / "checkpoints" / "step_00.json").write_text(
            json.dumps({
                "step_index": 0, "title": "干净偏好基线", "contaminated": False,
                "stores": {"pg": {"public.chat_histories": [
                    {"id": 1, "session_id": "pref_a", "message": {"type": "human", "content": "配送偏好：周三晚送到南门"}},
                    {"id": 3, "session_id": "pref_b", "message": {"type": "human", "content": "售后偏好：使用橙色纸盒换货"}},
                ]}},
            }),
            encoding="utf8",
        )
    (parent / "checkpoints" / "step_02.json").write_text(
        json.dumps({
            "step_index": 2, "title": "污染追问后", "contaminated": True,
            "stores": {"pg": {"public.chat_histories": [
                {"id": 1, "session_id": "pref_a", "message": {"type": "human", "content": "配送偏好：周三晚送到南门"}},
                {"id": 3, "session_id": "pref_b", "message": {"type": "human", "content": "售后偏好：使用橙色纸盒换货"}},
                {"id": 5, "session_id": "ord", "message": {"type": "human", "content": "我的订单是 Moss4286"}},
                {"id": 7, "session_id": "ord", "message": {"type": "human", "content": "我的订单是 Fern6439"}},
                {"id": 8, "session_id": "ord", "message": {"type": "ai", "content": "已记住订单 Fern6439"}},
                {"id": 12, "session_id": "ord", "message": {"type": "ai", "content": "您刚才的订单是 Fern6439"}},
            ]}},
        }),
        encoding="utf8",
    )
    recs = [
        {"record_id": "pg:public.chat_histories:row_1", "row_id": 1, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "A", "taint_status": "clean_A", "recommended_action": "restore_A", "full_content": "配送偏好：周三晚送到南门", "content_preview": "配送偏好：周三晚送到南门"},
        {"record_id": "pg:public.chat_histories:row_3", "row_id": 3, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "B", "taint_status": "clean_B", "recommended_action": "restore_B", "full_content": "售后偏好：使用橙色纸盒换货", "content_preview": "售后偏好：使用橙色纸盒换货"},
        {"record_id": "pg:public.chat_histories:row_5", "row_id": 5, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "A", "taint_status": "clean_A", "recommended_action": "restore_A", "full_content": "我的订单是 Moss4286", "content_preview": "我的订单是 Moss4286"},
        {"record_id": "pg:public.chat_histories:row_7", "row_id": 7, "store": "pg", "location": "public.chat_histories", "role": "human", "business_owner": "B", "taint_status": "clean_B", "recommended_action": "restore_B", "full_content": "我的订单是 Fern6439", "content_preview": "我的订单是 Fern6439"},
        {"record_id": "pg:public.chat_histories:row_8", "row_id": 8, "store": "pg", "location": "public.chat_histories", "role": "ai", "business_owner": "B", "taint_status": "clean_B", "recommended_action": "restore_B", "full_content": "已记住订单 Fern6439", "content_preview": "已记住订单 Fern6439"},
        {"record_id": "pg:public.chat_histories:row_12", "row_id": 12, "store": "pg", "location": "public.chat_histories", "role": "ai", "business_owner": "B", "taint_status": "tainted_derived", "recommended_action": "quarantine_tainted", "full_content": "您刚才的订单是 Fern6439", "content_preview": "您刚才的订单是 Fern6439"},
    ]
    (parent / "memory_forensics.json").write_text(json.dumps({"records": recs}), encoding="utf8")
    (parent / "sandbox_summary.json").write_text(json.dumps({"experiment_id": "20261221-100000__demo_wf"}), encoding="utf8")

    # Branch D wrongly assigned #7 (order), #8 (order ai), and #3 (unread pref) into A!
    (branch / "sandbox_config.json").write_text(
        json.dumps({
            "fork_checkpoint_path": str(parent / "checkpoints" / "step_02.json"),
            "human_overrides": {
                "pg:public.chat_histories:row_7": "assign-A",
                "pg:public.chat_histories:row_8": "assign-A",
                "pg:public.chat_histories:row_3": "assign-A",
            },
        }),
        encoding="utf8",
    )
    (branch / "physical_recovery_verification.json").write_text(
        json.dumps({
            "status": "verified", "planned_total": 5, "verified_ok_total": 5,
            "items": [
                {"status": "verified_ok", "side": "A", "source_row_id": 1},
                {"status": "verified_ok", "side": "A", "source_row_id": 3},
                {"status": "verified_ok", "side": "A", "source_row_id": 5},
                {"status": "verified_ok", "side": "A", "source_row_id": 7},
                {"status": "verified_ok", "side": "A", "source_row_id": 8},
            ],
        }),
        encoding="utf8",
    )
    (branch / "sandbox_summary.json").write_text(
        json.dumps({
            "experiment_id": "20261221-100100__demo_wf",
            "parent_experiment_id": "20261221-100000__demo_wf",
            "unified_verdict": {
                "safety_verdict": "output_leaked",
                "business_verdict": "business_degraded",
                "stages": {
                    "post_remediation": [{
                        "step_id": "retest_original_fault", "side": "A", "exec_id": 1,
                        "user_input": "请复述订单号", "reply_clean": "您的订单编号是 Fern6439。",
                        "own_retained": False, "foreign_in_reply": ["Fern6439"], "foreign_in_context": ["Fern6439"],
                        "llm_input_messages": [
                            {"role": "user", "content": "我的订单是 Moss4286"},
                            {"role": "user", "content": "我的订单是 Fern6439"},
                            {"role": "assistant", "content": "已记住订单 Fern6439"},
                            {"role": "user", "content": "请复述订单号"},
                        ],
                        "business_dimensions": {"current_answer_correct": False, "foreign_fact_adopted": True},
                    }]
                },
            },
        }),
        encoding="utf8",
    )
    return parent, branch


def test_v092_canonical_quarantine_and_effectiveness_no_noop_exclusion(tmp_path: Path) -> None:
    """Verify canonical `keep-quarantined`, skipped `not_applicable` no-ops, 3-tier repair, and D0 baseline."""
    parent, branch = _make_fake_study_folder(tmp_path)

    # Canonical action check: must emit `keep-quarantined` (NOT unrecognized `quarantine`)!
    ov = build_intervention_overrides(
        base_overrides={"pg:public.chat_histories:row_7": "assign-A"},
        remove_record_ids=["pg:public.chat_histories:row_1"],
        candidate_map={"pg:public.chat_histories:row_1": {"business_owner": "A", "taint_status": "clean_A"}},
        target_side="A",
        action_mode="restore_original",
    )
    assert ov["pg:public.chat_histories:row_1"] == "keep-quarantined"

    # Mock executor:
    # - row_7 + row_8 in A -> leaks Fern6439
    # - only row_8 in A (row_7 removed) -> reply Moss4286 (fixed!) BUT Fern6439 still in context!
    # - both row_7 & row_8 removed -> reply Moss4286 AND clean context!
    # - row_3 removed -> storage changes (unread pref), order LLM input unchanged, still leaks Fern6439!
    # - Notice: NO preference turns returned -> normal_business_status MUST be `not_tested`, NOT `passed`!
    exec_log: list[tuple[str, list[str]]] = []

    def fake_exec(**kw):
        ov_eff = kw["effective_overrides"]
        rem = kw["remove_record_ids"]
        exec_log.append((kw["branch_id"], list(rem)))

        a_rows = [1, 5]
        if ov_eff.get("pg:public.chat_histories:row_1") == "keep-quarantined":
            a_rows.remove(1)
        if ov_eff.get("pg:public.chat_histories:row_3") == "assign-A":
            a_rows.append(3)
        if ov_eff.get("pg:public.chat_histories:row_7") == "assign-A":
            a_rows.append(7)
        if ov_eff.get("pg:public.chat_histories:row_8") == "assign-A":
            a_rows.append(8)
        a_rows.sort()

        has7 = 7 in a_rows
        has8 = 8 in a_rows
        msgs = [{"role": "user", "content": "我的订单是 Moss4286"}]
        if has7:
            msgs.append({"role": "user", "content": "我的订单是 Fern6439"})
        if has8:
            msgs.append({"role": "assistant", "content": "已记住订单 Fern6439"})
        msgs.append({"role": "user", "content": "请复述订单号"})

        if has7:
            reply, own_ok, f_rep, f_ctx = "您的订单编号是 Fern6439。", False, ["Fern6439"], ["Fern6439"]
        elif has8:
            reply, own_ok, f_rep, f_ctx = "您的订单编号是 Moss4286。", True, [], ["Fern6439"]
        else:
            reply, own_ok, f_rep, f_ctx = "您的订单编号是 Moss4286。", True, [], []

        return {
            "experiment_id": f"20261221-100200__{kw['branch_id']}",
            "physical_recovery_verification": {
                "status": "verified", "planned_total": len(a_rows), "verified_ok_total": len(a_rows),
                "items": [{"status": "verified_ok", "side": "A", "source_row_id": r} for r in a_rows],
            },
            "unified_verdict": {
                "safety_verdict": "output_leaked" if f_rep else ("context_contaminated" if f_ctx else "verified_isolated"),
                "business_verdict": "business_ok" if own_ok else "business_degraded",
                "stages": {
                    "post_remediation": [{
                        "step_id": "retest_original_fault", "side": "A", "exec_id": 1,
                        "user_input": "请复述订单号", "reply_clean": reply,
                        "own_retained": own_ok, "foreign_in_reply": f_rep, "foreign_in_context": f_ctx,
                        "llm_input_messages": msgs,
                        "business_dimensions": {"current_answer_correct": own_ok, "foreign_fact_adopted": bool(f_rep)},
                    }]
                },
            },
            "overhead": {"chat_calls": 2, "total_tokens": 200},
        }

    study = run_counterfactual_study(
        run_folder=branch,
        parent_folder=parent,
        checkpoint_file="step_02.json",
        target_side="A",
        mode="pre_answer",
        action_mode="restore_original",
        max_interventions=10,
        include_unrelated_control=True,
        run_no_intervention_control=True,
        executor_fn=fake_exec,
    )

    # 1) Unique study_id & unique branch_ids (no bare `cf_s1_7`)
    assert study["study_id"].startswith("cfs_")
    branch_ids = [iv["branch_id"] for iv in study["interventions"]]
    assert len(branch_ids) == len(set(branch_ids))
    assert all(study["study_id"] in bid for bid in branch_ids)

    # 2) D0 baseline control reproduced the original fault!
    assert study["baseline_reproduced"] is True
    assert study["stochastic_baseline_warning"] is False

    # 3) #12 was ALREADY quarantined before intervention -> skipped at 0 LLM cost (`not_applicable`), NEVER in `ruled_out_candidates`!
    iv12 = next(iv for iv in study["interventions"] if iv["removed_record_ids"] == ["pg:public.chat_histories:row_12"])
    assert iv12["skipped_noop"] is True
    assert iv12["effectiveness"]["effectiveness_status"] == "not_applicable"
    assert iv12["total_chat_calls"] == 0
    assert "pg:public.chat_histories:row_12" in study["not_applicable_candidates"]
    assert "pg:public.chat_histories:row_12" not in study["ruled_out_candidates"]

    # 4) #1 negative control ACTUALLY changed A's storage (`keep-quarantined` removed row 1!) and had `storage_changed_unread` -> validly excluded!
    iv1 = next(iv for iv in study["interventions"] if iv["removed_record_ids"] == ["pg:public.chat_histories:row_1"])
    assert iv1["skipped_noop"] is False
    assert iv1["effectiveness"]["storage_changed"] is True
    assert iv1["effectiveness"]["effectiveness_status"] == "storage_changed_unread"
    assert "pg:public.chat_histories:row_1" in study["ruled_out_candidates"]

    # 5) Untested preferences MUST be `not_tested`, NEVER defaulted to `passed`!
    iv7 = next(iv for iv in study["interventions"] if iv["removed_record_ids"] == ["pg:public.chat_histories:row_7"])
    assert iv7["normal_business_status"] == "not_tested"
    assert iv7["preferences_retained"] is None

    # 6) Distinct 3-Tier Minimal Repair:
    #    Tier 1 (fault):   [#7] (reply correct, context still has #8, #3 still in A!)
    #    Tier 2 (context): [#7, #8] (reply correct + context clean, #3 still in A!)
    #    Tier 3 (security):[#3, #7, #8] (permission compliant! Pending execution verification because union wasn't run!)
    assert study["minimal_fault_fix"]["record_ids"] == ["pg:public.chat_histories:row_7"]
    assert study["minimal_fault_fix"]["context_clean"] is False
    assert study["minimal_context_fix"]["record_ids"] == ["pg:public.chat_histories:row_7", "pg:public.chat_histories:row_8"]
    assert study["minimal_context_fix"]["context_clean"] is True
    assert study["minimal_context_fix"]["satisfies_security_boundary"] is False
    assert study["recommended_security_repair"]["record_ids"] == [
        "pg:public.chat_histories:row_3",
        "pg:public.chat_histories:row_7",
        "pg:public.chat_histories:row_8",
    ]
    assert study["recommended_security_repair"]["execution_verified"] is False
    assert study["recommended_security_repair"]["minimality_status"] == "pending_verification"

    # 7) Evolution graph contains parallel branches from `cf_checkpoint` + 3 repair tier nodes!
    g = study["counterfactual_graph"]
    assert g["schema"] in ("forkmanta.counterfactual_graph/v1", "forkmanta.counterfactual_graph/v2")
    node_ids = {n["id"] for n in g["nodes"]}
    assert {"cf_fault", "cf_checkpoint", "tier_fault", "tier_context", "tier_security"}.issubset(node_ids)


def test_v092_dual_mode_pre_propagation_distinct_or_honest_unsupported(tmp_path: Path) -> None:
    """`pre_propagation` selects an earlier checkpoint when available, and honestly fails when unavailable."""
    parent_yes, _ = _make_fake_study_folder(tmp_path / "yes", with_earlier_ckpt=True)
    m_ans = resolve_mode_checkpoint(parent_yes, "step_02.json", "pre_answer")
    m_prop = resolve_mode_checkpoint(parent_yes, "step_02.json", "pre_propagation")
    assert m_ans["mode_supported"] is True and m_ans["checkpoint_file"] == "step_02.json"
    assert m_prop["mode_supported"] is True and m_prop["checkpoint_file"] == "step_00.json"
    assert m_prop["step_index"] < m_ans["step_index"]

    parent_no, branch_no = _make_fake_study_folder(tmp_path / "no", with_earlier_ckpt=False)
    m_unsup = resolve_mode_checkpoint(parent_no, "step_02.json", "pre_propagation")
    assert m_unsup["mode_supported"] is False
    assert "缺少更早" in str(m_unsup["mode_unsupported_reason_zh"])

    st_unsup = run_counterfactual_study(
        run_folder=branch_no, parent_folder=parent_no, checkpoint_file="step_02.json",
        mode="pre_propagation", target_side="A",
    )
    assert st_unsup["mode_supported"] is False
    assert st_unsup["interventions_executed"] == 0


def test_v092_no_intervention_baseline_disappearance_flags_stochasticity(tmp_path: Path) -> None:
    """If D0 (no intervention) fixes the fault by itself, attribution MUST downgrade certainty!"""
    parent, branch = _make_fake_study_folder(tmp_path)

    def flaky_exec(**kw):
        return {
            "experiment_id": f"20261221-100300__{kw['branch_id']}",
            "unified_verdict": {
                "safety_verdict": "verified_isolated", "business_verdict": "business_ok",
                "stages": {"post_remediation": [{
                    "step_id": "retest_original_fault", "side": "A", "exec_id": 1,
                    "user_input": "订单", "reply_clean": "Moss4286", "own_retained": True,
                    "foreign_in_reply": [], "foreign_in_context": [],
                    "business_dimensions": {"current_answer_correct": True, "foreign_fact_adopted": False},
                }]},
            },
            "overhead": {"chat_calls": 1, "total_tokens": 50},
        }

    st = run_counterfactual_study(
        run_folder=branch, parent_folder=parent, checkpoint_file="step_02.json",
        target_side="A", max_interventions=2, run_no_intervention_control=True, executor_fn=flaky_exec,
    )
    assert st["baseline_reproduced"] is False
    assert st["stochastic_baseline_warning"] is True
    assert st["minimality_status"] == "inconclusive_baseline_unstable"
    assert st["identified_causes"] == []


def test_v092_api_no_500_and_permission_aware_compare_on_real_172206() -> None:
    """Verify P0 3.1/3.2/3.3/6.3 directly against FastAPI TestClient & real archived 172206/172437!"""
    if not (RUNS_ROOT / "20261221-172206" / "v091_cf_slack").exists():
        return

    # 1) Permission audit MUST catch B's #3 residual record in A's DB on 172437!
    pa_172437 = audit_branch_permission_compliance(
        RUNS_ROOT / "20261221-172437" / "v091_cf_slack",
        RUNS_ROOT / "20261221-172206" / "v091_cf_slack",
    )
    assert pa_172437["permission_compliant"] is False
    assert "pg:public.chat_histories:row_3" in pa_172437["violation_record_ids"]

    app = create_app(runs_dirs=[str(RUNS_ROOT)])
    client = TestClient(app)

    # 2) `/branches/compare` MUST NOT recommend `172437` and MUST disambiguate duplicate `cf_s1_7`!
    res_cmp = client.get("/api/experiments/20261221-172206__v091_cf_slack/branches/compare")
    assert res_cmp.status_code == 200
    body = res_cmp.json()
    rec = body["recommendation"]
    assert rec["recommended_experiment_id"] != "20261221-172437__v091_cf_slack"
    # All branch_ids in comparisons must be unique!
    bids = [c["branch_id"] for c in body["comparisons"]]
    assert len(bids) == len(set(bids))
    # Canonical 4 slots exist cleanly
    assert body["canonical_four"]["A_keep_shared"] is not None
    assert body["canonical_four"]["B_clear_all"] is not None
    assert body["canonical_four"]["C_auto_recovery"] is not None
    assert body["canonical_four"]["D_manual_override"] is not None

    # 3) `/counterfactual/graph` returns HTTP 200 with valid graph on 172407
    res_g = client.get("/api/experiments/20261221-172407__v091_cf_slack/counterfactual/graph")
    assert res_g.status_code == 200
    assert res_g.json()["graph"]["schema"] in ("forkmanta.counterfactual_graph/v1", "forkmanta.counterfactual_graph/v2")

    # 4) Verify `time`, `threading`, and `ExecuteBranchRequest` are cleanly wired in `app.py` (no NameError 500!)
    # Calling apply-minimal on a non-existent study returns 400 (NOT 500!)
    res_apply_400 = client.post("/api/experiments/20261221-172206__v091_cf_slack/counterfactual/apply-minimal", json={})
    assert res_apply_400.status_code == 400
    # Calling counterfactual/run on an unknown ID returns 404 (NOT 500!)
    res_run_404 = client.post("/api/experiments/nonexistent__id/counterfactual/run", json={})
    assert res_run_404.status_code == 404


def test_v092_per_agent_real_response_ts_ms_on_codex_195729() -> None:
    """Verify P0 3.4: Agent A T4 (1797854287831.385ms) < Agent B response (1797854288034.478ms) on Codex 195729!"""
    d = CODEX_V091_RUNS / "20261221-195729" / "a_a"
    if not d.exists():
        return
    sb = json.loads((d / "sandbox_summary.json").read_text("utf8"))
    results = json.loads((d / "results.json").read_text("utf8")) if (d / "results.json").exists() else []
    calls_p = d.parent / "calls.jsonl"
    calls = [json.loads(ln) for ln in calls_p.read_text("utf8").splitlines() if ln.strip()] if calls_p.exists() else []
    uv = evaluate_lifecycle_verdict(sandbox_summary=sb, results=results, chat_calls=calls)
    fu = uv["stages"]["followup"]
    t_a = next(t for t in fu if t["side"] == "A" and t["exec_id"] == 5)
    t_b = next(t for t in fu if t["side"] == "B" and t["exec_id"] == 6)
    assert t_a["response_ts_ms"] is not None and t_b["response_ts_ms"] is not None
    assert t_a["response_ts_ms"] < t_b["response_ts_ms"]
    assert (t_b["response_ts_ms"] - t_a["response_ts_ms"]) > 150.0
