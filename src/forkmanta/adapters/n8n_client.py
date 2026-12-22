"""Read-only n8n REST API connector for discovering and importing live workflows safely.

Strict safety guarantee: this client ONLY executes HTTP GET requests. It NEVER modifies,
activates, deactivates, deletes, or triggers workflows on the connected n8n instance.
"""
from typing import Any
import httpx


class N8nReadOnlyClient:
    """Connects to an existing n8n instance in strict read-only mode."""

    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = (api_key or "").strip()
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.api_key:
            h["X-N8N-API-KEY"] = self.api_key
        return h

    def test_connection(self) -> dict[str, Any]:
        """Verify reachability and read-only workflow listing without mutating anything."""
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            for endpoint in ("/api/v1/workflows?limit=5", "/rest/workflows"):
                try:
                    resp = client.get(f"{self.base_url}{endpoint}", headers=self._headers())
                    if resp.status_code == 200:
                        data = resp.json()
                        items = data.get("data", data) if isinstance(data, dict) else data
                        return dict(
                            connected=True,
                            read_only=True,
                            endpoint=endpoint,
                            workflow_sample_count=len(items) if isinstance(items, list) else 0,
                        )
                    if resp.status_code in (401, 403):
                        return dict(
                            connected=False,
                            read_only=True,
                            status_code=resp.status_code,
                            error="Authentication required: provide a read-only n8n API key (X-N8N-API-KEY).",
                        )
                except Exception as exc:
                    last_err = str(exc)
            return dict(
                connected=False,
                read_only=True,
                error=locals().get("last_err", f"Unable to reach n8n API at {self.base_url}"),
            )

    def list_workflows(self, limit: int = 100) -> list[dict[str, Any]]:
        """List workflows from the connected n8n instance (read-only GET)."""
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            resp = client.get(
                f"{self.base_url}/api/v1/workflows",
                params={"limit": limit},
                headers=self._headers(),
            )
            resp.raise_for_status()
            payload = resp.json()
            rows = payload.get("data", payload) if isinstance(payload, dict) else payload
            out = []
            for wf in rows or []:
                if not isinstance(wf, dict):
                    continue
                nodes = wf.get("nodes") or []
                out.append(dict(
                    id=str(wf.get("id", "")),
                    name=wf.get("name") or f"Workflow {wf.get('id')}",
                    active=bool(wf.get("active")),
                    node_count=len(nodes),
                    updated_at=wf.get("updatedAt"),
                    has_code_nodes=any(
                        "code" in str(n.get("type", "")).lower() or "function" in str(n.get("type", "")).lower()
                        for n in nodes if isinstance(n, dict)
                    ),
                ))
            return out

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        """Fetch full workflow JSON definition (read-only GET)."""
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            resp = client.get(
                f"{self.base_url}/api/v1/workflows/{workflow_id}",
                headers=self._headers(),
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("data", data) if isinstance(data, dict) and "nodes" not in data else data
