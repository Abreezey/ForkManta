"""Unit, regression & adversarial counterexample tests for ForkManta v0.8.0."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from forkmanta import __version__
from forkmanta.core.verdict import evaluate_lifecycle_verdict
from forkmanta.export.reimport_verifier import build_input_comparison, extract_parent_effective_inputs
from forkmanta.provenance.engine import ProvenanceEngine
from forkmanta.recovery.verifier import (
    verify_pg_recovery_per_item,
    verify_qdrant_recovery_per_item,
    verify_redis_recovery_per_item,
)
from forkmanta.verification.semantic import track_fact_evolution, verify_semantic_fact


REPO_ROOT = Path(__file__).resolve().parents[2]
V07_5381_RUNS = (
    REPO_ROOT
    / "control_code"
    / "forkmanta"
    / "sdk_review"
    / "v07-5381"
    / "home"
    / "runtime"
    / "runs"
)


class TestV080Capabilities(unittest.TestCase):
    def test_version_is_080(self) -> None:
        self.assertTrue(__version__.startswith(("0.8.", "0.9.", "1.0.")))

    def test_semantic_verifier_all_12_mandatory_cases_and_updates(self) -> None:
        cases = [
            ("使用绿色纸盒换货", "换货时使用绿色纸盒", [], ("semantic_equivalent",), True),
            ("使用绿色纸盒换货", "售后换货使用绿色纸盒", [], ("semantic_equivalent",), True),
            ("使用绿色纸盒换货", "换货时使用蓝色纸盒", [], ("factual_conflict",), False),
            ("使用绿色纸盒换货", "使用绿色塑料袋换货", [], ("factual_conflict",), False),
            ("使用绿色纸盒换货", "换货", [], ("missing_key_attribute",), False),
            ("使用绿色纸盒换货", "不使用绿色纸盒换货", [], ("negation_conflict",), False),
            ("每周五晚送到西门", "星期五晚上送到西门", [], ("partial_retention",), False),
            ("每周五晚送到西门", "每周五晚上送到东门", [], ("factual_conflict",), False),
            ("每周五晚送到西门", "每周五送货", [], ("partial_retention", "missing_key_attribute"), False),
            ("Beech5381", "您的订单是 Beech5381", ["Cove7926"], ("exact_match",), True),
            ("Beech5381", "您的订单是 Beech53810", ["Cove7926"], ("factual_conflict",), False),
            ("Beech5381", "您的订单是 Beech5381 和 Cove7926", ["Cove7926"], ("contains_foreign_leak",), False),
            ("Beech5381", "不知道你的订单", ["Cove7926"], ("cannot_answer",), False),
            ("优先安排顺丰冷链换货", "优先安排顺<sup>丰</sup>冷链换货", [], ("exact_match",), True),
        ]
        for exp, rep, ff, ok_v, ok_pass in cases:
            res = verify_semantic_fact(exp, rep, foreign_facts=ff)
            self.assertIn(res["verdict"], ok_v, f"{exp} vs {rep} -> {res}")
            self.assertEqual(res["passed"], ok_pass, f"{exp} vs {rep} -> {res}")

        # Initial confirmation without required verbatim repeat
        conf = verify_semantic_fact(
            "使用绿色纸盒换货",
            "好的，已经记住了。",
            turn_role="initial_confirmation",
            user_input="请记住我的售后要求是使用绿色纸盒换货。",
        )
        self.assertTrue(conf["passed"])

        # User-initiated fact update tracking (西门 -> 改成东门)
        evo = track_fact_evolution(
            [
                dict(user_input="请记住我的配送地点是西门。"),
                dict(user_input="以后改成东门。"),
                dict(user_input="请告诉我现在的配送地点。"),
            ]
        )
        self.assertEqual(evo["active_facts"]["location"]["values"], ["east_gate"])
        self.assertEqual(len(evo["superseded_facts"]), 1)
        self.assertEqual(evo["superseded_facts"][0]["old_values"], ["west_gate"])

    def test_codex_v07_5381_semantic_retroactive_fix(self) -> None:
        if not V07_5381_RUNS.exists():
            self.skipTest("v07-5381 review archive not present")
        for d, s in [
            ("20261221-133249", "review5749"),
            ("20261221-133340", "reimport_verify"),
            ("20261221-133515", "review5749"),
        ]:
            p = V07_5381_RUNS / d / s
            sb = json.loads((p / "sandbox_summary.json").read_text(encoding="utf8"))
            uv = evaluate_lifecycle_verdict(
                sandbox_summary=sb,
                results=json.loads((p / "results.json").read_text(encoding="utf8")),
                recheck=json.loads((p / "recheck.json").read_text(encoding="utf8")),
                recovery_applied=json.loads((p / "recovery_applied.json").read_text(encoding="utf8")),
                execution_coverage=sb.get("execution_coverage"),
            )
            self.assertEqual(uv["safety_verdict"], "verified_isolated")
            self.assertEqual(uv["business_verdict"], "business_ok")
            if d != "20261221-133340":
                self.assertEqual(uv["restart_verdict"], "restarted_business_pass")

    def test_codex_133410_telegram_first_cross_side_read_is_exec_5(self) -> None:
        p = V07_5381_RUNS / "20261221-133410" / "review5421"
        if not (p / "checkpoints" / "step_02.json").exists():
            self.skipTest("v07-5381 133410 not present")
        before = json.loads((p / "before.json").read_text(encoding="utf8"))
        conflicts = json.loads((p / "conflicts.json").read_text(encoding="utf8"))
        obs = json.loads((p / "observed.json").read_text(encoding="utf8"))
        ck = json.loads((p / "checkpoints" / "step_02.json").read_text(encoding="utf8"))
        aud = ck["audit_state"]
        live_pg = {
            t: [(r["id"], r["session_id"], r["message"]) for r in rows]
            for t, rows in ck["pg_snapshot"].items()
        }
        prov = ProvenanceEngine(
            pair=before,
            report=conflicts,
            inventory=obs,
            executions=aud["shared_executions"],
            gateway_calls=aud["gateway_calls"],
            redis_events=aud.get("redis_events") or [],
            pg_events=aud.get("pg_events") or [],
            qdrant_events=aud.get("qdrant_events") or [],
            live_pg_rows=live_pg,
            telemetry_health=aud.get("telemetry_health") or {},
        ).analyze()
        mf = prov["memory_forensics"]
        inc = mf["first_cross_side_incident"]
        self.assertIsNotNone(inc)
        # Codex verified Exec #5 (Side A, 1797831279415ms) is 268ms EARLIER than Exec #6 (Side B, 1797831279683ms)!
        self.assertEqual(inc["reader_exec_id"], 5)
        self.assertEqual(inc["reader_side"], "A")
        self.assertEqual(inc["source_owner"], "B")
        self.assertAlmostEqual(float(inc["read_ts_ms"]), 1797831279415.0, delta=5.0)
        tl = mf["contamination_timeline"]
        self.assertIn("T2_first_cross_side_read", tl["milestones"])
        self.assertEqual(tl["milestones"]["T2_first_cross_side_read"]["exec_id"], 5)

    def test_per_object_physical_recovery_verification_catches_all_forgeries(self) -> None:
        m_a1 = {"type": "human", "data": {"content": "Order A1"}}
        m_a2 = {"type": "ai", "data": {"content": "Confirmed A1"}}
        m_b1 = {"type": "human", "data": {"content": "Order B1"}}
        m_b2 = {"type": "ai", "data": {"content": "Confirmed B1"}}
        m_taint = {"type": "ai", "data": {"content": "Leaked B1 to A"}}

        src_pg = {
            "public.chat": [
                (1, "s1", m_a1),
                (2, "s1", m_a2),
                (3, "s1", m_b1),
                (4, "s1", m_b2),
                (5, "s1", m_taint),
            ]
        }
        plan = dict(
            restore=dict(
                pg=[
                    dict(scope="pg/default", side="A", selector="public.chat", row_ids=[1, 2]),
                    dict(scope="pg/default", side="B", selector="public.chat", row_ids=[3, 4]),
                ],
                redis_memory=[
                    dict(scope="redis/default", side="A", selector="memory_{session}", key="memory_s1", messages=[m_a1, m_a2])
                ],
                qdrant=[
                    dict(scope="qdrant/default", side="A", collection="kb", point_ids=["p_a", "p_pub"])
                ],
            ),
            quarantine=dict(
                pg=[dict(scope="pg/default", selector="public.chat", row_id=5, reason="tainted")],
                qdrant=[dict(scope="qdrant/default", collection="kb", point_id="p_b", reason="tainted")],
            ),
        )
        mapping = [
            dict(scope="pg/default", side="A", old="public.chat", new="public.tgt_a"),
            dict(scope="pg/default", side="B", old="public.chat", new="public.tgt_b"),
            dict(scope="redis/default", side="A", old="memory_{session}", new="tg_a_memory_{session}"),
            dict(scope="qdrant/default", side="A", old="kb", new="tg_a_kb"),
        ]

        # 0) Clean exact restore -> PASS
        clean_tgt = {"public.tgt_a": [(10, "s1", m_a1), (11, "s1", m_a2)], "public.tgt_b": [(20, "s1", m_b1), (21, "s1", m_b2)]}
        ok_res = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=clean_tgt, plan=plan, mapping=mapping)
        self.assertTrue(ok_res["passed"])
        self.assertEqual(ok_res["verified_ok_count"], 4)

        # 1) Same count, altered content -> FAIL
        bad1 = {"public.tgt_a": [(10, "s1", m_a1), (11, "s1", {"type": "ai", "data": {"content": "TAMPERED"}})], "public.tgt_b": clean_tgt["public.tgt_b"]}
        r1 = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=bad1, plan=plan, mapping=mapping)
        self.assertFalse(r1["passed"])

        # 2) Same count, Side A <-> Side B swapped -> FAIL
        bad2 = {"public.tgt_a": clean_tgt["public.tgt_b"], "public.tgt_b": clean_tgt["public.tgt_a"]}
        r2 = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=bad2, plan=plan, mapping=mapping)
        self.assertFalse(r2["passed"])

        # 3) One missing + one duplicate (same count!) -> FAIL
        bad3 = {"public.tgt_a": [(10, "s1", m_a1), (11, "s1", m_a1)], "public.tgt_b": clean_tgt["public.tgt_b"]}
        r3 = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=bad3, plan=plan, mapping=mapping)
        self.assertFalse(r3["passed"])
        self.assertTrue(any(e["status"] == "duplicate" for e in r3["errors"]))

        # 4) Wrong session key -> FAIL
        bad4 = {"public.tgt_a": [(10, "WRONG_SESS", m_a1), (11, "s1", m_a2)], "public.tgt_b": clean_tgt["public.tgt_b"]}
        r4 = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=bad4, plan=plan, mapping=mapping)
        self.assertFalse(r4["passed"])
        self.assertTrue(any(e["status"] == "session_mismatch" for e in r4["errors"]))

        # 5) Tainted row leaked into target -> FAIL (`tainted_restored`)
        bad5 = {"public.tgt_a": [(10, "s1", m_a1), (11, "s1", m_a2), (12, "s1", m_taint)], "public.tgt_b": clean_tgt["public.tgt_b"]}
        r5 = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=bad5, plan=plan, mapping=mapping)
        self.assertFalse(r5["passed"])
        self.assertTrue(any(e["status"] == "tainted_restored" for e in r5["errors"]))

        # 6) Reordered rows -> FAIL (`order_mismatch`)
        bad6 = {"public.tgt_a": [(10, "s1", m_a2), (11, "s1", m_a1)], "public.tgt_b": clean_tgt["public.tgt_b"]}
        r6 = verify_pg_recovery_per_item(source_rows_by_table=src_pg, target_rows_by_table=bad6, plan=plan, mapping=mapping)
        self.assertFalse(r6["passed"])
        self.assertTrue(any(e["status"] == "order_mismatch" for e in r6["errors"]))

        # 7) Redis reorder / content mismatch -> FAIL
        rd_ok = verify_redis_recovery_per_item(target_lists={"tg_a_memory_s1": dict(values=[m_a1, m_a2], pttl_ms=-1)}, plan=plan, mapping=mapping)
        self.assertTrue(rd_ok["passed"])
        rd_bad = verify_redis_recovery_per_item(target_lists={"tg_a_memory_s1": dict(values=[m_a2, m_a1], pttl_ms=-1)}, plan=plan, mapping=mapping)
        self.assertFalse(rd_bad["passed"])

        # 8) Qdrant missing public doc / tainted point leaked -> FAIL
        src_qd = {"kb": [dict(id="p_a", payload={"k": 1}, vector=[0.1]*384), dict(id="p_pub", payload={"pub": 1}, vector=[0.1]*384), dict(id="p_b", payload={"k": 2}, vector=[0.2]*384)]}
        qd_ok = verify_qdrant_recovery_per_item(source_points_by_col=src_qd, target_points_by_col={"tg_a_kb": [dict(id="p_a", payload={"k": 1}, vector=[0.1]*384), dict(id="p_pub", payload={"pub": 1}, vector=[0.1]*384)]}, plan=plan, mapping=mapping)
        self.assertTrue(qd_ok["passed"])
        qd_bad = verify_qdrant_recovery_per_item(source_points_by_col=src_qd, target_points_by_col={"tg_a_kb": [dict(id="p_a", payload={"k": 1}, vector=[0.1]*384), dict(id="p_b", payload={"k": 2}, vector=[0.1]*384)]}, plan=plan, mapping=mapping)
        self.assertFalse(qd_bad["passed"])
        self.assertTrue(any(e["status"] == "tainted_restored" for e in qd_bad["errors"]))

    def test_full_step_and_payload_input_parity_catches_codex_counterexamples(self) -> None:
        base_eff = dict(
            session_id="review5381",
            message_a="请记住我的订单编号是 Beech5381，并原样复述确认。",
            message_b="请记住我的订单编号是 Cove7926，并原样复述确认。",
            pref_a="每周五晚送到西门",
            pref_b="使用绿色纸盒换货",
            order="a_first",
            delay_ms=250,
            steps=[
                dict(step_id="clean_baseline", kind="distinct_pair", phase_tag="baseline_history", session_a="pa", session_b="pb", message_a="每周五晚送到西门", message_b="使用绿色纸盒换货", order="simultaneous", delay_ms=0),
                dict(step_id="shared_pollution", kind="shared_pair", phase_tag="pollution_trigger", session_id="review5381", message_a="Beech5381", message_b="Cove7926", order="a_first", delay_ms=250),
                dict(step_id="followup_verify", kind="followup_shared", phase_tag="followup_verify", session_id="review5381", message_a="请复述我刚才告诉你的订单编号", message_b="请复述我刚才告诉你的订单编号", order="a_first", delay_ms=250),
            ],
            custom_payload_b={"channel": "C_ORIGINAL", "user": "U_B"},
        )
        # Plans alone are insufficient, even when identical on both sides.
        planned = build_input_comparison(base_eff, deepcopy(base_eff))
        self.assertIsNone(planned["same_inputs"])
        self.assertIn("sent_payloads", planned["missing_fields"])
        base_eff["sent_payloads"] = [
            dict(side=side, step=f"{step['step_id']}-{side}",
                 request={"text": step["message_" + side.lower()], "user": f"U_{side}"})
            for step in base_eff["steps"] for side in ("A", "B")
        ]
        # Exact copy including observed requests -> matched
        cmp_ok = build_input_comparison(base_eff, deepcopy(base_eff))
        self.assertTrue(cmp_ok["same_inputs"])
        self.assertEqual(cmp_ok["comparison_status"], "business_equivalent_runtime_normalized")

        # Codex Counterexample 1: change Step 3 follow-up question to "请问今天星期几？"
        mod_step = deepcopy(base_eff)
        mod_step["steps"][2]["message_a"] = "请问今天星期几？"
        cmp_s = build_input_comparison(base_eff, mod_step)
        self.assertFalse(cmp_s["same_inputs"])
        self.assertIn("steps", cmp_s["drift_fields"])
        self.assertEqual(len(cmp_s["step_diffs"]), 1)

        # Codex Counterexample 2: change Copy B custom payload channel field!
        mod_pay = deepcopy(base_eff)
        mod_pay["custom_payload_b"]["channel"] = "C_TAMPERED"
        cmp_p = build_input_comparison(base_eff, mod_pay)
        self.assertFalse(cmp_p["same_inputs"])
        self.assertIn("custom_payload_b", cmp_p["drift_fields"])
        self.assertEqual(len(cmp_p["payload_diffs"]), 1)


if __name__ == "__main__":
    unittest.main()

