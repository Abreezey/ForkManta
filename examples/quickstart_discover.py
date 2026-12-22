"""Standalone ForkManta SDK Quickstart — zero ai_lab dependency."""
import json
from pathlib import Path
from forkmanta import analyze_workflow_pair, export_causal_graph, generate_remediation_options

sample = Path(__file__).resolve().parent / "workflows" / "demo_agent_pair.json"
pair = json.loads(sample.read_text(encoding="utf8"))

analysis = analyze_workflow_pair(pair, inventory={})
print(f"Discovered {len(analysis['shared'])} shared resources, {len(analysis['unresolved'])} unresolved dynamic bindings:")
for g in analysis["shared"]:
    print(f"  [{g['policy']}] {g['key']} — {g['rationale']}")

graph = export_causal_graph("demo_agent_pair", conflicts={"shared": analysis["shared"], "unknown": analysis["unresolved"]}, before_pair=pair)
remediation = generate_remediation_options(conflicts={"shared": analysis["shared"], "unknown": analysis["unresolved"]})
print(f"\nExported {graph['schema']}: {len(graph['nodes'])} nodes, {len(graph['edges'])} edges")
print(f"Generated {len(remediation['options'])} remediation options.")
