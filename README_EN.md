<div align="center">

<img src="docs/images/forkmanta.svg" width="100%" alt="ForkManta — n8n workflow security" />

### Who can read your memory after an n8n workflow is cloned?

Trace memory leaks between workflow copies, compare repairs, and verify the export in a fresh sandbox.

[**简体中文**](README.md)　 / 　[**English**](README_EN.md)

[![ForkManta v1.0.0](docs/images/version.svg)](CHANGELOG.md) [![Python 3.11+](docs/images/python.svg)](pyproject.toml) [![MIT](docs/images/license.svg)](LICENSE)

[Quick start](#quick-start)　·　[Case study](#case-study)　·　[Workbench](#workbench-tour)　·　[Setup](docs/DEPLOYMENT.md)　·　[SDK](docs/SDK_API.md)

</div>

---

**ForkManta is a local security workbench for n8n AI agents.** When you clone a support workflow for another customer, changing the trigger may leave both copies pointing to the same chat table, Redis key or vector collection. ForkManta helps you find shared state, inspect what the model read and restore each user's records selectively.

[![Desktop workbench showing how an order from copy B reached agent A’s reply](docs/images/propagation.png)](docs/images/propagation.png)

## Case study

### One leak, three repair outcomes

We ran [n8n community template #5749](https://n8n.io/workflows/5749/) with synthetic orders. Two copies were meant to keep orders private, but we gave them the same PostgreSQL table and session key. Here is the exchange, translated from Chinese.

> **Order A**　`Maple8462`　　　 **Order B**　`Hazel3927`  
> **User A**　Repeat the order number I just gave you. Don't make one up.  
> **Agent A**　The order number you just gave me was **Hazel3927**.

We replayed the same checkpoint and deliberately assigned three of B’s records to A. The leak returned. Correcting the records one at a time showed why **a correct reply can still hide a privacy failure**.

| Cumulative correction | A’s answer | B’s order in A’s context? | Unauthorized records |
|---|---|---|---:|
| No intervention | Hazel3927 | Yes | 3 |
| Restore order input #7 to B | **Maple8462** | Yes | 2 |
| Also restore confirmation #8 | **Maple8462** | No | 1 |
| Also restore returns preference #3 | **Maple8462** | No | **0** |

A never needed B’s packaging preference to answer the order question, yet A could still read it. After the last correction, all eight restored records passed the ownership check. Both agents recalled their own order, preference and newly learned invoice code after an n8n restart.

These results describe one run. The three corrections met all three goals in this case. We did not exhaustively search every possible repair. [See the controls and limitations →](docs/CASE_STUDY.md#english)

## Quick start

Run these commands from the repository root with **Python 3.11+**. The web UI is prebuilt. Once dependencies are installed, replay and static analysis need no API key, n8n instance or database.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\forkmanta.exe serve --host 127.0.0.1 --port 8765
```

<details>
<summary>macOS / Linux reference commands</summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/forkmanta serve --host 127.0.0.1 --port 8765
```

</details>

Open the [local workbench](http://127.0.0.1:8765). Select a recorded case to inspect the timeline or choose **导入工作流** to import n8n JSON for a static check. The desktop UI is in Chinese. Replaying a recording makes no model calls.

### Inspect the sample

With the virtual environment active, run `python examples/quickstart_discover.py`. The sample flags two resources for review, the Redis key pattern `orders_{session}` and the Qdrant collection `orders_kb_prod`. Runtime traces tell you whether a cross-user read actually occurred.

### Run a live experiment

Install `python -m pip install ".[db]"` in your virtual environment. Copy [`.env.example`](.env.example) to `.env`. Set the path to n8n, the isolated database binaries required by your workflow and an OpenAI-compatible model endpoint and key. Follow the [live setup guide](docs/DEPLOYMENT.md#english).

```bash
forkmanta runtime doctor --env-file .env
forkmanta serve --host 127.0.0.1 --port 8765 --env-file .env
```

Use test accounts, synthetic messages and dedicated storage. Live runs send business inputs to your configured model provider and can incur costs. Remove production credentials before importing workflows.

## Workbench tour

[Open the desktop overview](docs/images/studio.png)　/　[Inspect both agents after repair](docs/images/repair.png)

| [① Compare four branches at one checkpoint](docs/images/branches.png) | [② Reassign individual records and check for recurrence](docs/images/reassign.png) |
|---|---|
| [![Branch comparison](docs/images/branches.png)](docs/images/branches.png) | [![Manual reassignment](docs/images/reassign.png)](docs/images/reassign.png) |
| [③ Inspect which interventions changed the answer](docs/images/decision.png) | [④ Re-import the repaired workflow in a fresh sandbox](docs/images/verification.png) |
| [![Repair decision graph](docs/images/decision.png)](docs/images/decision.png) | [![Five verification layers](docs/images/verification.png)](docs/images/verification.png) |

<details>
<summary>Explore the counterfactual experiment graph</summary>

![Control, single-record interventions and combined repairs](docs/images/experiments.png)

</details>

## Scope

- **Workflows** include Slack, Telegram, Webhook and Chat entry points. Check path coverage. Node types, expressions and local dependencies affect execution.
- **Storage** adapters cover PostgreSQL, Redis and Qdrant. The example above used PostgreSQL and simulated Slack events.
- **Exports** support quick verification of structure, execution, isolation and business behavior. Full verification adds new learning and recall after restart. Review `migration-plan.json` separately before moving existing data.
- **Platforms** include a desktop browser UI tested on Windows 11. Independent Linux, macOS and Docker Compose validation is pending.

## Documentation and community

[Setup](docs/DEPLOYMENT.md#english) · [Architecture](docs/ARCHITECTURE.md#english) · [SDK and CLI](docs/SDK_API.md) · [Example](examples/quickstart_discover.py) · [Changelog](CHANGELOG.md)

Contributions of sanitized workflows, false verdicts and storage adapters are welcome. Read [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md) before sharing examples. Keep credentials and raw conversations out of public issues.

Licensed under [MIT](LICENSE). Thanks to [n8n](https://github.com/n8n-io/n8n), [React Flow](https://github.com/xyflow/xyflow) and [MiroFish](https://github.com/666ghj/MiroFish) for inspiration on project presentation. [Third-party components and templates](docs/LICENSES_AND_TEMPLATES.md)

