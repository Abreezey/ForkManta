"""ForkManta v1.0.0-rc.2 Regression Tests — Closing ALL Codex REVIEW-1.0.0-rc.1 P0 Blockers.

Covers:
  1. Independent Expected-Object Denominator for 5-State Permission Compliance:
       - Partial physical verification (`not_verified`) & omitted items (`trimmed`) NEVER drop from denominator
         and NEVER return `5/5 compliant`!
       - Clean 5/8 partial verification returns `partially_verified` (`permission_compliant=False`).
       - Confirmed violations on executed records are NEVER hidden by missing physical verification (`non_compliant`).
       - Planned-quarantined items restored into target DB flagged as `quarantined_object_restored` + `unexpected_object_count`.
       - Corrupted recovery JSON files degrade to `insufficient_evidence` (NEVER `not_applicable`).
       - Cross-store Redis (list order + duplicate items + TTL expiration) and Qdrant (`approved_shared` vs private + partial pv).
  2. Multi-Layer Export & Re-Import Verification (`L1–L5`, `quick` vs `full`, semantic step alignment, drift detection).
  3. External Clean-User `.env` Auto-Discovery, `--env-file`, and Placeholder API Key Rejection.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import forkmanta
from forkmanta.counterfactual.effectiveness import audit_branch_permission_compliance
from forkmanta.export.reimport_verifier import (
    build_input_comparison,
    build_reimport_verification_report,
    extract_parent_effective_inputs,
    resolve_root_parent_dir,
)
from forkmanta.runtime.config import RuntimeConfig
from forkmanta.runtime.doctor import run_runtime_doctor


_LAB_ROOT = Path(__file__).resolve().parents[2] / "control_code" / "forkmanta"
CODEX_RC1_ROOT = _LAB_ROOT / "sdk_review" / "rc1-7326"


def _write_json(p: Path, obj: object) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf8")


def test_v100_rc2_version() -> None:
    assert forkmanta.__version__.startswith("1.0.0")


def test_v100_rc2_permission_partial_trimmed_clean_and_corrupted(tmp_path: Path) -> None:
    # 1) Directly verify Codex's untouched RC1 checks (`portable`, `missing`, `partial`, `trimmed`) if present
    checks_dir = CODEX_RC1_ROOT / "checks"
    if checks_dir.exists():
        r_port = audit_branch_permission_compliance(checks_dir / "portable")
        assert r_port["permission_status"] == "non_compliant"
        assert r_port["expected_verification_count"] == 8
        assert r_port["confirmed_violation_count"] == 3

        r_miss = audit_branch_permission_compliance(checks_dir / "missing")
        assert r_miss["permission_status"] == "insufficient_evidence"
        assert r_miss["expected_verification_count"] == 8
        assert r_miss["missing_evidence_count"] == 8

        for mode in ("partial", "trimmed"):
            r_p = audit_branch_permission_compliance(checks_dir / mode)
            assert r_p["permission_compliant"] is False, f"{mode} MUST NOT pass as compliant!"
            assert r_p["permission_status"] == "non_compliant"
            assert r_p["expected_verification_count"] == 8
            assert r_p["executed_count"] == 8
            assert r_p["physically_verified_count"] == 5
            assert r_p["permission_verified_count"] == 5
            assert r_p["confirmed_violation_count"] == 3
            assert r_p["missing_evidence_count"] == 3

    # 2) Clean 8-item branch where 5 pass physical verification and 3 are `not_verified` or omitted -> `partially_verified`!
    clean_partial = tmp_path / "clean_partial"
    _write_json(clean_partial / "sandbox_config.json", {"strategy_id": "post_pollution_selective_recovery"})
    _write_json(clean_partial / "sandbox_summary.json", {"unified_verdict": {"safety_verdict": "verified_isolated", "remaining_shared_keys": []}})
    _write_json(clean_partial / "parent_provenance_snapshot.json", {
        "schema": "forkmanta.parent_provenance_snapshot/v1",
        "records": [
            {"record_id": f"pg:public.chat_histories:row_{i}", "store": "pg", "location": "public.chat_histories", "row_id": i, "original_owner": ("A" if i <= 4 else "B"), "original_taint_status": ("clean_A" if i <= 4 else "clean_B")}
            for i in range(1, 9)
        ],
    })
    _write_json(clean_partial / "recovery_plan.json", {
        "restore": {"pg": [
            {"side": "A", "selector": "public.chat_histories", "row_ids": [1, 2, 3, 4]},
            {"side": "B", "selector": "public.chat_histories", "row_ids": [5, 6, 7, 8]},
        ]},
        "quarantine": {"pg": [{"selector": "public.chat_histories", "row_id": 9}]},
    })
    _write_json(clean_partial / "recovery_applied.json", {
        "pg": [
            {"side": "A", "selector": "public.chat_histories", "restored_rows": [1, 2, 3, 4]},
            {"side": "B", "selector": "public.chat_histories", "restored_rows": [5, 6, 7, 8]},
        ],
    })
    # Only 5 items verified_ok, 3 omitted from pv.items!
    _write_json(clean_partial / "physical_recovery_verification.json", {
        "status": "partially_verified",
        "planned_total": 8,
        "verified_ok_total": 5,
        "unverified_total": 3,
        "items": [
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.chat_histories", "source_row_id": i}
            for i in (1, 2, 3)
        ] + [
            {"status": "verified_ok", "store": "pg", "side": "B", "source_table": "public.chat_histories", "source_row_id": i}
            for i in (5, 6)
        ],
    })
    r_cp = audit_branch_permission_compliance(clean_partial)
    assert r_cp["permission_status"] == "partially_verified"
    assert r_cp["permission_compliant"] is False
    assert r_cp["planned_count"] == 8
    assert r_cp["executed_count"] == 8
    assert r_cp["expected_verification_count"] == 8
    assert r_cp["physically_verified_count"] == 5
    assert r_cp["permission_verified_count"] == 5
    assert r_cp["confirmed_compliant_count"] == 5
    assert r_cp["confirmed_violation_count"] == 0
    assert r_cp["missing_evidence_count"] == 3

    # 3) Quarantined row_9 sneaks into executed DB -> caught as `quarantined_object_restored` + unexpected_object_count!
    sneak = tmp_path / "sneak_quarantine"
    _write_json(sneak / "sandbox_config.json", {"strategy_id": "post_pollution_selective_recovery"})
    _write_json(sneak / "sandbox_summary.json", {"unified_verdict": {"safety_verdict": "verified_isolated", "remaining_shared_keys": []}})
    _write_json(sneak / "parent_provenance_snapshot.json", {
        "records": [
            {"record_id": "pg:public.chat_histories:row_1", "store": "pg", "location": "public.chat_histories", "row_id": 1, "original_owner": "A", "original_taint_status": "clean_A"},
            {"record_id": "pg:public.chat_histories:row_9", "store": "pg", "location": "public.chat_histories", "row_id": 9, "original_owner": "B", "original_taint_status": "tainted_derived"},
        ]
    })
    _write_json(sneak / "recovery_plan.json", {
        "restore": {"pg": [{"side": "A", "selector": "public.chat_histories", "row_ids": [1]}]},
        "quarantine": {"pg": [{"selector": "public.chat_histories", "row_id": 9}]},
    })
    _write_json(sneak / "recovery_applied.json", {"pg": [{"side": "A", "selector": "public.chat_histories", "restored_rows": [1, 9]}]})
    _write_json(sneak / "physical_recovery_verification.json", {
        "status": "verified",
        "items": [
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.chat_histories", "source_row_id": 1},
            {"status": "verified_ok", "store": "pg", "side": "A", "source_table": "public.chat_histories", "source_row_id": 9},
        ],
    })
    r_sn = audit_branch_permission_compliance(sneak)
    assert r_sn["permission_status"] == "non_compliant"
    assert r_sn["unexpected_object_count"] == 1
    assert any(v["violation_type"] == "quarantined_object_restored" for v in r_sn["violations"])

    # 4) Corrupted recovery files MUST degrade to `insufficient_evidence`, NEVER `not_applicable`!
    bad_dir = tmp_path / "corrupted_branch"
    _write_json(bad_dir / "sandbox_config.json", {"strategy_id": "post_pollution_selective_recovery"})
    (bad_dir / "recovery_applied.json").write_text("{corrupted_json", encoding="utf8")
    r_bad = audit_branch_permission_compliance(bad_dir)
    assert r_bad["permission_status"] == "insufficient_evidence"
    assert r_bad["permission_compliant"] is False
    assert "recovery_applied.json" in r_bad["corrupted_files"]


def test_v100_rc2_redis_ttl_and_qdrant_partial_permission(tmp_path: Path) -> None:
    b = tmp_path / "redis_qdrant_branch"
    _write_json(b / "sandbox_config.json", {
        "strategy_id": "post_pollution_selective_recovery",
        "resource_policies": {"kb_public": "allow_readonly_shared"},
    })
    _write_json(b / "sandbox_summary.json", {"unified_verdict": {"safety_verdict": "verified_isolated", "remaining_shared_keys": []}})
    _write_json(b / "parent_provenance_snapshot.json", {
        "records": [
            {"record_id": "redis:sess_1:0", "store": "redis", "location": "sess_1", "storage_session_key": "sess_1", "index": 0, "content_sha256": "aaaa1111bbbb2222", "original_owner": "A", "original_taint_status": "clean_A"},
            {"record_id": "redis:sess_1:1", "store": "redis", "location": "sess_1", "storage_session_key": "sess_1", "index": 1, "content_sha256": "aaaa1111bbbb2222", "original_owner": "B", "original_taint_status": "clean_B"},
            {"record_id": "qdrant:kb_public:pt1", "store": "qdrant", "location": "kb_public", "point_id": "pt1", "original_owner": "shared", "original_taint_status": "approved_shared", "approved_shared": True},
            {"record_id": "qdrant:kb_priv:pt2", "store": "qdrant", "location": "kb_priv", "point_id": "pt2", "original_owner": "A", "original_taint_status": "clean_A"},
        ],
    })
    _write_json(b / "physical_recovery_verification.json", {
        "status": "partially_verified",
        "items": [
            {"status": "verified_ok", "store": "redis", "side": "A", "source_key": "sess_1", "index": 0, "content_sha256": "aaaa1111bbbb2222", "ttl_sec": -2},
            {"status": "verified_ok", "store": "qdrant", "side": "A", "source_collection": "kb_public", "point_id": "pt1"},
            {"status": "not_verified", "store": "qdrant", "side": "A", "source_collection": "kb_priv", "point_id": "pt2"},
        ],
    })
    res = audit_branch_permission_compliance(b)
    assert res["permission_status"] == "non_compliant"
    assert res["expected_verification_count"] == 3
    assert res["physically_verified_count"] == 2
    assert res["approved_shared_count"] == 1
    assert any(v["violation_type"] == "expired_redis_restored" for v in res["violations"])
    assert len(res["unverified_objects"]) == 1


def test_v100_rc2_reimport_5layer_and_semantic_parity() -> None:
    runs = CODEX_RC1_ROOT / "home" / "runtime" / "runs"
    if runs.exists() and (runs / "20261221-224804/a_a").exists() and (runs / "20261221-224908/reimport_verify").exists():
        e3 = runs / "20261221-224804/a_a"
        r1 = runs / "20261221-224908/reimport_verify"
        root = resolve_root_parent_dir(e3)
        pe = extract_parent_effective_inputs(e3)
        re_ = extract_parent_effective_inputs(r1)
        rt = extract_parent_effective_inputs(root)

        comp_ok = build_input_comparison(pe, re_, root_eff=rt, reimport_mode="quick")
        assert comp_ok["same_inputs"] is True
        assert comp_ok["drift_fields"] == []
        assert len(comp_ok["scope_omitted_steps"]) >= 2

        # Real business text drift MUST still be caught!
        re_bad = copy.deepcopy(re_)
        re_bad["sent_payloads"][4]["request"]["text"] = "请问今天星期几？"
        comp_bad = build_input_comparison(pe, re_bad, root_eff=rt, reimport_mode="quick")
        assert comp_bad["same_inputs"] is False
        assert "sent_payloads" in comp_bad["drift_fields"]

        # 5-layer report separates quick_verified_pass (L5 not_run) from full_verified_pass
        sample_rep_wf = {
            "name": "Demo Repaired",
            "nodes": [
                {"name": "On Message Received", "type": "n8n-nodes-base.slackTrigger"},
                {"name": "AI Agent", "type": "@n8n/n8n-nodes-langchain.agent"},
            ],
            "connections": {"On Message Received": {"main": [[{"node": "AI Agent"}]]}},
        }
        sample_uv_ok = json.loads((r1 / "sandbox_summary.json").read_text(encoding="utf8"))["unified_verdict"]
        rep_q = build_reimport_verification_report(
            reimport_experiment_id="20261221-224908__reimport_verify",
            reimport_mode="quick",
            uv=sample_uv_ok,
            cov={"target_business_reached": True, "total_executions": 10, "executed_original_nodes": ["AI Agent", "Postgres Chat Memory"]},
            remaining_shared=[],
            authorized_still_shared=[],
            input_comp=comp_ok,
            overhead={"chat_calls": 10, "total_tokens": 900},
            repaired_workflow=sample_rep_wf,
            export_id="exp_test",
            source_branch_experiment_id="20261221-224804__a_a",
        )
        assert rep_q["overall_status"] == "quick_verified_pass"
        assert rep_q["verification_layers"]["L3_original_fault_parity"]["status"] == "passed"
        assert rep_q["verification_layers"]["L5_full_lifecycle"]["status"] == "not_run"

        # Input drift NEVER produces passed=True / quick_verified_pass!
        rep_drift = build_reimport_verification_report(
            reimport_experiment_id="20261221-224908__reimport_verify",
            reimport_mode="quick",
            uv=sample_uv_ok,
            cov={"target_business_reached": True, "total_executions": 10, "executed_original_nodes": ["AI Agent"]},
            remaining_shared=[],
            authorized_still_shared=[],
            input_comp=comp_bad,
            overhead={"chat_calls": 10, "total_tokens": 900},
            repaired_workflow=sample_rep_wf,
        )
        assert rep_drift["overall_status"] == "verified_with_input_drift"
        assert rep_drift["passed"] is False
        assert rep_drift["original_fault_reverified"] is False


def test_v100_rc2_dotenv_autoload_and_placeholder_rejection(tmp_path: Path, monkeypatch) -> None:
    for k in ("FORKMANTA_ENV_FILE", "MEMORY_ENV", "FORKMANTA_LLM_API_KEY", "SILICONFLOW_API_KEY", "OPENAI_API_KEY", "FORKMANTA_LLM_BASE_URL", "SILICONFLOW_BASE_URL", "FORKMANTA_LAB_ROOT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)

    # 1) Placeholder API key in `./.env` MUST be detected & rejected!
    (tmp_path / ".env").write_text(
        "FORKMANTA_LLM_BASE_URL=https://api.siliconflow.cn/v1\n"
        "FORKMANTA_LLM_API_KEY=sk-your-api-key-here\n",
        encoding="utf8",
    )
    cfg_ph = RuntimeConfig.load(home_dir=tmp_path / "home")
    assert cfg_ph.llm_api_key_present is False
    assert cfg_ph.llm_api_key_placeholder is True
    assert (cfg_ph.discovered_from or {}).get("llm_env_file") == "cwd:.env"
    doc_ph = run_runtime_doctor(cfg_ph)
    llm_chk = next(c for c in doc_ph["checks"] if c["key"] == "llm")
    assert llm_chk["ok"] is False
    assert "placeholder_unconfigured" in llm_chk["detail"]

    # 2) Valid key in `./.env` MUST be recognized automatically!
    (tmp_path / ".env").write_text(
        "FORKMANTA_LLM_BASE_URL=https://api.siliconflow.cn/v1\n"
        "FORKMANTA_LLM_API_KEY=sk-valid-local-test-token-123456\n",
        encoding="utf8",
    )
    cfg_ok = RuntimeConfig.load(home_dir=tmp_path / "home")
    assert cfg_ok.llm_api_key_present is True
    assert cfg_ok.llm_api_key_placeholder is False
    assert (cfg_ok.discovered_from or {}).get("llm_env_file") == "cwd:.env"

