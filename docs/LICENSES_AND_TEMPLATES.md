# ForkManta Third-Party Licenses, Runtime Boundaries & Public Template Provenance

## 1. ForkManta Original Code License

- **ForkManta** (`ForkManta/src/forkmanta/`, `ForkManta/frontend/`, `ForkManta/tests/`, `ForkManta/docs/`) is licensed under the **MIT License**.
- Design & interaction research referenced the public product experience of [MiroFish](https://github.com/666ghj/MiroFish) (AGPL-3.0) at a conceptual UX level only; the ForkManta interface and branding are independent.

## 2. Python & Frontend Dependencies (Direct)

| Component | Package | License | Bundled in Wheel? |
|---|---|---|---|
| Web API | `fastapi`, `uvicorn`, `httpx`, `python-multipart` | MIT / BSD-3-Clause | Declared dependency |
| Optional DB Drivers | `psycopg[binary]`, `redis` | LGPL-3.0 / MIT | Optional `[db]` extra |
| Frontend Build | `react`, `react-dom`, `@xyflow/react`, `lucide-react`, `vite` | MIT | Built static bundle (`static_ui/`) |

## 3. External Runtime Binaries (NOT Bundled in ForkManta Wheel)

ForkManta's Python wheel **does not redistribute** n8n, PostgreSQL, Redis, Qdrant, or LLM weights. Users provide or install them locally (or via `docker-compose.runtime.yml`):

| External Tool | Upstream License | How ForkManta Uses It |
|---|---|---|
| **n8n** | Sustainable Use License (fair-code) | Invoked as an external user-installed process (`FORKMANTA_N8N_BIN`) in an isolated per-run SQLite sandbox. |
| **PostgreSQL** | PostgreSQL License (permissive) | Ephemeral local cluster (`FORKMANTA_PG_BIN`) or isolated external URL (`FORKMANTA_PG_URL`). |
| **Redis** | RSALv2 / SSPLv1 / AGPLv3 (v8+) | Ephemeral local loopback process (`FORKMANTA_REDIS_BIN`) or isolated external URL (`FORKMANTA_REDIS_URL`). |
| **Qdrant** | Apache-2.0 | Ephemeral local loopback process (`FORKMANTA_QDRANT_BIN`) or isolated external URL (`FORKMANTA_QDRANT_URL`). |
| **all-MiniLM-L6-v2** | Apache-2.0 | Optional local 384d embedding worker (`FORKMANTA_EMBED_MODEL`). |

## 4. Public n8n Workflow Templates Provenance & Redistribution Policy

- Public n8n community templates including [Slack #5749](https://n8n.io/workflows/5749/) from `https://n8n.io/workflows/<id>` (e.g., `8238`, `5508`, `8081`, `14057`, `18825`, `22827`, `6829`, `7661`, `14782`, `23502`, etc.) were used strictly for local research evaluation and compatibility verification.
- **No third-party n8n community workflow JSON files are redistributed inside the ForkManta PyPI wheel (`forkmanta-*.whl`).**
- The wheel bundles only small sanitized/derived experiment summaries (`bundled_cases/`) for offline UI exploration; developers upload their own workflow JSON files or download public templates directly from n8n.io when running local isolated tests.
