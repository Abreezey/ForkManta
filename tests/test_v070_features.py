"""Unit & regression tests for ForkManta v0.7.0 core capabilities."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from forkmanta import __version__
from forkmanta.export.reimport_verifier import (
    build_input_comparison,
    extract_parent_effective_inputs,
)
from forkmanta.generic.coverage import analyze_execution_coverage
from forkmanta.identity.resolver import evaluate_n8n_expression, extract_platform_identity
from forkmanta.provenance.engine import ProvenanceEngine
from forkmanta.runtime.checkpoint import _apply_human_overrides_to_plan


REPO_ROOT = Path(__file__).resolve().parents[2]
V06_9438_RUNS = (
    REPO_ROOT
    / "control_code"
    / "forkmanta"
    / "sdk_review"
    / "v06-9438"
    / "home"
    / "runtime"
    / "runs"
)


class TestV070Capabilities(unittest.TestCase):
    def test_version_is_070(self) -> None:
        import re
        nums = tuple(int(x) for x in re.findall(r"\d+", __version__)[:3])
        self.assertGreaterEqual(nums, (0, 7, 0))

    def test_restricted_expression_evaluator_cross_platform_and_safe(self) -> None:
        # 1) Telegram composite expression
        res_tg = evaluate_n8n_expression(
            "={{ $json.message.from.id + '_lead_enrichment' }}",
            current_json={"message": {"from": {"id": 318066}, "chat": {"id": 318066}, "text": "hi"}},
        )
        self.assertTrue(res_tg["ok"])
        self.assertEqual(res_tg["value"], "318066_lead_enrichment")

        # 2) Slack node-referenced thread_ts expression
        res_sl = evaluate_n8n_expression(
            "={{ $('On Message Received').item.json.thread_ts }}",
            node_outputs={"On Message Received": {"thread_ts": "1710014143.001", "user": "U_TEST_A"}},
        )
        self.assertTrue(res_sl["ok"])
        self.assertEqual(res_sl["value"], "1710014143.001")

        # 3) Webhook multi-field concatenation + template literal + nullish fallback
        res_wh = evaluate_n8n_expression(
            "={{ $json.body.customerId + ':' + ($json.body.conversationId ?? 'default') }}",
            current_json={"body": {"customerId": "cust_42"}},
        )
        self.assertTrue(res_wh["ok"])
        self.assertEqual(res_wh["value"], "cust_42:default")

        res_tpl = evaluate_n8n_expression(
            "={{ `${$json.user}_${$json.room}` }}",
            current_json={"user": "alice", "room": "r7"},
        )
        self.assertTrue(res_tpl["ok"])
        self.assertEqual(res_tpl["value"], "alice_r7")

        # 4) Unsafe / arbitrary code MUST NOT execute and must remain unresolved
        res_unsafe = evaluate_n8n_expression(
            "={{ require('child_process').execSync('echo pwned') }}",
            current_json={},
        )
        self.assertFalse(res_unsafe["ok"])

        # 5) Platform identity extraction (Slack & Telegram)
        sl_id = extract_platform_identity(
            "slack",
            {"user": "U_A", "channel": "C_1", "thread_ts": "1710014143.001", "ts": "1710014145.001", "text": "hello"},
        )
        self.assertEqual(sl_id["platform"], "slack")
        self.assertEqual(sl_id["thread_id"], "1710014143.001")
        self.assertEqual(sl_id["user_id"], "U_A")

    def test_untouched_codex_slack_5749_retroactive_forensics_and_human_override(self) -> None:
        base_dir = V06_9438_RUNS / "20261221-114305" / "slack9438"
        ckpt_path = base_dir / "checkpoints" / "step_02.json"
        if not ckpt_path.exists():
            self.skipTest("Historical v06-9438 checkpoint not present in checkout")

        before = json.loads((base_dir / "before.json").read_text(encoding="utf8"))
        conflicts = json.loads((base_dir / "conflicts.json").read_text(encoding="utf8"))
        obs = json.loads((base_dir / "observed.json").read_text(encoding="utf8"))
        ck = json.loads(ckpt_path.read_text(encoding="utf8"))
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

        plan = prov["recovery_plan"]
        restore_map = {b["side"]: b["row_ids"] for b in plan["restore"]["pg"]}
        self.assertEqual(restore_map.get("A"), [3, 4, 5, 6])
        self.assertEqual(restore_map.get("B"), [1, 2, 7, 8])
        self.assertEqual(len(plan["quarantine"]["pg"]), 4)

        forensics = prov["memory_forensics"]
        self.assertEqual(forensics["summary"]["total"], 12)
        self.assertEqual(forensics["summary"]["restore_a"], 4)
        self.assertEqual(forensics["summary"]["restore_b"], 4)
        self.assertEqual(forensics["summary"]["ambiguous"], 2)
        self.assertEqual(forensics["summary"]["tainted_derived"], 2)
        self.assertEqual(forensics["summary"]["human_overridden"], 0)
        self.assertIsNotNone(forensics["first_cross_side_incident"])
        # v0.8.0 real-timestamp ordering: Exec #5 (Side A) read Side B's row_7 earlier than Exec #6 read row_5!
        self.assertIn(
            forensics["first_cross_side_incident"]["source_record_id"],
            ("pg:public.chat_histories:row_7", "pg:public.chat_histories:row_5"),
        )
        self.assertEqual(forensics["first_cross_side_incident"]["reader_exec_id"], 5)

        # Now apply explicit human review overrides on the 2 ambiguous rows (9 & 10)
        ov_res = _apply_human_overrides_to_plan(
            plan=plan,
            forensics=forensics,
            human_overrides={
                "pg:public.chat_histories:row_9": "assign-A",
                "pg:public.chat_histories:row_10": "assign-B",
            },
            report=conflicts,
        )
        self.assertEqual(ov_res["count"], 2)
        restore_map2 = {b["side"]: b["row_ids"] for b in plan["restore"]["pg"]}
        self.assertIn(9, restore_map2["A"])
        self.assertIn(10, restore_map2["B"])
        self.assertEqual(len(plan["quarantine"]["pg"]), 2)
        self.assertEqual(forensics["summary"]["human_overridden"], 2)
        rec9 = next(r for r in forensics["records"] if r["record_id"] == "pg:public.chat_histories:row_9")
        self.assertEqual(rec9["decision_source"], "human_override")
        self.assertEqual(rec9["human_override"], "assign-A")

    def test_honest_non_bypassed_coverage_on_codex_114305(self) -> None:
        base_dir = V06_9438_RUNS / "20261221-114305" / "slack9438"
        if not (base_dir / "execution_coverage.json").exists():
            self.skipTest("Historical v06-9438 coverage not present in checkout")

        orig = json.loads((base_dir / "workflow_original.json").read_text(encoding="utf8"))
        adapt = json.loads((base_dir / "adaptation_report.json").read_text(encoding="utf8"))
        schema = json.loads((base_dir / "input_schema.json").read_text(encoding="utf8"))
        old_cov = json.loads((base_dir / "execution_coverage.json").read_text(encoding="utf8"))

        new_cov = analyze_execution_coverage(
            original_workflow=orig,
            adaptation_report=adapt,
            input_schema=schema,
            chat_calls_count=old_cov["llm_coverage"]["chat_calls"],
            pg_rows_observed=old_cov["resource_access_coverage"]["postgres_rows"],
            pre_extracted_executions=old_cov["executions"],
        )
        self.assertEqual(new_cov["executed_non_bypassed_count"], 5)
        self.assertEqual(new_cov["active_non_bypassed_total"], 6)
        self.assertEqual(new_cov["node_coverage_ratio"], 0.833)
        self.assertEqual(set(new_cov["bypassed_passthrough_nodes"]), {"Send Reply", "Set Thinking Status"})
        self.assertEqual(new_cov["skipped_original_nodes"], ["NoOp"])

    def test_effective_input_parity_detects_codex_drift_and_match(self) -> None:
        p_orig = V06_9438_RUNS / "20261221-114305" / "slack9438"
        p_drift = V06_9438_RUNS / "20261221-114332" / "reimport_verify"
        p_match = V06_9438_RUNS / "20261221-114821" / "matched9438"
        if not (p_orig.exists() and p_drift.exists() and p_match.exists()):
            self.skipTest("Historical v06-9438 runs not present in checkout")

        eff_orig = extract_parent_effective_inputs(p_orig)
        self.assertIsNotNone(eff_orig)
        self.assertEqual(eff_orig["session_id"], "review9438")
        self.assertIn("Birch9438", eff_orig["message_a"])
        self.assertIn("Moss2716", eff_orig["message_b"])

        cmp_drift = build_input_comparison(eff_orig, extract_parent_effective_inputs(p_drift))
        self.assertFalse(cmp_drift["same_inputs"])
        self.assertIn("session_id", cmp_drift["drift_fields"])

        cmp_match = build_input_comparison(eff_orig, extract_parent_effective_inputs(p_match))
        self.assertTrue(cmp_match["same_inputs"])
        self.assertEqual(cmp_match["drift_fields"], [])


if __name__ == "__main__":
    unittest.main()
