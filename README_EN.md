<div align="center">

<img src="docs/images/manta-glass.webp" width="360" alt="" />

# ForkManta

Find out when one n8n agent reads another’s memory. Test the fix in a fresh sandbox.

[简体中文](README.md)　/　[Replay](https://abreezey.github.io/ForkManta/?lang=en#demo)　/　[Check a workflow](https://abreezey.github.io/ForkManta/?lang=en#check)　/　[Install](#quick-start)　/　[SDK](docs/SDK_API.md)

</div>

[![Agent A reads record #7 belonging to B from the shared PostgreSQL chat table](docs/images/desktop-trace.jpg)](docs/images/desktop-trace.jpg)

## Workbench tour

In a sandbox run of [n8n template #5749](https://n8n.io/workflows/5749-create-a-slack-ai-chatbot-with-threads-and-thinking-ui-using-openrouter-and-postgres/), agent A gave its customer B’s order number, `Maple8452`. The trace shows exactly where it crossed over. Execution #5 read record #7, written by B.

Automatic recovery restored eight records and quarantined four. A recalled `Orchid6137` and B recalled `Maple8452`. The exported workflow passed all five checks in a fresh sandbox.

<details>
<summary>See both agents’ replies and the re-import report</summary>

[![After recovery each agent recalled its own order](docs/images/desktop-repair.jpg)](docs/images/desktop-repair.jpg)

[![All five re-import checks passed with 10 matching inputs](docs/images/desktop-verify.jpg)](docs/images/desktop-verify.jpg)

</details>

[Desktop home](docs/images/desktop-home.jpg)　/　[Browse screenshots](https://abreezey.github.io/ForkManta/?lang=en#desktop)　/　[Mirror](https://forkmanta.pages.dev/?lang=en)

## Can a correct answer hide a leak?

Yes. In a separate run, we deliberately assigned three of B’s records to A and returned them one at a time. A answered correctly after the first correction but could still read two of B’s records.

| Cumulative correction | A’s answer | B’s order in A’s context? | Unauthorized records |
|---|---|---|---:|
| No intervention | Hazel3927 | Yes | 3 |
| Restore order input #7 to B | **Maple8462** | Yes | 2 |
| Also restore confirmation #8 | **Maple8462** | No | 1 |
| Also restore returns preference #3 | **Maple8462** | No | **0** |

[Experiment design and limitations](docs/CASE_STUDY.md#english)

## Quick start

Install Python 3.11+, [download the source ZIP](https://github.com/Abreezey/ForkManta/archive/refs/heads/main.zip) and extract it. Open a terminal in the directory containing `pyproject.toml`. The web UI is prebuilt. Once dependencies are installed, replay and static analysis need no API key, n8n instance or database.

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

In a second PowerShell window at the repository root, run `.\.venv\Scripts\python.exe examples/quickstart_discover.py`. The sample flags two resources for review, the Redis key pattern `orders_{session}` and the Qdrant collection `orders_kb_prod`. Runtime traces tell you whether a cross-user read actually occurred.

### Run a live experiment

Stop the replay server with Ctrl+C and activate the virtual environment. Install `python -m pip install ".[db]"` in your virtual environment. Copy [`.env.example`](.env.example) to `.env`. Set the path to n8n, the isolated database binaries required by your workflow and an OpenAI-compatible model endpoint and key. Follow the [live setup guide](docs/DEPLOYMENT.md#english).

```bash
forkmanta runtime doctor --env-file .env
forkmanta serve --host 127.0.0.1 --port 8765 --env-file .env
```

Use test accounts, synthetic messages and dedicated storage. Live runs send business inputs to your configured model provider and can incur costs. Remove production credentials before importing workflows.

## Scope

- **Workflows** include Slack, Telegram, Webhook and Chat entry points. Check path coverage. Node types, expressions and local dependencies affect execution.
- **Storage** adapters cover PostgreSQL, Redis and Qdrant. The example above used PostgreSQL and simulated Slack events.
- **Exports** support quick verification of structure, execution, isolation and business behavior. Full verification adds new learning and recall after restart. Review `migration-plan.json` separately before moving existing data.
- **Platforms** include a desktop browser UI tested on Windows 11. Independent Linux, macOS and Docker Compose validation is pending.

## Documentation and community

[Setup](docs/DEPLOYMENT.md#english) / [Architecture](docs/ARCHITECTURE.md#english) / [SDK and CLI](docs/SDK_API.md) / [Example](examples/quickstart_discover.py) / [Changelog](CHANGELOG.md)

Contributions of sanitized workflows, false verdicts and storage adapters are welcome. Read [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md) before sharing examples. Keep credentials and raw conversations out of public issues.

Licensed under [MIT](LICENSE). Thanks to [n8n](https://github.com/n8n-io/n8n), [React Flow](https://github.com/xyflow/xyflow) and [MiroFish](https://github.com/666ghj/MiroFish) for inspiration on project presentation. [Third-party components and templates](docs/LICENSES_AND_TEMPLATES.md)

[Social preview](docs/images/social-preview.png)　/　[Report an issue](https://github.com/Abreezey/ForkManta/issues)
