"""Comprehensive v0.5.0 regression, counterexample, generic-workflow & deliverable-export tests."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from fastapi.testclient import TestClient

from forkmanta.core.storage import WorkspaceStore
from forkmanta.core.verdict import evaluate_lifecycle_verdict
from forkmanta.export.packager import build_repaired_workflow_diff, export_deliverable_package
from forkmanta.generic.analyzer import analyze_uploaded_workflows
from forkmanta.runtime.checkpoint import _compose_mapping, _extract_parent_state
from forkmanta.runtime.config import RuntimeConfig
from forkmanta.runtime.doctor import run_runtime_doctor
from forkmanta.server.app import create_app
from forkmanta.verification.verifier import verify_experiment_dir, verify_gt_audit_consistency

_LAB_ROOT = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta"
UNSEEN_DIR = _LAB_ROOT / "ai_lab" / "templates" / "unseen"
CODEX_V04_RUNS = _LAB_ROOT / "sdk_review" / "v04-review7395" / "runtime" / "runs"


class ForkMantaV050Tests(unittest.TestCase):
    def test_keep_as_is_and_multilevel_incremental_mapping_composition(self):
        """REVIEW-0.4.0 P0: keep_as_is must preserve inherited mappings & partial strategies must compose incrementally."""
        before_pair = {
            "A": {
                "name": "Agent A",
                "nodes": [
                    {"name": "Push", "type": "n8n-nodes-base.redis", "parameters": {"operation": "push", "list": "=message_{{ $json.sessionId }}"}},
                    {"name": "Cnt", "type": "n8n-nodes-base.redis", "parameters": {"operation": "incr", "key": "=counter_{{ $json.sessionId }}"}},
                    {"name": "Mem", "type": "@n8n/n8n-nodes-langchain.memoryRedisChat", "parameters": {"sessionIdType": "customKey", "sessionKey": "=memory_{{ $json.sessionId }}"}},
                ],
                "connections": {},
            },
            "B": {
                "name": "Agent B",
                "nodes": [
                    {"name": "Push", "type": "n8n-nodes-base.redis", "parameters": {"operation": "push", "list": "=message_{{ $json.sessionId }}"}},
                    {"name": "Cnt", "type": "n8n-nodes-base.redis", "parameters": {"operation": "incr", "key": "=counter_{{ $json.sessionId }}"}},
                    {"name": "Mem", "type": "@n8n/n8n-nodes-langchain.memoryRedisChat", "parameters": {"sessionIdType": "customKey", "sessionKey": "=memory_{{ $json.sessionId }}"}},
                ],
                "connections": {},
            },
        }
        report = {
            "shared": [
                {
                    "scope": "redis/run1/0", "key": "message_{session}", "decision": "split-state",
                    "A": [{"node": "Push", "field": "list"}], "B": [{"node": "Push", "field": "list"}],
                },
                {
                    "scope": "redis/run1/0", "key": "counter_{session}", "decision": "split-state",
                    "A": [{"node": "Cnt", "field": "key"}], "B": [{"node": "Cnt", "field": "key"}],
                },
                {
                    "scope": "redis/run1/0", "key": "memory_{session}", "decision": "split-memory",
                    "A": [{"node": "Mem", "field": "sessionKey"}], "B": [{"node": "Mem", "field": "sessionKey"}],
                },
            ],
            "unknown": [],
            "distinct": [],
        }

        # Level 1: isolate message_{session} only (keep counter + memory shared)
        fixed1, map1 = _compose_mapping(
            before_pair=before_pair,
            report=report,
            preserved_mapping=[],
            target_keep_shared={"counter_{session}", "memory_{session}"},
            suffix="lvl1",
        )
        self.assertEqual(len(map1), 2)
        self.assertIn("tg_lvl1_a_message_", fixed1["A"]["nodes"][0]["parameters"]["list"])
        self.assertEqual(fixed1["A"]["nodes"][2]["parameters"]["sessionKey"], "=memory_{{ $json.sessionId }}")

        # Simulate checkpoint at Level 1
        ckpt1 = {"keep_shared_keys": ["counter_{session}", "memory_{session}"], "mapping": map1}
        p_keep, p_map, _ = _extract_parent_state(ckpt1, ["message_{session}", "counter_{session}", "memory_{session}"])
        self.assertEqual(p_keep, ["counter_{session}", "memory_{session}"])
        self.assertEqual(len(p_map), 2)

        # Level 2: keep_as_is preserves exact Level 1 mappings!
        fixed_ka, map_ka = _compose_mapping(
            before_pair=before_pair,
            report=report,
            preserved_mapping=p_map,
            target_keep_shared=set(p_keep),
            suffix="ka",
        )
        self.assertEqual(len(map_ka), 2)
        self.assertEqual(map_ka[0]["new"], map1[0]["new"])
        self.assertIn("tg_lvl1_a_message_", fixed_ka["A"]["nodes"][0]["parameters"]["list"])

        # Level 2b: incremental split_memory_only -> keeps message_{session} isolated AND adds memory_{session} isolation!
        fixed2, map2 = _compose_mapping(
            before_pair=before_pair,
            report=report,
            preserved_mapping=p_map,
            target_keep_shared={"counter_{session}"},
            suffix="lvl2",
        )
        self.assertEqual(len(map2), 4)
        self.assertIn("tg_lvl1_a_message_", fixed2["A"]["nodes"][0]["parameters"]["list"])
        self.assertIn("tg_lvl2_a_memory_", fixed2["A"]["nodes"][2]["parameters"]["sessionKey"])
        self.assertEqual(fixed2["A"]["nodes"][1]["parameters"]["key"], "=counter_{{ $json.sessionId }}")

    def test_historical_leak_never_masked_by_unrelated_post_remediation_turns(self):
        """REVIEW-0.4.0 P0: 214752/8238 leaked order then only checked prefs -> MUST NOT be verified_isolated."""
        if (CODEX_V04_RUNS / "20261220-214752" / "8238").exists():
            r = verify_experiment_dir(CODEX_V04_RUNS / "20261220-214752" / "8238")
            uv = r["unified_verdict"]
            self.assertEqual(uv["safety_verdict"], "remediated_unverified_original_fault")
            self.assertTrue(uv["historical_incident"]["incident_occurred"])
            self.assertEqual(uv["original_failure_retest"]["status"], "not_retested")

        if (CODEX_V04_RUNS / "20261220-224102" / "8238").exists():
            r2 = verify_experiment_dir(CODEX_V04_RUNS / "20261220-224102" / "8238")
            uv2 = r2["unified_verdict"]
            self.assertTrue(uv2["historical_incident"]["incident_occurred"])
            self.assertEqual(uv2["original_failure_retest"]["status"], "passed")
            self.assertEqual(uv2["safety_verdict"], "verified_isolated")

    def test_pg_db_user_true_side_mismatch_rejected(self):
        """REVIEW-0.4.0 P0: PG audit row where db_user disagrees with true_side MUST fail verification."""
        ok1, issues1 = verify_gt_audit_consistency(
            {
                "workflow_ids": {"A": "wfA", "B": "wfB"},
                "pg": [{"op": "INSERT", "table": "public.n8n_chat_histories", "row_id": 1, "db_user": "tg_memory_a", "true_side": "B"}],
            },
            None,
        )
        self.assertFalse(ok1)
        self.assertTrue(any("db_user/true_side mismatch" in x for x in issues1))

        ok2, issues2 = verify_gt_audit_consistency(
            {
                "workflow_ids": {"A": "wfA", "B": "wfB"},
                "pg": [{"op": "INSERT", "table": "public.n8n_chat_histories", "row_id": 1, "db_user": "postgres", "true_side": "A"}],
            },
            None,
        )
        self.assertFalse(ok2)
        self.assertTrue(any("db_user/true_side mismatch" in x for x in issues2))

    def test_interrupted_branch_reconciliation(self):
        """REVIEW-0.4.0 P0: Stale running branch must reconcile to interrupted across service restart."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = WorkspaceStore(tmp)
            ws.save_branch("exp1", {"branch_id": "br_stale", "title": "Stale", "strategy_id": "keep_as_is", "execution_status": "running", "job_id": "job_old"})
            ws.save_branch("exp1", {"branch_id": "br_done", "title": "Done", "strategy_id": "keep_as_is", "execution_status": "completed", "job_id": "job_ok"})
            changed = ws.reconcile_interrupted_branches(active_job_ids=set(), interrupted_job_ids={"job_old"})
            self.assertEqual(changed, 1)
            by_id = {b["branch_id"]: b for b in ws.list_branches("exp1")}
            self.assertEqual(by_id["br_stale"]["execution_status"], "interrupted")
            self.assertEqual(by_id["br_done"]["execution_status"], "completed")

    def test_external_db_url_unreachable_fails_honestly_in_doctor(self):
        """REVIEW-0.4.0 P1: Unreachable external DB URL must NOT report READY."""
        cfg = RuntimeConfig.load()
        cfg.redis_bin = None
        cfg.external_redis_url = "redis://127.0.0.1:59998/0"
        rep = run_runtime_doctor(cfg)
        rd = next(c for c in rep["checks"] if c["key"] == "redis_server")
        self.assertFalse(rd["ok"])
        self.assertEqual(rd["provider_mode"], "external_service_unreachable")

    def test_generic_import_studio_resource_rules_and_deliverable_export(self):
        """v0.5.0 Core: Upload unseen public workflows (6829, 7661, 14782), edit sharing rules, export clean ZIP."""
        if not (UNSEEN_DIR / "6829.json").exists():
            self.skipTest("Unseen public templates directory absent")

        raw_6829 = json.loads((UNSEEN_DIR / "6829.json").read_text(encoding="utf8"))
        raw_14782 = json.loads((UNSEEN_DIR / "14782.json").read_text(encoding="utf8"))

        # 14782 contains active-path code nodes -> MUST be blocked for execution!
        an_14782 = analyze_uploaded_workflows(raw_14782)
        self.assertFalse(an_14782["executable"])
        self.assertEqual(an_14782["execution_boundary"], "static_analysis_only")

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(runs_dirs=[], workspace_home=tmp)
            client = TestClient(app)

            r_imp = client.post("/api/workflows/import-studio", json={"title": "Test 6829 Qdrant Memory", "workflow_a": raw_6829})
            self.assertEqual(r_imp.status_code, 200, r_imp.text)
            body = r_imp.json()
            self.assertTrue(body["analysis"]["executable"])
            exp_id = body["experiment_id"]

            # Update resource rule -> allow_readonly_shared should keep resource untouched in diff!
            r_rule = client.put(f"/api/experiments/{exp_id}/resource-rules", json={"rules": {"ltm": "allow_readonly_shared"}})
            self.assertEqual(r_rule.status_code, 200)
            r_prev_sh = client.get(f"/api/experiments/{exp_id}/export-preview?target_side=B&namespace_suffix=prodcopy")
            self.assertEqual(r_prev_sh.status_code, 200)
            self.assertEqual(r_prev_sh.json()["diff"]["enabled_changes_count"], 0)

            # Switch back to must_isolate -> should generate 2 clean Qdrant collection changes (RAG_MEMORY + Store Conversation)
            client.put(f"/api/experiments/{exp_id}/resource-rules", json={"rules": {"ltm": "must_isolate"}})
            r_pkg = client.post(
                f"/api/experiments/{exp_id}/export-package",
                json={"target_side": "B", "namespace_suffix": "prodcopy"},
            )
            self.assertEqual(r_pkg.status_code, 200, r_pkg.text)
            pkg = r_pkg.json()
            self.assertTrue(pkg["diff"]["hygiene_ok"])
            self.assertEqual(pkg["diff"]["enabled_changes_count"], 2)
            self.assertEqual(len(pkg["files"]), 8)

            # Verify ZIP archive contents & zero loopback/secret leakage
            zpath = Path(pkg["zip_path"])
            self.assertTrue(zpath.exists())
            with zipfile.ZipFile(zpath) as zf:
                names = set(zf.namelist())
                for req_f in (
                    "workflow.original.json",
                    "workflow.repaired.json",
                    "resource-mapping.json",
                    "migration-plan.json",
                    "verification-report.json",
                    "verification-report.html",
                    ".env.example",
                    "README.md",
                ):
                    self.assertIn(req_f, names)
                rep_txt = zf.read("workflow.repaired.json").decode("utf8")
                self.assertNotIn("127.0.0.1:", rep_txt)
                self.assertNotIn("sk-", rep_txt)
                rep_obj = json.loads(rep_txt)
                q_vals = [
                    (n.get("parameters") or {}).get("qdrantCollection", {}).get("value")
                    for n in rep_obj["nodes"]
                    if str(n.get("type", "")).endswith("vectorStoreQdrant")
                ]
                self.assertTrue(all(str(v).startswith("tg_prodcopy_b_") for v in q_vals), q_vals)

    def test_external_db_url_precedence_and_free_port_range(self):
        """Explicit FORKMANTA_PG_URL MUST take precedence over local pg_bin_dir, and free_port avoids Hyper-V high ports."""
        from forkmanta.runtime.config import RuntimeConfig
        from forkmanta.runtime.databases import free_port
        from forkmanta.runtime.doctor import run_runtime_doctor

        ports = [free_port() for _ in range(10)]
        self.assertEqual(len(set(ports)), 10)
        self.assertTrue(all(16000 <= p <= 44000 for p in ports), ports)

        with tempfile.TemporaryDirectory() as td:
            fake_pg = Path(td) / "pgbin"
            fake_pg.mkdir()
            (fake_pg / "pg_ctl.exe").write_text("", encoding="utf8")
            cfg = RuntimeConfig(
                home_dir=Path(td),
                runs_dir=Path(td) / "runs",
                pg_bin_dir=str(fake_pg),
                external_pg_url="postgresql://127.0.0.1:19999/unreachable",
            )
            doc = run_runtime_doctor(cfg)
            pg = [c for c in doc["checks"] if c["key"] == "postgres"][0]
            self.assertFalse(pg["ok"])
            self.assertEqual(pg["provider_mode"], "external_service_unreachable")


if __name__ == "__main__":
    unittest.main()
