# Contributing to ForkManta

Thank you for your interest in contributing to **ForkManta**!

ForkManta is an open-source copy-safety, provenance, counterfactual attribution, and selective remediation platform for AI Agents and automation workflows (licensed under MIT).

## Development Setup

```bash
# 1. Clone and enter ForkManta
cd ForkManta

# 2. Install Python SDK + dev & DB extras in editable mode
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[db,dev]"

# 3. Install & build the desktop web frontend (Node.js 24 recommended)
cd frontend
npm ci
npm run build
```

Return to the repository root and run `python scripts/sync_package_assets.py` to copy the built UI before building a wheel. The bundled replay fixtures stay in place.

## Running Tests

```bash
pytest tests -v
```

All PRs should pass the entire pytest suite and add targeted regression tests for any bug fixes or new security/verification logic.

## Core Engineering & Safety Principles

1. **Evidence over heuristics**: Never fabricate timestamps, verification passes, or causal exclusions. Missing evidence must explicitly degrade to `insufficient_evidence`, `not_verified`, or `inconclusive`.
2. **Permission safety first**: Never mark an experiment or branch as verified safe when provenance evidence is missing (`missing_evidence_count > 0`) or private cross-tenant records remain in a target store.
3. **Never touch production**: Default configurations must bind to `127.0.0.1` loopback sandboxes and never write back to production databases or credentials.
4. **No secrets or local paths**: Never commit API keys, `.env` files, personal machine paths, or raw customer data.

## Pull Request Checklist

- [ ] Code is clean, typed, and well-scoped.
- [ ] Unit / regression tests added and passing (`pytest tests -v`).
- [ ] Frontend builds cleanly (`npm run build`) if UI files were modified.
- [ ] Documentation (`README.md`, `README_EN.md`, `docs/`) updated if user-facing behavior changed.
- [ ] Verified no API keys, credentials, or personal paths were introduced.
