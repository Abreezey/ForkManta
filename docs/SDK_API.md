# SDK and CLI

Install from the repository root with `python -m pip install .` or `python -m pip install ".[db]"` for live database runs. Activate your virtual environment before using these examples.

## Offline discovery

```bash
forkmanta --version
forkmanta discover examples/workflows/demo_agent_pair.json
python examples/quickstart_discover.py
```

The sample uses a pair of workflow definitions and needs no running services. The two findings require review. No actual reads have been observed at this point.

```python
import json
from pathlib import Path
from forkmanta import analyze_workflow_pair

pair = json.loads(Path("examples/workflows/demo_agent_pair.json").read_text(encoding="utf-8"))
report = analyze_workflow_pair(pair, inventory={})
for resource in report["shared"]:
    print(resource["key"], resource["policy"])
```

## Working with an experiment

For live commands, complete [setup](DEPLOYMENT.md#english) first. Replace `RUN_DIR` with the experiment folder containing `sandbox_summary.json`. Commands that execute workflows or counterfactuals can call your model provider.

| Command | Purpose |
|---|---|
| `forkmanta runtime doctor --env-file .env` | Inspect configured dependencies |
| `forkmanta discover workflow.json` | Compare a workflow with a copy of itself |
| `forkmanta scan examples/workflows/demo_agent_pair.json` | Inspect an explicit A/B pair |
| `forkmanta verify RUN_DIR --json` | Review the available verification evidence |
| `forkmanta counterfactual candidates RUN_DIR` | List candidate records for a recorded fault |
| `forkmanta counterfactual run RUN_DIR --budget 6` | Run a bounded study on a compatible experiment |
| `forkmanta export RUN_DIR --out exports --side B` | Export a repaired workflow and reports |

## Verify an exported workflow

Replace the example paths with the actual exported files and the parent experiment directory. Keep the original input evidence when copying an export.

```bash
forkmanta reverify --from-experiment RUN_DIR --original workflow.original.json --repaired workflow.repaired.json --mode full --env-file .env
```

Quick mode checks structure, execution, original inputs and isolation, then business behavior. Full mode also checks learning and recall after restart. Review `migration-plan.json` separately. Sanitize `verification-report.json` before sharing.

## Source reference

[SDK exports](../src/forkmanta/__init__.py) · [CLI commands](../src/forkmanta/cli/main.py) · [Counterfactual study](../src/forkmanta/counterfactual/attribution.py) · [Verification logic](../src/forkmanta/export/reimport_verifier.py)

