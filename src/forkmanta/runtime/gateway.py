"""Server-side isolated OpenAI-compatible Model & Embedding Gateway for ForkManta Runtime.

API keys remain strictly inside this Python process; n8n workflows receive only
per-workflow ephemeral loopback bearer tokens so every LLM & embedding call is
cleanly attributed and audited into `calls.jsonl` with zero secret exposure.
"""
from __future__ import annotations

import base64
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import threading
import time
from typing import Any
from urllib import error, parse, request

from .config import RuntimeConfig
from .databases import stop_proc


class IsolatedModelGateway:
    def __init__(self, root: Path, stack: ExitStack, cfg: RuntimeConfig, *, vectors: bool = False):
        self.root = Path(root)
        self.cfg = cfg
        self.token = secrets.token_hex(24)
        self.tokens: dict[str, dict[str, Any]] = {self.token: dict(tid=None, side=None)}
        self.phases: dict[Any, str] = {}
        self.label = "startup"
        self.log: list[dict[str, Any]] = []
        self._seq = 0
        self.lock = threading.Lock()
        self.vector_lock = threading.Lock()
        self.proc: subprocess.Popen | None = None

        base_url, api_key, model = cfg.resolve_llm_secret()
        if not base_url or not api_key:
            raise RuntimeError(
                "LLM endpoint or API key not configured. Set FORKMANTA_LLM_BASE_URL + FORKMANTA_LLM_API_KEY "
                "or FORKMANTA_ENV_FILE (never expose keys to browser)."
            )
        parsed = parse.urlsplit(base_url)
        if parsed.scheme not in ("https", "http"):
            raise ValueError(f"Unsupported LLM base URL scheme: {parsed.scheme}")
        self.key = api_key
        self.model = model
        self.endpoint = base_url + ("/" if base_url.endswith("/v1") else "/v1/") + "chat/completions"

        if vectors:
            py = cfg.embed_python or sys.executable
            worker_path = Path(__file__).resolve().parent / "embed_worker.py"
            env = os.environ.copy()
            if cfg.embed_model:
                env["FORKMANTA_EMBED_MODEL"] = cfg.embed_model
                env["EMBED_PATH"] = cfg.embed_model
            self.proc = subprocess.Popen(
                [py, "-u", str(worker_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stack.enter_context((self.root / "embed.log").open("wb")),
                text=True,
                encoding="utf8",
                env=env,
            )
            stack.callback(stop_proc, self.proc)

    def issue_token(self, tid: int, side: str) -> str:
        tok = secrets.token_hex(24)
        with self.lock:
            self.tokens[tok] = dict(tid=tid, side=side)
        return tok

    def set_phase(self, tid: int, phase: str) -> None:
        self.phases[tid] = phase

    def ready(self) -> None:
        if self.proc is not None:
            assert self.proc.stdout is not None
            dim = self.proc.stdout.readline().strip()
            if dim != "384":
                raise RuntimeError(f"Expected 384-dimensional local MiniLM embedding worker, got '{dim}'. See embed.log.")

    def record(self, caller: dict[str, Any] | None = None, **info: Any) -> dict[str, Any]:
        with self.lock:
            self._seq += 1
            meta: dict[str, Any] = {}
            if caller:
                if caller.get("tid") is not None:
                    meta["tid"] = caller["tid"]
                if caller.get("side") is not None:
                    meta["side"] = caller["side"]
                if caller.get("tid") in self.phases:
                    meta["stage"] = self.phases[caller["tid"]]
            row = dict(seq=self._seq, phase=self.label, time=time.time(), **meta, **info)
            self.log.append(row)
            with (self.root / "calls.jsonl").open("a", encoding="utf8") as f:
                print(json.dumps(row, ensure_ascii=False), file=f)
            return row

    def embed(self, body: dict[str, Any], caller: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.proc is None or self.proc.stdin is None or self.proc.stdout is None:
            raise RuntimeError("Embedding worker not enabled for this sandbox run")
        t_start_ms = time.time() * 1000.0
        texts = body["input"]
        if isinstance(texts, str):
            texts = [texts]
        with self.vector_lock:
            self.proc.stdin.write(json.dumps(texts) + "\n")
            self.proc.stdin.flush()
            vectors = json.loads(self.proc.stdout.readline())
        t_end_ms = time.time() * 1000.0
        self.record(caller=caller, kind="embedding", inputs=texts, t_start_ms=t_start_ms, t_end_ms=t_end_ms)
        if body.get("encoding_format") == "base64":
            vectors = [base64.b64encode(struct.pack("<384f", *v)).decode() for v in vectors]
        return dict(
            object="list",
            model="all-MiniLM-L6-v2",
            data=[dict(object="embedding", index=i, embedding=v) for i, v in enumerate(vectors)],
            usage=dict(prompt_tokens=0, total_tokens=0),
        )

    def chat(self, body: dict[str, Any], caller: dict[str, Any] | None = None) -> dict[str, Any]:
        req_body: dict[str, Any] = {k: body[k] for k in ("messages", "tools") if body.get(k)}
        req_body.update(model=self.model, temperature=0, max_tokens=600, stream=False)
        if "siliconflow" in self.endpoint.lower() or "deepseek" in self.model.lower():
            req_body["enable_thinking"] = False
        start = time.monotonic()
        t_start_ms = time.time() * 1000.0
        answer = None
        for attempt in range(3):
            try:
                r = request.Request(
                    self.endpoint,
                    data=json.dumps(req_body).encode(),
                    headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"},
                )
                with request.urlopen(r, timeout=70) as resp:
                    answer = json.load(resp)
                break
            except error.HTTPError as exc:
                self.record(caller=caller, kind="error", code=exc.code)
                if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise
            except OSError:
                self.record(caller=caller, kind="error", code="transport")
                if attempt == 2:
                    raise
            time.sleep(2 + attempt * 2)
        assert answer is not None
        t_end_ms = time.time() * 1000.0
        msg = answer["choices"][0]["message"]
        msg.pop("reasoning_content", None)
        tc_ids = [t["id"] for t in (msg.get("tool_calls") or []) if isinstance(t, dict) and t.get("id")]
        self.record(
            caller=caller,
            kind="chat",
            model=answer.get("model", self.model),
            messages=req_body["messages"],
            tools=[t["function"]["name"] for t in req_body.get("tools", [])],
            tool_call_ids=tc_ids,
            reply=msg,
            usage=answer.get("usage", {}),
            elapsed=round(time.monotonic() - start, 2),
            t_start_ms=t_start_ms,
            t_end_ms=t_end_ms,
        )
        return answer

    def handler(self):
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve_mock_tool(self, method: str, path: str, body: Any = None):
                tool_slug = path.removeprefix("/mock-tool/").strip("/") or "tool"
                gateway.record(
                    caller=dict(tid="generic", side="mock"),
                    kind="mock_tool",
                    method=method,
                    tool=tool_slug,
                    path=path,
                    body=body,
                )
                payload = dict(
                    ok=True,
                    stubbed=True,
                    source="forkmanta_controlled_mock_tool",
                    tool=tool_slug,
                    items=[],
                    message=f"Controlled local mock response for external tool '{tool_slug}' (no outbound network call).",
                )
                data = json.dumps(payload, ensure_ascii=False).encode("utf8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = parse.urlsplit(self.path).path
                if path.startswith("/mock-tool/"):
                    return self._serve_mock_tool("GET", path, None)
                return self.send_error(404)

            def do_POST(self):
                path = parse.urlsplit(self.path).path
                if path.startswith("/mock-tool/"):
                    clen = int(self.headers.get("Content-Length") or "0")
                    raw = self.rfile.read(clen) if clen > 0 else b""
                    try:
                        body = json.loads(raw.decode("utf8")) if raw else None
                    except Exception:
                        body = raw.decode("utf8", errors="replace")[:300]
                    return self._serve_mock_tool("POST", path, body)
                auth = self.headers.get("Authorization") or ""
                tok = auth[7:] if auth.startswith("Bearer ") else None
                with gateway.lock:
                    caller = gateway.tokens.get(tok)
                if caller is None:
                    return self.send_error(403)
                try:
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if path == "/v1/embeddings":
                        result = gateway.embed(body, caller=caller)
                    elif path == "/v1/chat/completions":
                        result = gateway.chat(body, caller=caller)
                    else:
                        gateway.record(caller=caller, kind="unexpected_path", path=path)
                        return self.send_error(404)
                except Exception as exc:
                    gateway.record(caller=caller, kind="gateway_error", error=type(exc).__name__)
                    return self.send_error(502, "Local gateway failure")

                mime = "application/json"
                if body.get("stream") and "choices" in result:
                    mime = "text/event-stream"
                    choice = result["choices"][0]
                    delta = choice["message"]
                    for i, tool in enumerate(delta.get("tool_calls") or []):
                        tool["index"] = i
                    chunks = [
                        dict(index=0, delta=delta, finish_reason=None),
                        dict(index=0, delta={}, finish_reason=choice["finish_reason"]),
                    ]

                    def _chunk(row):
                        out = dict(
                            id=result["id"],
                            object="chat.completion.chunk",
                            created=result["created"],
                            model=result["model"],
                            choices=[row],
                        )
                        if row["finish_reason"]:
                            out["usage"] = result["usage"]
                        return "data: " + json.dumps(out) + "\n\n"

                    data = ("".join(map(_chunk, chunks)) + "data: [DONE]\n\n").encode()
                else:
                    data = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler
