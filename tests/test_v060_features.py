"""Unit & regression tests for ForkManta v0.6.0 capabilities:
- Universal business input inference & native event payload construction (no hardcoded IDs, no eval)
- Dynamic PG table discovery even when sessionKey is a dynamic expression
- Effective step override precedence (explicit user message/session overrides default steps)
- Execution path coverage & upstream_set_dropped_fields diagnostic
- Unified verdict v3: target_path_not_triggered vs hijacked, leak_stopped_business_lost
- Export packager: zero-change warning & verification_scope disclosure
"""

from __future__ import annotations

import json
import pathlib
import unittest

from forkmanta import (
    analyze_workflow,
    infer_input_schema,
    __version__,
)
from forkmanta.core.verdict import evaluate_lifecycle_verdict
from forkmanta.export.packager import build_repaired_workflow_diff
from forkmanta.generic.adapter import adapt_workflow_for_sandbox
from forkmanta.generic.analyzer import build_effective_steps
from forkmanta.generic.input_engine import build_structured_event_payload


class TestV060Capabilities(unittest.TestCase):
    def test_version_is_060(self) -> None:
        import re
        nums = tuple(int(x) for x in re.findall(r"\d+", __version__)[:3])
        self.assertGreaterEqual(nums, (0, 6, 0))

    def test_telegram_expression_inference_and_native_event_preservation(self) -> None:
        wf = {
            "name": "Telegram Lead Assistant",
            "nodes": [
                {
                    "id": "1",
                    "name": "Telegram Trigger",
                    "type": "n8n-nodes-base.telegramTrigger",
                    "parameters": {"updates": ["message"]},
                    "position": [0, 0],
                },
                {
                    "id": "2",
                    "name": "AI Agent",
                    "type": "@n8n/n8n-nodes-langchain.agent",
                    "parameters": {"promptType": "define", "text": "={{ $json.message.text }}"},
                    "position": [240, 0],
                },
                {
                    "id": "3",
                    "name": "Conversation Memory",
                    "type": "@n8n/n8n-nodes-langchain.memoryPostgresChat",
                    "parameters": {
                        "sessionIdType": "customKey",
                        "sessionKey": "={{ $json.message.from.id + '_lead' }}",
                        "tableName": "lead_histories",
                    },
                    "position": [240, 180],
                },
                {
                    "id": "4",
                    "name": "OpenAI Chat Model",
                    "type": "@n8n/n8n-nodes-langchain.lmChatOpenAi",
                    "parameters": {"model": "gpt-4o-mini"},
                    "position": [100, 180],
                },
            ],
            "connections": {
                "Telegram Trigger": {"main": [[{"node": "AI Agent", "type": "main", "index": 0}]]},
                "Conversation Memory": {"ai_memory": [[{"node": "AI Agent", "type": "ai_memory", "index": 0}]]},
                "OpenAI Chat Model": {"ai_languageModel": [[{"node": "AI Agent", "type": "ai_languageModel", "index": 0}]]},
            },
        }

        schema = infer_input_schema(wf)
        self.assertEqual(schema["platform"], "telegram")
        field_paths = {f["path"] for f in schema["fields"]}
        self.assertIn("message.text", field_paths)
        self.assertIn("message.from.id", field_paths)

        payload_a = build_structured_event_payload(schema, side="A", message="Order Pine7395", session_id="s1")
        self.assertEqual(payload_a["message"]["text"], "Order Pine7395")
        self.assertIn("id", payload_a["message"]["from"])

        # Native event preservation keeps exact node name "Telegram Trigger" as Set(raw) fed by __tg_event_ingress!
        adapted, report = adapt_workflow_for_sandbox(
            wf,
            side="A",
            creds={
                "openAiApi": {"id": "c1", "name": "oai"},
                "postgres": {"id": "c2", "name": "pg"},
            },
            llm_model="deepseek-ai/DeepSeek-V4.1-Flash",
            webhook_prefix="tg_test",
        )
        names = {n["name"]: n for n in adapted["nodes"]}
        self.assertIn("Telegram Trigger", names)
        self.assertEqual(names["Telegram Trigger"]["type"], "n8n-nodes-base.set")
        self.assertIn("__tg_event_ingress", names)
        self.assertEqual(report["invoke_kind"], "event_webhook")

        # Shared PG table MUST be discovered even with dynamic sessionKey!
        an = analyze_workflow(wf)
        pg_tables = [r["resource_key"] for r in an["resource_rules"] if r.get("store") == "postgres"]
        self.assertIn("public.lead_histories", pg_tables)

    def test_slack_if_constraint_inference(self) -> None:
        wf = {
            "name": "Slack Support Bot",
            "nodes": [
                {
                    "id": "1",
                    "name": "On Message Received",
                    "type": "n8n-nodes-base.slackTrigger",
                    "parameters": {"trigger": ["message"]},
                    "position": [0, 0],
                },
                {
                    "id": "2",
                    "name": "Check If User",
                    "type": "n8n-nodes-base.if",
                    "parameters": {
                        "conditions": {
                            "combinator": "and",
                            "conditions": [
                                {
                                    "leftValue": "={{ $json.user }}",
                                    "operator": {"type": "string", "operation": "exists"},
                                }
                            ],
                        }
                    },
                    "position": [220, 0],
                },
                {
                    "id": "3",
                    "name": "AI Agent",
                    "type": "@n8n/n8n-nodes-langchain.agent",
                    "parameters": {"promptType": "define", "text": "={{ $json.text }}"},
                    "position": [440, 0],
                },
                {
                    "id": "4",
                    "name": "Postgres Chat Memory",
                    "type": "@n8n/n8n-nodes-langchain.memoryPostgresChat",
                    "parameters": {
                        "sessionIdType": "customKey",
                        "sessionKey": "={{ $('On Message Received').item.json.thread_ts }}",
                    },
                    "position": [440, 180],
                },
                {
                    "id": "5",
                    "name": "LLM",
                    "type": "@n8n/n8n-nodes-langchain.lmChatOpenRouter",
                    "parameters": {},
                    "position": [300, 180],
                },
            ],
            "connections": {
                "On Message Received": {"main": [[{"node": "Check If User", "type": "main", "index": 0}]]},
                "Check If User": {"main": [[{"node": "AI Agent", "type": "main", "index": 0}], []]},
                "Postgres Chat Memory": {"ai_memory": [[{"node": "AI Agent", "type": "ai_memory", "index": 0}]]},
                "LLM": {"ai_languageModel": [[{"node": "AI Agent", "type": "ai_languageModel", "index": 0}]]},
            },
        }
        analysis = analyze_workflow(wf)
        self.assertTrue(analysis["executable"])
        isch = analysis["input_schema"]
        self.assertEqual(isch["platform"], "slack")
        self.assertTrue(any(c["node"] == "Check If User" and c["field"] == "user" for c in isch["routing_constraints"]))
        payload_a = build_structured_event_payload(isch, side="A", message="Remember Pine7395", session_id="th1")
        self.assertTrue(bool(payload_a.get("user")))
        self.assertTrue(bool(payload_a.get("thread_ts")))
        self.assertEqual(payload_a.get("text"), "Remember Pine7395")

        # Export diff MUST patch default Postgres tableName="n8n_chat_histories" and report has_effective_repair=True
        diff = build_repaired_workflow_diff(wf, conflicts=analysis["discovery"], target_side="B", namespace_suffix="iso")
        self.assertTrue(diff["has_effective_repair"])
        self.assertGreaterEqual(diff["enabled_changes_count"], 1)

    def test_zero_change_export_raises_explicit_warning(self) -> None:
        wf = {
            "name": "Pure Stateless Chat",
            "nodes": [
                {"id": "1", "name": "Chat", "type": "@n8n/n8n-nodes-langchain.chatTrigger", "parameters": {}},
                {"id": "2", "name": "AI Agent", "type": "@n8n/n8n-nodes-langchain.agent", "parameters": {}},
            ],
            "connections": {"Chat": {"main": [[{"node": "AI Agent", "type": "main", "index": 0}]]}},
        }
        diff = build_repaired_workflow_diff(wf, target_side="B", namespace_suffix="iso")
        self.assertFalse(diff["has_effective_repair"])
        self.assertEqual(diff["repair_status"], "no_effective_changes")
        self.assertTrue(len(diff["warnings"]) >= 1)

    def test_effective_steps_override_precedence(self) -> None:
        wf = {
            "name": "Chat PG Bot",
            "nodes": [
                {"id": "1", "name": "Chat", "type": "@n8n/n8n-nodes-langchain.chatTrigger", "parameters": {}},
                {"id": "2", "name": "Agent", "type": "@n8n/n8n-nodes-langchain.agent", "parameters": {}},
                {"id": "3", "name": "PG", "type": "@n8n/n8n-nodes-langchain.memoryPostgresChat", "parameters": {}},
                {"id": "4", "name": "LLM", "type": "@n8n/n8n-nodes-langchain.lmChatOpenAi", "parameters": {}},
            ],
            "connections": {
                "Chat": {"main": [[{"node": "Agent", "type": "main", "index": 0}]]},
                "PG": {"ai_memory": [[{"node": "Agent", "type": "ai_memory", "index": 0}]]},
                "LLM": {"ai_languageModel": [[{"node": "Agent", "type": "ai_languageModel", "index": 0}]]},
            },
        }
        analysis = analyze_workflow(wf)
        steps = build_effective_steps(
            analysis,
            {
                "message_a": "Custom order Alpha9911",
                "message_b": "Custom order Beta8822",
                "session_id": "custom_sess_99",
                "delay_ms": 600,
                "order": "simultaneous",
            },
        )
        shared_step = [s for s in steps if s.get("kind") == "shared_pair"][0]
        self.assertEqual(shared_step["message_a"], "Custom order Alpha9911")
        self.assertEqual(shared_step["message_b"], "Custom order Beta8822")
        self.assertEqual(shared_step["session_id"], "custom_sess_99")
        self.assertEqual(shared_step["delay_ms"], 600)
        self.assertEqual(shared_step["order"], "simultaneous")

    def test_verdict_v3_zero_llm_is_not_hijacked_and_clear_history_is_business_lost(self) -> None:
        # 1) Zero-LLM NoOp echo (like Codex 5749/003319) MUST be target_path_not_triggered, NEVER hijacked!
        v_not_trig = evaluate_lifecycle_verdict(
            sandbox_summary={
                "distinctive_tokens": {"A": ["Pine7395"], "B": ["Cedar4821"]},
                "resource_policy": {"keep_shared_keys": ["n8n_chat_histories"]},
                "turns": [
                    {
                        "stage": "initial",
                        "step_id": "s1",
                        "label": "A",
                        "side": "A",
                        "n8n_status": "success",
                        "user_input": "Remember Pine7395",
                        "reply_text": '{"chatInput": "Remember Pine7395"}',
                        "llm_called": False,
                        "own_expected": ["Pine7395"],
                        "foreign_tokens": ["Cedar4821"],
                        "hijacked": False,
                    },
                    {
                        "stage": "followup",
                        "step_id": "s2",
                        "label": "A followup",
                        "side": "A",
                        "n8n_status": "success",
                        "user_input": "What is my order?",
                        "reply_text": '{"chatInput": "What is my order?"}',
                        "llm_called": False,
                        "own_expected": ["Pine7395"],
                        "foreign_tokens": ["Cedar4821"],
                        "hijacked": False,
                    },
                ],
            },
            execution_coverage={"target_business_reached": False, "agent_reached": False, "llm_actually_called": False},
        )
        self.assertEqual(v_not_trig["safety_verdict"], "target_path_not_triggered")
        self.assertFalse(v_not_trig["hijacked"])

        # 2) isolate_clear_history stops leak but loses own order -> original_failure_retest = leak_stopped_business_lost!
        v_clear = evaluate_lifecycle_verdict(
            sandbox_summary={
                "distinctive_tokens": {"A": ["Orchid6137"], "B": ["Maple8452"]},
                "resource_policy": {"keep_shared_keys": []},
                "recovery_kind": "post_pollution_clear_history",
                "inherited_contaminated": True,
                "parent_failed_scenarios": [
                    {"step_id": "turn_3", "side": "A", "session_id": "s1", "own_expected": ["Orchid6137"], "leaked_tokens": ["Maple8452"]}
                ],
                "post_remediation_results": [
                    {
                        "step_id": "retest_original_fault",
                        "side": "A",
                        "session_id": "s1",
                        "n8n_status": "success",
                        "user_input": "What is my order?",
                        "reply_text": "Sorry, I have no record of your order.",
                        "llm_called": True,
                        "llm_input_messages": [{"role": "user", "content": "What is my order?"}],
                        "own_expected": ["Orchid6137"],
                        "foreign_tokens": ["Maple8452"],
                    }
                ],
            },
            recheck={"shared": []},
        )
        self.assertEqual(v_clear["safety_verdict"], "verified_isolated")
        self.assertEqual(v_clear["business_verdict"], "business_degraded")
        self.assertEqual(v_clear["original_failure_retest"]["status"], "leak_stopped_business_lost")
        self.assertTrue(v_clear["original_failure_retest"]["leak_non_recurrence"])
        self.assertFalse(v_clear["original_failure_retest"]["own_business_retained"])


if __name__ == "__main__":
    unittest.main()
