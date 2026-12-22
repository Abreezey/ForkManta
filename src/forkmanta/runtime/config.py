"""Zero-hardcoding configuration resolver for ForkManta Runtime.

Resolution priority (highest -> lowest):
  1. Explicit constructor arguments / CLI flags.
  2. Standard `FORKMANTA_*` environment variables (and `MEMORY_ENV` for `.env` file).
  3. User runtime profile file `<FORKMANTA_HOME>/runtime.json`.
  4. Standard system `PATH` lookup (`n8n`, `pg_ctl`, `redis-server`, `qdrant`, `node`).
  5. Optional local runtime bundle directory if `FORKMANTA_RUNTIME_BIN_DIR` or
     `FORKMANTA_LAB_ROOT` is configured (or an adjacent dev workspace checkout exists).

API keys are NEVER logged, printed, serialized to runtime.json, or sent to browsers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
from typing import Any


def default_forkmanta_home() -> Path:
    env_home = os.environ.get("FORKMANTA_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".forkmanta").resolve()


_PLACEHOLDER_MARKERS = (
    "your_api_key",
    "your-api-key",
    "sk-your",
    "sk-xxx",
    "sk-placeholder",
    "replace_me",
    "replace-me",
    "changeme",
    "placeholder",
    "<your",
)


def _is_placeholder_secret(val: str | None) -> bool:
    if not val:
        return False
    low = val.strip().lower()
    if not low:
        return False
    return any(m in low for m in _PLACEHOLDER_MARKERS) or low in ("xxx", "test", "demo", "none", "null")


def _dotenv_has_forkmanta_keys(path: Path) -> bool:
    kv = _parse_dotenv_file(path)
    return any(
        k.startswith(("FORKMANTA_", "SILICONFLOW_", "OPENAI_"))
        for k in kv.keys()
    )
def _parse_dotenv_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists() or not path.is_file():
        return out
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, _, v = s.partition("=")
            out[k.strip()] = v.strip().strip("\"'")
    except Exception:
        pass
    return out


@dataclass
class RuntimeConfig:
    home_dir: Path
    runs_dir: Path
    node_bin: str | None = None
    n8n_entry: str | None = None  # Either path to n8n JS bin or executable
    n8n_cwd: str | None = None
    pg_bin_dir: str | None = None
    redis_bin: str | None = None
    qdrant_bin: str | None = None
    templates_dir: str | None = None
    embed_python: str | None = None
    embed_model: str | None = None
    llm_base_url: str | None = None
    llm_model: str = "deepseek-ai/DeepSeek-V4.1-Flash"
    llm_api_key_present: bool = False
    llm_api_key_placeholder: bool = False
    llm_env_file: str | None = None
    # Optional external/Docker isolated database URLs (when user runs docker-compose.runtime.yml)
    external_pg_url: str | None = None
    external_redis_url: str | None = None
    external_qdrant_url: str | None = None
    # Non-secret source diagnostics
    discovered_from: dict[str, str] | None = None

    def public_dict(self) -> dict[str, Any]:
        """Return a JSON-safe, secret-free dictionary suitable for doctor/API/status."""
        d = asdict(self)
        d["home_dir"] = str(self.home_dir)
        d["runs_dir"] = str(self.runs_dir)
        return d

    def resolve_llm_secret(self) -> tuple[str | None, str | None, str]:
        """Read (base_url, api_key, model) strictly server-side; never expose key externally."""
        base_url = os.environ.get("FORKMANTA_LLM_BASE_URL") or os.environ.get("SILICONFLOW_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or self.llm_base_url
        raw_api_key = os.environ.get("FORKMANTA_LLM_API_KEY") or os.environ.get("SILICONFLOW_API_KEY") or os.environ.get("OPENAI_API_KEY")
        model = os.environ.get("FORKMANTA_LLM_MODEL") or self.llm_model
        if (not raw_api_key or _is_placeholder_secret(raw_api_key) or not base_url) and self.llm_env_file:
            kv = _parse_dotenv_file(Path(self.llm_env_file))
            base_url = base_url or kv.get("FORKMANTA_LLM_BASE_URL") or kv.get("SILICONFLOW_BASE_URL") or kv.get("OPENAI_BASE_URL")
            cand_key = kv.get("FORKMANTA_LLM_API_KEY") or kv.get("SILICONFLOW_API_KEY") or kv.get("OPENAI_API_KEY")
            if not raw_api_key or _is_placeholder_secret(raw_api_key):
                raw_api_key = cand_key or raw_api_key
            model = os.environ.get("FORKMANTA_LLM_MODEL") or kv.get("FORKMANTA_LLM_MODEL") or model
        api_key = None if _is_placeholder_secret(raw_api_key) else (raw_api_key or None)
        return (base_url.rstrip("/") if base_url else None), api_key, model

    @classmethod
    def load(
        cls,
        *,
        home_dir: str | Path | None = None,
        runs_dir: str | Path | None = None,
        lab_root: str | Path | None = None,
        env_file: str | Path | None = None,
    ) -> "RuntimeConfig":
        home = Path(home_dir).expanduser().resolve() if home_dir else default_forkmanta_home()
        profile_path = home / "runtime.json"
        profile: dict[str, Any] = {}
        if profile_path.exists():
            try:
                profile = json.loads(profile_path.read_text(encoding="utf8"))
            except Exception:
                profile = {}

        # Optional local runtime root (explicit arg > env > profile > sibling repo checkout if present)
        bundle_root: Path | None = None
        if lab_root:
            cand = Path(lab_root).expanduser().resolve()
            if cand.exists():
                bundle_root = cand
        if bundle_root is None and os.environ.get("FORKMANTA_LAB_ROOT"):
            cand = Path(os.environ["FORKMANTA_LAB_ROOT"]).expanduser().resolve()
            if cand.exists():
                bundle_root = cand
        if bundle_root is None and profile.get("runtime_bundle_root"):
            cand = Path(profile["runtime_bundle_root"]).expanduser().resolve()
            if cand.exists():
                bundle_root = cand
        if bundle_root is None:
            pkg_root = Path(__file__).resolve().parents[3]
            sibling = pkg_root.parent / "control_code" / "forkmanta"
            if (sibling / "ai_lab" / "templates").exists():
                bundle_root = sibling

        sources: dict[str, str] = {}

        # Resolve .env file FIRST so users who create `./.env` per README get all FORKMANTA_* settings recognized!
        env_file_cands: list[tuple[str, str | None]] = []
        if env_file:
            env_file_cands.append(("cli:--env-file", str(env_file)))
        if os.environ.get("FORKMANTA_ENV_FILE"):
            env_file_cands.append(("env:FORKMANTA_ENV_FILE", os.environ["FORKMANTA_ENV_FILE"]))
        if os.environ.get("MEMORY_ENV"):
            env_file_cands.append(("env:MEMORY_ENV", os.environ["MEMORY_ENV"]))
        if profile.get("llm_env_file"):
            env_file_cands.append(("runtime.json", str(profile["llm_env_file"])))
        cwd_env = Path.cwd() / ".env"
        if cwd_env.exists() and _dotenv_has_forkmanta_keys(cwd_env):
            env_file_cands.append(("cwd:.env", str(cwd_env)))
        home_env = home / ".env"
        if home_env.exists() and _dotenv_has_forkmanta_keys(home_env):
            env_file_cands.append(("home:.env", str(home_env)))
        if bundle_root and len(bundle_root.parents) >= 3:
            maybe_ev = bundle_root.parents[2] / "Event" / ".env"
            if maybe_ev.exists():
                env_file_cands.append(("workspace_env", str(maybe_ev)))

        llm_env_file: str | None = None
        dotenv_kv: dict[str, str] = {}
        for lbl, cand in env_file_cands:
            if cand and Path(cand).expanduser().exists():
                llm_env_file = str(Path(cand).expanduser().resolve())
                sources["llm_env_file"] = lbl
                dotenv_kv = _parse_dotenv_file(Path(llm_env_file))
                break

        eff_runs = (
            Path(runs_dir).expanduser().resolve()
            if runs_dir
            else Path(os.environ["FORKMANTA_RUNTIME_RUNS_DIR"]).expanduser().resolve()
            if os.environ.get("FORKMANTA_RUNTIME_RUNS_DIR")
            else Path(dotenv_kv["FORKMANTA_RUNTIME_RUNS_DIR"]).expanduser().resolve()
            if dotenv_kv.get("FORKMANTA_RUNTIME_RUNS_DIR")
            else (bundle_root / "runs")
            if (bundle_root and (bundle_root / "runs").exists())
            else (home / "runtime" / "runs")
        )

        def _pick(env_key: str, prof_key: str, fallbacks: list[tuple[str, str | None]]) -> str | None:
            v = os.environ.get(env_key)
            if v:
                sources[prof_key] = f"env:{env_key}"
                return v
            if profile.get(prof_key):
                sources[prof_key] = "runtime.json"
                return str(profile[prof_key])
            if dotenv_kv.get(env_key):
                sources[prof_key] = f"dotenv:{sources.get('llm_env_file', '.env')}:{env_key}"
                return dotenv_kv[env_key]
            for src_label, cand in fallbacks:
                if cand and Path(cand).exists():
                    sources[prof_key] = src_label
                    return str(cand)
            return None

        node_bin = _pick("FORKMANTA_NODE_BIN", "node_bin", [("PATH", shutil.which("node"))])

        n8n_cands: list[tuple[str, str | None]] = []
        if bundle_root:
            n8n_cands.append(("bundle", str(bundle_root / "node_modules" / "n8n" / "bin" / "n8n")))
        n8n_cands.append(("PATH", shutil.which("n8n")))
        n8n_entry = _pick("FORKMANTA_N8N_BIN", "n8n_entry", n8n_cands)
        n8n_cwd = str(bundle_root) if (bundle_root and n8n_entry and str(bundle_root) in str(n8n_entry)) else str(home)

        pg_cands: list[tuple[str, str | None]] = []
        if bundle_root:
            pg_cands.append(("bundle", str(bundle_root / "ai_lab" / "bin" / "package" / "native" / "bin")))
        pg_ctl = shutil.which("pg_ctl")
        if pg_ctl:
            pg_cands.append(("PATH", str(Path(pg_ctl).parent)))
        pg_bin_dir = _pick("FORKMANTA_PG_BIN", "pg_bin_dir", pg_cands)

        rd_cands: list[tuple[str, str | None]] = []
        if bundle_root:
            rd_root = bundle_root / "ai_lab" / "bin" / "redis"
            if rd_root.exists():
                for hit in sorted(rd_root.glob("**/redis-server*")):
                    if hit.is_file() and hit.suffix in ("", ".exe"):
                        rd_cands.append(("bundle", str(hit)))
        rd_cands.append(("PATH", shutil.which("redis-server")))
        redis_bin = _pick("FORKMANTA_REDIS_BIN", "redis_bin", rd_cands)

        qd_cands: list[tuple[str, str | None]] = []
        if bundle_root:
            for nm in ("qdrant.exe", "qdrant"):
                qd_cands.append(("bundle", str(bundle_root / "ai_lab" / "bin" / "qdrant" / nm)))
        qd_cands.append(("PATH", shutil.which("qdrant")))
        qdrant_bin = _pick("FORKMANTA_QDRANT_BIN", "qdrant_bin", qd_cands)

        tpl_cands: list[tuple[str, str | None]] = []
        if bundle_root:
            tpl_cands.append(("bundle", str(bundle_root / "ai_lab" / "templates")))
        tpl_cands.append(("home", str(home / "templates")))
        templates_dir = _pick("FORKMANTA_TEMPLATES_DIR", "templates_dir", tpl_cands)

        emb_cands: list[tuple[str, str | None]] = []
        if os.environ.get("ML_PYTHON"):
            emb_cands.append(("env:ML_PYTHON", os.environ["ML_PYTHON"]))
        if bundle_root and len(bundle_root.parents) >= 3:
            maybe_ml = bundle_root.parents[2] / "Cognition" / ".venv_wemm_local" / "Scripts" / "python.exe"
            if maybe_ml.exists():
                emb_cands.append(("workspace_ml", str(maybe_ml)))
        embed_python = _pick("FORKMANTA_EMBED_PYTHON", "embed_python", emb_cands)

        mdl_cands: list[tuple[str, str | None]] = []
        if os.environ.get("EMBED_PATH"):
            mdl_cands.append(("env:EMBED_PATH", os.environ["EMBED_PATH"]))
        if bundle_root and len(bundle_root.parents) >= 3:
            maybe_mdl = bundle_root.parents[2] / "Cog" / "models" / "p7_sota" / "all_minilm_l6_v2"
            if maybe_mdl.exists():
                mdl_cands.append(("workspace_model", str(maybe_mdl)))
        embed_model = _pick("FORKMANTA_EMBED_MODEL", "embed_model", mdl_cands)

        # External DB URLs also honor `.env` (for Docker Compose / standalone isolated DB)
        ext_pg = os.environ.get("FORKMANTA_PG_URL") or profile.get("external_pg_url") or dotenv_kv.get("FORKMANTA_PG_URL")
        ext_rd = os.environ.get("FORKMANTA_REDIS_URL") or profile.get("external_redis_url") or dotenv_kv.get("FORKMANTA_REDIS_URL")
        ext_qd = os.environ.get("FORKMANTA_QDRANT_URL") or profile.get("external_qdrant_url") or dotenv_kv.get("FORKMANTA_QDRANT_URL")

        raw_key_any = (
            os.environ.get("FORKMANTA_LLM_API_KEY")
            or os.environ.get("SILICONFLOW_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or dotenv_kv.get("FORKMANTA_LLM_API_KEY")
            or dotenv_kv.get("SILICONFLOW_API_KEY")
            or dotenv_kv.get("OPENAI_API_KEY")
        )
        if os.environ.get("FORKMANTA_LLM_API_KEY") or os.environ.get("SILICONFLOW_API_KEY") or os.environ.get("OPENAI_API_KEY"):
            sources["llm_api_key"] = "env"
        elif dotenv_kv.get("FORKMANTA_LLM_API_KEY") or dotenv_kv.get("SILICONFLOW_API_KEY") or dotenv_kv.get("OPENAI_API_KEY"):
            sources["llm_api_key"] = sources.get("llm_env_file", "dotenv")

        cfg = cls(
            home_dir=home,
            runs_dir=eff_runs,
            node_bin=node_bin,
            n8n_entry=n8n_entry,
            n8n_cwd=n8n_cwd,
            pg_bin_dir=pg_bin_dir,
            redis_bin=redis_bin,
            qdrant_bin=qdrant_bin,
            templates_dir=templates_dir,
            embed_python=str(embed_python) if embed_python else None,
            embed_model=str(embed_model) if embed_model else None,
            llm_base_url=os.environ.get("FORKMANTA_LLM_BASE_URL") or profile.get("llm_base_url") or dotenv_kv.get("FORKMANTA_LLM_BASE_URL"),
            llm_model=os.environ.get("FORKMANTA_LLM_MODEL") or profile.get("llm_model") or dotenv_kv.get("FORKMANTA_LLM_MODEL") or "deepseek-ai/DeepSeek-V4.1-Flash",
            llm_env_file=llm_env_file,
            external_pg_url=ext_pg,
            external_redis_url=ext_rd,
            external_qdrant_url=ext_qd,
            discovered_from=sources,
        )
        b_url, api_k, mdl = cfg.resolve_llm_secret()
        cfg.llm_base_url = b_url
        cfg.llm_model = mdl
        cfg.llm_api_key_present = bool(api_k)
        cfg.llm_api_key_placeholder = bool(raw_key_any and not api_k and _is_placeholder_secret(raw_key_any))
        return cfg

    def save_profile(self, *, runtime_bundle_root: str | None = None) -> Path:
        """Save non-secret runtime binary/endpoint profile to `<FORKMANTA_HOME>/runtime.json`."""
        self.home_dir.mkdir(parents=True, exist_ok=True)
        payload = dict(
            node_bin=self.node_bin,
            n8n_entry=self.n8n_entry,
            pg_bin_dir=self.pg_bin_dir,
            redis_bin=self.redis_bin,
            qdrant_bin=self.qdrant_bin,
            templates_dir=self.templates_dir,
            embed_python=self.embed_python,
            embed_model=self.embed_model,
            llm_base_url=self.llm_base_url,
            llm_model=self.llm_model,
            llm_env_file=self.llm_env_file,
            external_pg_url=self.external_pg_url,
            external_redis_url=self.external_redis_url,
            external_qdrant_url=self.external_qdrant_url,
        )
        if runtime_bundle_root:
            payload["runtime_bundle_root"] = runtime_bundle_root
        p = self.home_dir / "runtime.json"
        p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf8")
        return p
