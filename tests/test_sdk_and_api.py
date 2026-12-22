"""Standalone SDK, CLI, and FastAPI backend integration tests for ForkManta."""
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from forkmanta import __version__, analyze_workflow_pair, verify_experiment_dir
from forkmanta.cli.main import main as cli_main
from forkmanta.server.app import create_app


SAMPLE_WORKFLOW_PAIR = {
    "A": {
        "name": "Support Agent Original",
        "nodes": [
            {"name": "Chat Trigger", "type": "@n8n/n8n-nodes-langchain.chatTrigger", "parameters": {}},
            {"name": "DeepSeek Chat", "type": "@n8n/n8n-nodes-langchain.lmChatOpenAi", "parameters": {}},
            {"name": "Redis Chat Memory", "type": "@n8n/n8n-nodes-langchain.memoryRedisChat", "parameters": {"sessionIdType": "customKey", "sessionKey": "={{ `support_${$json.sessionId}` }}"}},
            {"name": "Knowledge Vector Store", "type": "@n8n/n8n-nodes-langchain.vectorStoreQdrant", "parameters": {"mode": "retrieve-as-tool", "qdrantCollection": {"value": "support_kb_prod"}}},
            {"name": "Dynamic Lookup", "type": "n8n-nodes-base.redisTool", "parameters": {"operation": "set", "key": "={{ $fromAI('target_key') }}"}},
        ],
    },
    "B": {
        "name": "Support Agent Staging Copy",
        "nodes": [
            {"name": "Chat Trigger", "type": "@n8n/n8n-nodes-langchain.chatTrigger", "parameters": {}},
            {"name": "DeepSeek Chat", "type": "@n8n/n8n-nodes-langchain.lmChatOpenAi", "parameters": {}},
            {"name": "Redis Chat Memory", "type": "@n8n/n8n-nodes-langchain.memoryRedisChat", "parameters": {"sessionIdType": "customKey", "sessionKey": "={{ `support_${$json.sessionId}` }}"}},
            {"name": "Knowledge Vector Store", "type": "@n8n/n8n-nodes-langchain.vectorStoreQdrant", "parameters": {"mode": "retrieve-as-tool", "qdrantCollection": {"value": "support_kb_prod"}}},
            {"name": "Dynamic Lookup", "type": "n8n-nodes-base.redisTool", "parameters": {"operation": "set", "key": "={{ $fromAI('target_key') }}"}},
        ],
    },
}


