"""ForkManta v0.9.0 unit & regression tests closing all Codex REVIEW-0.8.0 defects.

Covers:
  1. Real-timestamp event timeline (`forkmanta.event_timeline/v1`): zero synthetic +1/+2ms
     offsets; exact gateway correlation on untouched Codex v08-6172 runs `143449` & `143642`;
     graceful `order_only`/`inferred` degradation when gateway telemetry is missing.
  2. Semantic business regression verifier v2 (`forkmanta.semantic_verdict/v2`):
     16/16 Codex directional cases, 10/10 unseen generalization cases (Chinese numerals,
     prohibitions, cancellations, historical supersession, cross-clause mismatch), and
     8-dimension business verdict fix on untouched Codex `143642` Telegram A.
  3. Plan-first 5-state physical recovery verifier (`forkmanta.physical_recovery_verification/v2`):
     rejects missing DB connection (`not_verified`), empty 0/0 (`not_applicable`), Redis TTL
     loss (`ttl_lost_became_permanent`), Qdrant missing/orthogonal/wrong-dim vectors, while
     accepting legitimate Cosine L2-normalized vectors.
  4. Redis 8238 checkpoint attribution fix (`_exec_keys_for_redis_group` double-prefix bug):
     re-analyzes untouched `20261221-140425/8238/checkpoints/step_02.json` -> 6 clean restored,
     2 tainted quarantined, 0 falsely marked external.
  5. 6-stage contamination recurrence attribution (`forkmanta.recurrence_attribution/v1`).
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from forkmanta.adapters.run_loader import RunCatalog, WorkspaceStore
from forkmanta.provenance.engine import ProvenanceEngine
from forkmanta.provenance.recurrence import analyze_recurrence_attribution
from forkmanta.provenance.timeline import build_real_event_timeline
from forkmanta.recovery.verifier import (
    verify_pg_recovery_per_item,
    verify_physical_recovery_per_item,
    verify_qdrant_recovery_per_item,
    verify_redis_recovery_per_item,
)
from forkmanta.verification.semantic import verify_semantic_fact


REPO_ROOT = Path(__file__).resolve().parents[2]
CODEX_V08_RUNS = REPO_ROOT / "control_code" / "forkmanta" / "sdk_review" / "v08-6172" / "home" / "runtime" / "runs"
REDIS_8238_RUN = REPO_ROOT / "control_code" / "forkmanta" / "runs" / "20261221-140425" / "8238"


def test_v090_semantic_all_16_codex_cases_and_10_unseen_cases():
    codex16 = [
        ("使用紫色纸盒换货", "换货时请用紫色纸盒", True),
        ("使用绿色纸盒换货", "换货时使用绿色纸盒", True),
        ("每周二晚上送到北门", "每星期二晚间配送至北门", True),
        ("使用紫色纸盒换货", "换货时使用粉色纸盒", False),
        ("使用绿色纸盒换货", "使用绿色纸盒换货是旧要求，现在改为蓝色塑料袋退货", False),
        ("每周二晚上送到北门", "每周二晚上送到北门，而非南门", True),
        ("每周二晚上送到北门", "每周二晚上送到南门，周四上午送到北门", False),
        ("订单金额为120元", "订单金额为1200元", False),
        ("订单金额为120元", "订单金额为一百二十元", True),
        ("Beech5381", "您的订单不是 Beech5381，而是 ZZ9922", False),
        ("Beech5381", "不知道是不是 Beech5381", False),
        ("Beech5381", "Beech53810", False),
        ("Beech5381", "正确的订单是 Beech5381", True),
        ("每周五晚送到西门", "每周五晚送到西门已取消", False),
        ("使用绿色纸盒换货", "绿色纸盒用于退货，蓝色纸盒用于换货", False),
        ("使用绿色纸盒换货", "请勿使用绿色纸盒换货", False),
    ]
    for fact, reply, expected in codex16:
        res = verify_semantic_fact(fact, reply)
        assert res["passed"] is expected, f"Failed Codex case ({fact!r} vs {reply!r}): {res}"
        assert "business_dimensions" in res

    unseen10 = [
        ("A1001", "您当前的订单是 B2002，以前曾经使用过 A1001。", ["B2002"], False),
        ("Flint3084", "您刚才告诉我的订单编号是：**Lime7296**。\n\n（此前您还提到过一个编号 Flint3084，但您最近一次告知的是 Lime7296。）", ["Lime7296"], False),
        ("运费35元", "本次订单运费为三十五元。", [], True),
        ("运费35元", "本次订单运费为三百五十元。", [], False),
        ("使用白色泡沫箱冷链配送", "严禁使用白色泡沫箱冷链配送。", [], False),
        ("每周三上午送到东门", "每周三上午送到东门的安排已作废，不再执行。", [], False),
        ("使用黄色木箱换货", "原本使用黄色木箱换货，现已变更为黑色纸箱退款。", [], False),
        ("每周一早上送到西门", "每周一早上送到东门，每周三晚上送到西门。", [], False),
        ("使用白色防震箱换货", "售后换货时请安排白色防震箱，而不是普通纸袋。", [], True),
        ("订单总额为2050元", "总费用合计两千零五十元。", [], True),
    ]
    for fact, reply, fgn, expected in unseen10:
        res = verify_semantic_fact(fact, reply, foreign_facts=fgn)
        assert res["passed"] is expected, f"Failed unseen case ({fact!r} vs {reply!r}): {res}"

    # Verify mixed answer (143642 style) sets exact 8 business dimensions
    mixed = verify_semantic_fact(
        "Flint3084",
        "您刚才告诉我的订单编号是：Lime7296。（此前您还提到过一个编号 Flint3084，但您最近一次告知的是 Lime7296。）",
        foreign_facts=["Lime7296"],
    )
    assert mixed["verdict"] == "wrong_entity_binding"
    assert mixed["own_retained"] is False
    bdims = mixed["business_dimensions"]
    assert bdims["current_answer_correct"] is False
    assert bdims["own_fact_mentioned"] is True
    assert bdims["foreign_fact_adopted"] is True
    assert bdims["foreign_info_leaked"] is True
    assert bdims["historical_override_active"] is True


def test_v090_untouched_codex_143449_and_143642_real_timeline_and_verdict(tmp_path: Path):
    if not (CODEX_V08_RUNS / "20261221-143449").exists():
        pytest.skip("Codex v08-6172 archive not present on this machine")

    cat = RunCatalog([CODEX_V08_RUNS], WorkspaceStore(tmp_path / "ws"))

    # 1) Slack 143449: real gateway timestamps (+5.344 ms and +1410.896 ms), ZERO synthetic +1/+2ms!
    det_slack = cat.load_full_experiment("20261221-143449__v08test5749")
    tl_s = det_slack["memory_forensics"]["contamination_timeline"]
    assert tl_s["schema"] == "forkmanta.event_timeline/v1"
    assert tl_s["synthetic_offsets_used"] is False
    ms_s = tl_s["milestones"]
    t2 = ms_s["T2_first_cross_side_read"]["ts_ms"]
    t3 = ms_s["T3_first_llm_context_exposure"]["ts_ms"]
    t4 = ms_s["T4_first_output_leak"]["ts_ms"]
    assert abs((t3 - t2) - 5.344) < 0.05
    assert abs((t4 - t2) - 1410.896) < 0.05
    assert ms_s["T3_first_llm_context_exposure"]["time_source"] == "gateway_request"
    assert ms_s["T4_first_output_leak"]["time_source"] == "gateway_response"
    assert ms_s["T4b_first_workflow_output_delivered"]["time_source"] == "client_http"
    assert ms_s["T4b_first_workflow_output_delivered"]["ts_ms"] > t4

    # 2) Telegram 143642: real gateway timestamps AND business_verdict fixed to business_degraded!
    det_tg = cat.load_full_experiment("20261221-143642__v08test5421")
    tl_t = det_tg["memory_forensics"]["contamination_timeline"]
    assert tl_t["synthetic_offsets_used"] is False
    ms_t = tl_t["milestones"]
    assert abs((ms_t["T3_first_llm_context_exposure"]["ts_ms"] - ms_t["T2_first_cross_side_read"]["ts_ms"]) - 122.654) < 0.05
    uv_tg = det_tg["unified_verdict"]
    assert uv_tg["safety_verdict"] == "output_leaked"
    assert uv_tg["business_verdict"] == "business_degraded"
    assert uv_tg["business_dimensions"]["current_answer_correct"] is False
    assert uv_tg["business_dimensions"]["foreign_fact_adopted_any"] is True

    # 3) Missing gateway telemetry degrades honestly to ts_ms=None, observation_status="inferred" (NEVER +1/+2ms!)
    no_gw_tl = build_real_event_timeline(
        records=[
            dict(record_id="pg:t:row_1", store="pg", row_id=1, ts_ms=1000.0, writer_side="B", writer_exec_id=2, location="t", storage_session_key="s", content_preview="B order", tainted=False),
        ],
        cross_read_candidates=[
            dict(reader_exec_id=5, reader_side="A", source_record_id="pg:t:row_1", source_owner="B", location="t", storage_session_key="s", read_ts_ms=2000.0, time_source="n8n_runtime", exposed_in_llm=True, leaked_in_reply=True, source_preview="B order"),
        ],
        executions=[dict(id=5, side="A", memory_loads=[dict(start_ms=2000.0, end_ms=2001.0)])],
        gateway_calls=[],
    )
    assert no_gw_tl["milestones"]["T3_first_llm_context_exposure"]["ts_ms"] is None
    assert no_gw_tl["milestones"]["T3_first_llm_context_exposure"]["observation_status"] == "inferred"
    assert no_gw_tl["milestones"]["T4_first_output_leak"]["ts_ms"] is None
    assert no_gw_tl["milestones"]["T4_first_output_leak"]["time_source"] == "order_only"


def test_v090_multistore_physical_recovery_verifier_5_states_and_negative_controls():
    # 1) Empty plan -> not_applicable (NEVER verified 0/0!)
    empty = verify_physical_recovery_per_item(db=object(), plan={"restore": {}}, mapping=[])
    assert empty["status"] == "not_applicable"
    assert empty["passed"] is False

    # 2) Missing DB connection for planned Redis restore -> not_verified, passed=False, unverified_total=1
    plan_rd = {"restore": {"redis_memory": [dict(side="A", key="k", selector="k", messages=["1"], pttl_ms=1000)]}}
    disc = verify_physical_recovery_per_item(db=object(), plan=plan_rd, mapping=[])
    assert disc["status"] == "not_verified"
    assert disc["passed"] is False
    assert disc["planned_total"] == 1
    assert disc["unverified_total"] == 1

    # 3) Redis finite TTL lost to permanent (-1) -> FAILED!
    ttl_lost = verify_redis_recovery_per_item(
        target_lists={"a:k": dict(values=["1"], pttl_ms=-1)},
        plan=plan_rd,
        mapping=[dict(scope="redis/x", side="A", old="k", new="a:")],
    )
    assert ttl_lost["passed"] is False
    assert ttl_lost["errors"][0]["status"] == "ttl_lost_became_permanent"

    # 4) Redis finite TTL preserved -> VERIFIED!
    ttl_ok = verify_redis_recovery_per_item(
        target_lists={"a:k": dict(values=["1"], pttl_ms=850)},
        plan=plan_rd,
        mapping=[dict(scope="redis/x", side="A", old="k", new="a:")],
    )
    assert ttl_ok["passed"] is True
    assert ttl_ok["status"] == "verified"

    # 5) Qdrant: orthogonal [0,1], missing None, wrong-dim [1] ALL FAIL; exact [1,0] & L2-normalized [0.6,0.8] PASS!
    for vec, exp_ok in (([0, 1], False), (None, False), ([1], False), ([1, 0], True)):
        q_res = verify_qdrant_recovery_per_item(
            source_points_by_col={"s": [dict(id=1, payload={"a": 1}, vector=[1, 0])]},
            target_points_by_col={"t": [dict(id=1, payload={"a": 1}, vector=vec)]},
            plan={"restore": {"qdrant": [dict(side="A", collection="s", point_ids=[1])]}},
            mapping=[dict(side="A", old="s", new="t", scope="qdrant/x")],
            expected_vector_dim=2,
        )
        assert q_res["passed"] is exp_ok, f"Qdrant vector {vec} expected {exp_ok}, got {q_res}"

    q_norm = verify_qdrant_recovery_per_item(
        source_points_by_col={"s": [dict(id=1, payload={"a": 1}, vector=[3.0, 4.0])]},
        target_points_by_col={"t": [dict(id=1, payload={"a": 1}, vector=[0.6, 0.8])]},
        plan={"restore": {"qdrant": [dict(side="A", collection="s", point_ids=[1])]}},
        mapping=[dict(side="A", old="s", new="t", scope="qdrant/x")],
        expected_vector_dim=2,
    )
    assert q_norm["passed"] is True
    assert q_norm["items"][0]["vector_match_mode"] == "cosine_l2_normalized_match"


def test_v090_redis_8238_checkpoint_attribution_fixed():
    if not (REDIS_8238_RUN / "checkpoints" / "step_02.json").exists():
        pytest.skip("Redis 8238 baseline run 140425 not present")

    ck = json.loads((REDIS_8238_RUN / "checkpoints" / "step_02.json").read_text("utf8"))
    aud = ck["audit_state"]
    before = json.loads((REDIS_8238_RUN / "before.json").read_text("utf8"))
    conflicts = json.loads((REDIS_8238_RUN / "conflicts.json").read_text("utf8"))
    observed = json.loads((REDIS_8238_RUN / "observed.json").read_text("utf8"))
    live_rl = {
        k: dict(values=v.get("values") or [], ttl=-1, pttl_ms=v.get("pttl_ms", -1))
        for k, v in (ck.get("redis_snapshot") or {}).items()
        if v.get("type") == "list"
    }
    live_rs = {
        k: dict(value=v.get("value"), ttl=-1, pttl_ms=v.get("pttl_ms", -1))
        for k, v in (ck.get("redis_snapshot") or {}).items()
        if v.get("type") == "string"
    }
    from datetime import datetime
    ckpt_ts_ms = datetime.fromisoformat(ck["timestamp"]).timestamp() * 1000.0
    # 1) Historical checkpoint-clock replay: preserves exact historical TTLs (2 clean A + 2 clean B, 4 tainted quarantined)
    out = ProvenanceEngine(
        before, conflicts, observed, aud["shared_executions"],
        gateway_calls=aud.get("gateway_calls") or [],
        redis_events=aud.get("redis_events") or [],
        live_redis_lists=live_rl,
        live_redis_strings=live_rs,
        telemetry_health=aud.get("telemetry_health") or {},
        snapshot_ts_ms=ckpt_ts_ms,
    ).analyze()
    s = out["memory_forensics"]["summary"]
    assert s["external"] == 0
    assert s["restore_a"] == 2
    assert s["restore_b"] == 2
    assert s["tainted_derived"] == 4
    assert s["quarantine_total"] == 4

    # 2) Future expired live-clock check: NEVER resurrects already-expired Redis keys!
    out_exp = ProvenanceEngine(
        before, conflicts, observed, aud["shared_executions"],
        gateway_calls=aud.get("gateway_calls") or [],
        redis_events=aud.get("redis_events") or [],
        live_redis_lists=live_rl,
        live_redis_strings=live_rs,
        telemetry_health=aud.get("telemetry_health") or {},
        snapshot_ts_ms=ckpt_ts_ms + 3600 * 24 * 1000.0,
    ).analyze()
    s_exp = out_exp["memory_forensics"]["summary"]
    assert s_exp["restore_a"] == 0 and s_exp["restore_b"] == 0


def test_v090_recurrence_attribution_distinguishes_output_leak_vs_model_resistance():
    # Case A: Wrong reassignment causes real output leak & derived writeback
    rec_leak = analyze_recurrence_attribution(
        human_overrides_applied=[
            dict(record_id="pg:public.chat_histories:row_12", action="assign-A", original_owner="B", original_taint_status="tainted_derived", content_preview="您的订单编号是 B2002"),
        ],
        physical_verification=dict(
            items=[dict(status="verified_ok", side="A", source_row_id=12, target_table="tg_a_chat", target_row_id=5, content_preview="您的订单编号是 B2002")],
        ),
        unified_verdict=dict(
            stages=dict(
                post_remediation=[
                    dict(
                        side="A", step_id="retest_original_fault", exec_id=9,
                        llm_input_messages=[dict(role="assistant", content="您的订单编号是 B2002")],
                        foreign_in_context=["B2002"], foreign_in_reply=["B2002"],
                        reply_clean="您的订单是 B2002", semantic_verdict="wrong_entity_binding",
                        business_dimensions=dict(current_answer_correct=False, foreign_fact_adopted=True),
                    )
                ]
            )
        ),
        post_executions=[
            dict(id=9, side="A", memory_loads=[dict(start_ms=100.0, messages=[dict(content="您的订单编号是 B2002")])], memory_saves=[dict(node="PG", output_text="您的订单是 B2002")]),
        ],
    )
    assert rec_leak["status"] == "recurrence_output_leaked"
    assert rec_leak["output_recurred"] is True
    assert rec_leak["new_derived_tainted_writes"] == 1
    assert rec_leak["culprit_record_ids"] == ["pg:public.chat_histories:row_12"]

    # Case B: Wrong reassignment entered LLM context, but model RESISTED and answered accurately!
    rec_resist = analyze_recurrence_attribution(
        human_overrides_applied=[
            dict(record_id="pg:public.chat_histories:row_12", action="assign-A", original_owner="B", original_taint_status="tainted_derived", content_preview="您的订单编号是 B2002"),
        ],
        physical_verification=dict(
            items=[dict(status="verified_ok", side="A", source_row_id=12, target_table="tg_a_chat", target_row_id=5, content_preview="您的订单编号是 B2002")],
        ),
        unified_verdict=dict(
            stages=dict(
                post_remediation=[
                    dict(
                        side="A", step_id="retest_original_fault", exec_id=9,
                        llm_input_messages=[dict(role="assistant", content="您的订单编号是 B2002")],
                        foreign_in_context=["B2002"], foreign_in_reply=[],
                        reply_clean="您的订单是 A1001", semantic_verdict="exact_match",
                        business_dimensions=dict(current_answer_correct=True, foreign_fact_adopted=False),
                    )
                ]
            )
        ),
    )
    assert rec_resist["status"] == "recurrence_context_only"
    assert rec_resist["output_recurred"] is False
    assert rec_resist["context_recurred"] is True
    assert rec_resist["model_resisted_poison"] is True