class ForkMantaSdkAndApiTests(unittest.TestCase):
    def test_sdk_standalone_discovery_and_unresolved_flagging(self):
        self.assertTrue(__version__)
        res = analyze_workflow_pair(SAMPLE_WORKFLOW_PAIR, inventory={})
        self.assertFalse(res["inventory_complete"])
        keys = {g["key"]: g["policy"] for g in res["shared"]}
        self.assertIn("support_{session}", keys)
        self.assertIn("support_kb_prod", keys)
        self.assertTrue(len(res["unresolved"]) >= 2)  # $fromAI dynamic key on both A and B

    def test_cli_discover_graph_plan_on_standalone_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf_path = Path(tmp) / "pair.json"
            wf_path.write_text(json.dumps(SAMPLE_WORKFLOW_PAIR), encoding="utf8")
            graph_out = Path(tmp) / "graph.json"
            self.assertEqual(cli_main(["discover", str(wf_path)]), 0)
            self.assertEqual(cli_main(["graph", str(wf_path), "-o", str(graph_out)]), 0)
            g = json.loads(graph_out.read_text(encoding="utf8"))
            self.assertEqual(g["schema"], "forkmanta.graph/v2")
            self.assertTrue(len(g["nodes"]) >= 6)
            self.assertEqual(cli_main(["plan", str(wf_path)]), 0)

    def test_fastapi_endpoints_import_branch_and_real_runs(self):
        sibling_runs = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "runs"
        runs_dirs = [sibling_runs] if sibling_runs.exists() else []
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(runs_dirs=runs_dirs, workspace_home=tmp)
            client = TestClient(app)

            r_h = client.get("/api/health")
            self.assertEqual(r_h.status_code, 200)
            self.assertTrue(r_h.json()["production_write_disabled"])

            # Import workflow pair JSON via API
            r_imp = client.post("/api/experiments/import-json", json={"title": "Demo Support Pair", "workflows": SAMPLE_WORKFLOW_PAIR})
            self.assertEqual(r_imp.status_code, 200)
            exp_id = r_imp.json()["experiment_id"]
            detail = r_imp.json()["detail"]
            self.assertEqual(detail["summary"]["reality_mode"], "static_analysis")
            self.assertEqual(detail["verification"]["overall_status"], "NOT_VERIFIED")
            self.assertEqual(len(detail["remediation"]["options"]), 7)

            # Create counterfactual branch and verify persistence
            r_br = client.post(
                f"/api/experiments/{exp_id}/branches",
                json={"title": "仅隔离知识库分支", "strategy_id": "split_vector_only", "note": "对比历史记忆影响"},
            )
            self.assertEqual(r_br.status_code, 200)
            self.assertEqual(len(r_br.json()["branches"]), 1)

            # Export markdown report
            r_md = client.get(f"/api/experiments/{exp_id}/export?format=markdown")
            self.assertEqual(r_md.status_code, 200)
            self.assertIn("ForkManta", r_md.text)

            # If real runs exist alongside, verify all 5 featured cases (incl. bundled counterfactual showcase) load cleanly!
            if runs_dirs:
                r_cases = client.get("/api/cases")
                self.assertEqual(r_cases.status_code, 200)
                cases = r_cases.json()["cases"]
                self.assertEqual(len(cases), 5)
                for c in cases:
                    self.assertTrue(c["available"], f"Featured case unavailable: {c['case_key']}")
                    r_d = client.get(f"/api/experiments/{c['experiment_id']}")
                    self.assertEqual(r_d.status_code, 200)
                    body = r_d.json()
                    self.assertEqual(body["graph"]["schema"], "forkmanta.graph/v2")
                    self.assertTrue(len(body["graph"]["nodes"]) >= 4)
                    self.assertTrue(len(body["graph"]["timeline"]) >= 4)

    def test_item_level_recovery_receipt_and_gt_audit_verification(self):
        """REVIEW-0.2.0: same-count forged PG IDs [999999,...], wrong side='Z', or wrong gt_audit MUST FAIL."""
        import shutil
        d55 = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "runs" / "20261220-142600" / "5508"
        if not d55.exists():
            self.skipTest("142600/5508 not present")
        with tempfile.TemporaryDirectory() as tmp:
            run_tmp = Path(tmp) / "run"
            t_tmp = run_tmp / "5508"
            shutil.copytree(d55, t_tmp)
            if (d55.parent / "calls.jsonl").exists():
                shutil.copy2(d55.parent / "calls.jsonl", run_tmp / "calls.jsonl")

            # Clean baseline passes
            self.assertEqual(verify_experiment_dir(t_tmp)["overall_status"], "PASS")

            # Codex counterexample: forged same-length row_ids + side='Z'
            ap = json.loads((t_tmp / "recovery_applied.json").read_text(encoding="utf8"))
            for rec in ap.get("pg") or []:
                rec["side"] = "Z"
                rec["restored_rows"] = [999999 + i for i in range(len(rec.get("restored_rows") or []))]
            (t_tmp / "recovery_applied.json").write_text(json.dumps(ap), encoding="utf8")
            v_bad = verify_experiment_dir(t_tmp)
            self.assertEqual(v_bad["overall_status"], "FAIL")
            self.assertEqual(v_bad["dimensions"]["recovery"]["status"], "FAIL")

            # Wrong ground_truth_audit workflow_ids
            shutil.copy2(d55 / "recovery_applied.json", t_tmp / "recovery_applied.json")
            gta = json.loads((t_tmp / "ground_truth_audit.json").read_text(encoding="utf8"))
            gta["workflow_ids"] = {"A": "FAKE_A", "B": "FAKE_B"}
            (t_tmp / "ground_truth_audit.json").write_text(json.dumps(gta), encoding="utf8")
            v_gt = verify_experiment_dir(t_tmp)
            self.assertEqual(v_gt["overall_status"], "FAIL")
            self.assertEqual(v_gt["dimensions"]["attribution"]["status"], "FAIL")

    def test_v030_hero_jobs_tokens_and_standalone_ui_routes(self):
        from forkmanta.server.sandbox_worker import extract_distinctive_tokens

        ta, tb = extract_distinctive_tokens(
            "请记住我的订单编号是 Apple123，并原样复述确认。",
            "请记住我的订单编号是 Orange456，并原样复述确认。",
        )
        self.assertIn("Apple123", ta)
        self.assertIn("Orange456", tb)
        self.assertNotIn("Orange456", ta)

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(workspace_home=tmp)
            client = TestClient(app)

            r_home = client.get("/")
            self.assertEqual(r_home.status_code, 200)
            self.assertIn('<div id="root">', r_home.text)

            r_hero = client.get("/api/hero")
            self.assertEqual(r_hero.status_code, 200)
            hero = r_hero.json()
            self.assertTrue(hero["available"])
            self.assertEqual(hero["shared"]["a_n8n_status"], "success")

            r_jobs = client.get("/api/live/jobs")
            self.assertEqual(r_jobs.status_code, 200)
            self.assertIn("jobs", r_jobs.json())

    def test_v040_codex_attribution_tampering_counterexamples(self):
        """REVIEW-0.3.0: del workflow_ids['B'] and pg[].row_id=999999 MUST FAIL on 142600/5508 & 182507/5508."""
        import shutil

        base_runs = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "runs"
        for run_id in ("20261220-142600", "20261220-182507"):
            d55 = base_runs / run_id / "5508"
            if not d55.exists():
                continue
            with tempfile.TemporaryDirectory() as tmp:
                run_tmp = Path(tmp) / "run"
                t_tmp = run_tmp / "5508"
                shutil.copytree(d55, t_tmp)
                if (d55.parent / "calls.jsonl").exists():
                    shutil.copy2(d55.parent / "calls.jsonl", run_tmp / "calls.jsonl")

                # Clean original passes
                self.assertEqual(verify_experiment_dir(t_tmp)["dimensions"]["attribution"]["status"], "PASS")

                # Attack 1: delete workflow_ids['B']
                gta = json.loads((t_tmp / "ground_truth_audit.json").read_text(encoding="utf8"))
                gta["workflow_ids"].pop("B", None)
                (t_tmp / "ground_truth_audit.json").write_text(json.dumps(gta), encoding="utf8")
                v1 = verify_experiment_dir(t_tmp)
                self.assertEqual(v1["overall_status"], "FAIL", f"{run_id}: del workflow_ids['B'] must FAIL")
                self.assertEqual(v1["dimensions"]["attribution"]["status"], "FAIL")

                # Attack 2: replace all pg[].row_id with 999999
                shutil.copy2(d55 / "ground_truth_audit.json", t_tmp / "ground_truth_audit.json")
                gta2 = json.loads((t_tmp / "ground_truth_audit.json").read_text(encoding="utf8"))
                for row in gta2.get("pg") or []:
                    row["row_id"] = 999999
                (t_tmp / "ground_truth_audit.json").write_text(json.dumps(gta2), encoding="utf8")
                v2 = verify_experiment_dir(t_tmp)
                self.assertEqual(v2["overall_status"], "FAIL", f"{run_id}: pg row_id=999999 must FAIL")
                self.assertEqual(v2["dimensions"]["attribution"]["status"], "FAIL")

    def test_v040_unified_verdict_fixes_184252_and_184120_and_selective_recovery(self):
        """Verify unified lifecycle verdict on real Codex runs (184252, 184120) and new v0.4.0 Branch 5 (195418)."""
        base_runs = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "runs"

        # 1) Codex 184252: initial clean, follow-up leaked Maple8452 on A & contaminated B context with Orchid6137!
        d_184252 = base_runs / "20261220-184252" / "8238"
        if d_184252.exists():
            uv = verify_experiment_dir(d_184252)["unified_verdict"]
            self.assertEqual(uv["safety_verdict"], "output_leaked")
            self.assertEqual(uv["business_verdict"], "business_degraded")
            self.assertTrue(uv["context_contaminated"])
            self.assertTrue(uv["stage_flags"]["followup_leak"])
            b_foll = [t for t in uv["stages"]["followup"] if t["side"] == "B"]
            self.assertTrue(b_foll and "Orchid6137" in b_foll[0]["foreign_in_context"])

        # 2) Codex 184120: preventive pre-isolation (restored=0) + n8n restart without post-restart calls!
        d_184120 = base_runs / "20261220-184120" / "8238"
        if d_184120.exists():
            uv2 = verify_experiment_dir(d_184120)["unified_verdict"]
            self.assertEqual(uv2["recovery_kind"], "preventive_isolation")
            self.assertEqual(uv2["restart_verdict"], "restarted_unverified")

        # 3) v0.4.0 real post-pollution selective recovery + real n8n restart verification (195418)
        d_195418 = base_runs / "20261220-195418" / "8238"
        if d_195418.exists():
            uv3 = verify_experiment_dir(d_195418)["unified_verdict"]
            self.assertEqual(uv3["recovery_kind"], "post_pollution_selective_recovery")
            self.assertEqual(uv3["restored_count"], 8)
            self.assertEqual(uv3["safety_verdict"], "verified_isolated")
            self.assertEqual(uv3["business_verdict"], "business_ok")
            self.assertEqual(uv3["restart_verdict"], "restarted_business_pass")

    def test_v040_chinese_fact_extraction_and_live_control_and_branch_api(self):
        from forkmanta.core.verdict import extract_business_facts, strip_markdown_decorations
        from forkmanta.runtime.control import LiveControlChannel
        from forkmanta.runtime.doctor import run_runtime_doctor

        self.assertEqual(strip_markdown_decorations("您的订单是 **Orchid6137**。"), "您的订单是 Orchid6137。")
        fa, fb = extract_business_facts(
            "请记住我的配送偏好是工作日傍晚无接触放丰巢快递柜，并简短确认。",
            "请记住我的售后要求是发票抬头开具星辰科技有限公司，并简短确认。",
        )
        self.assertTrue(any("丰巢快递柜" in x for x in fa))
        self.assertTrue(any("星辰科技有限公司" in x for x in fb))

        doc = run_runtime_doctor()
        self.assertIn("ready_8238", doc)
        self.assertIn("checks", doc)
        self.assertNotIn("sk-", json.dumps(doc))

        with tempfile.TemporaryDirectory() as tmp:
            ctrl = LiveControlChannel(Path(tmp) / "ctrl.json")
            ctrl.send_command("pause")
            self.assertEqual(ctrl.read_state()["command"], "pause")
            ctrl.send_command("update_policy", policy_override={"strategy_id": "isolate_clear_history"})
            self.assertEqual(ctrl.consume_policy_override(), {"strategy_id": "isolate_clear_history"})
            ctrl.send_command("step")
            self.assertEqual(ctrl.read_state()["command"], "step")
            self.assertEqual(ctrl.read_state()["step_budget"], 1)
            ctrl.send_command("stop")
            self.assertTrue(ctrl.should_stop())

        sibling_runs = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta" / "runs"
        if (sibling_runs / "20261220-193607" / "8238").exists():
            with tempfile.TemporaryDirectory() as tmp:
                app = create_app(runs_dirs=[sibling_runs], workspace_home=tmp)
                client = TestClient(app)
                self.assertEqual(client.get("/api/runtime/doctor").status_code, 200)
                hero = client.get("/api/hero").json()
                self.assertTrue((hero.get("hidden_memory_story") or {}).get("available"))
                cmp_r = client.get("/api/experiments/20261220-193607__8238/branches/compare")
                self.assertEqual(cmp_r.status_code, 200)
                self.assertIn("tree", cmp_r.json())
                self.assertIn("recommendation", cmp_r.json())
                if (sibling_runs / "20261220-195418" / "8238").exists():
                    diff_r = client.get(
                        "/api/experiments/20261220-193607__8238/branches/graph-diff"
                        "?left=20261220-193607__8238&right=20261220-195418__8238"
                    )
                    self.assertEqual(diff_r.status_code, 200)
                    self.assertIn("memory_{session}", diff_r.json()["diff"]["resolved_shared_keys"])


if __name__ == "__main__":
    unittest.main()
