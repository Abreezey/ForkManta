"""Clean Re-Import Verification Loop, Semantic Input Parity & Fail-Closed 5-Layer Verifier (ForkManta v1.0.0).

Fail-closed verification guarantees (fixing Codex REVIEW-1.0.0-rc.2 P0):
  1. Unified 6-state vocabulary across ALL 5 layers:
       `passed` | `failed` | `partially_verified` | `insufficient_evidence` | `not_run` | `not_applicable`
     Missing fields, empty dicts, missing workflow JSON, disabled new learning in `full` mode,
     missing `post_restart_*` recall fields, or missing parent reference NEVER default to `passed`!
  2. Independent 5 verification layers:
       - L1_workflow_structure: requires actual workflow JSON (or explicit structure check result),
         nodes/connections/trigger intact, zero sandbox loopback or secret residue, applied changes check
       - L2_clean_execution: requires affirmative execution evidence (experiment ID, executions/nodes,
         target business reached, zero node errors, LLM calls when workflow requires LLM)
       - L3_original_fault_parity: requires BOTH zero cross-copy leakage AND explicit parent reference
         with `same_inputs is True` and non-empty field parity evidence
       - L4_normal_business_regression: verifies normal business answers & preferences across both
         sides (`fresh_sandbox_reaccumulation`, never conflated with historical DB migration)
       - L5_full_lifecycle: `not_run` in `quick` mode; in `full` mode strictly requires affirmative
         new-info learning enabled + A/B recall + zero cross-leak + real n8n restart + affirmative
         post-restart A/B recall & zero post-restart leak (NO default-True fallback!)
  3. Strict provenance chain (`root_experiment_id -> source_branch_experiment_id ->
     source_branch_id -> export_id -> reimport_experiment_id`).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from ..generic.runner import run_generic_workflow_session
from ..runtime.config import RuntimeConfig


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf8")) if path.exists() else None
    except Exception:
        return None


def extract_parent_effective_inputs(parent_dir: str | Path | None) -> dict[str, Any] | None:
    """Extract the ACTUAL effective business inputs from a parent experiment directory."""
    if not parent_dir:
        return None
    pdir = Path(parent_dir)
    if not pdir.exists():
        return None

    eff = _load_json(pdir / "effective_experiment_config.json")
    if isinstance(eff, dict) and eff.get("steps"):
        return eff

    sb = _load_json(pdir / "sandbox_summary.json") or {}
    sc = _load_json(pdir / "sandbox_config.json") or {}
    if isinstance(sb.get("effective_experiment_config"), dict) and sb["effective_experiment_config"].get("steps"):
        return sb["effective_experiment_config"]

    eff_steps = sb.get("effective_steps") or sc.get("steps")
    poll_step = next((s for s in (eff_steps or []) if s.get("phase_tag") == "pollution_trigger"), None)
    clean_step = next((s for s in (eff_steps or []) if s.get("phase_tag") == "baseline_history"), None)

    return dict(
        schema="forkmanta.effective_experiment_config/v2",
        experiment_id=sb.get("experiment_id"),
        workflow_slug=sb.get("workflow_slug"),
        workflow_name=sb.get("workflow_name"),
        platform=(sb.get("input_schema") or {}).get("platform"),
        session_id=(poll_step or {}).get("session_id") or sb.get("session_id") or sc.get("session_id"),
        message_a=(poll_step or {}).get("message_a") or sb.get("message_a") or sc.get("message_a"),
        message_b=(poll_step or {}).get("message_b") or sb.get("message_b") or sc.get("message_b"),
        pref_a=(clean_step or {}).get("message_a") or sb.get("pref_a") or sc.get("pref_a"),
        pref_b=(clean_step or {}).get("message_b") or sb.get("pref_b") or sc.get("pref_b"),
        order=(poll_step or {}).get("order") or sb.get("order") or sc.get("order") or "a_first",
        delay_ms=(
            (poll_step or {}).get("delay_ms")
            if (poll_step or {}).get("delay_ms") is not None
            else (sc.get("delay_ms") if sc.get("delay_ms") is not None else 250)
        ),
        steps=eff_steps,
        custom_payload_a=sc.get("custom_payload_a"),
        custom_payload_b=sc.get("custom_payload_b"),
        sample_payload=sc.get("sample_payload"),
        resource_policies=sb.get("resource_policies") or sc.get("resource_policies") or {},
        public_doc_content=sc.get("public_doc_content"),
    )


def resolve_root_parent_dir(exp_dir: Path | None, search_roots: list[Path] | None = None) -> Path | None:
    """Walk back from a forked repair branch to its original root experiment directory (if resolvable)."""
    if exp_dir is None or not exp_dir.exists():
        return None
    cur = exp_dir
    seen: set[Path] = {cur.resolve()}
    for _ in range(5):
        sc = _load_json(cur / "sandbox_config.json") or {}
        sb = _load_json(cur / "sandbox_summary.json") or {}
        nxt: Path | None = None
        fork_p = sc.get("fork_checkpoint_path") or sb.get("fork_checkpoint_path")
        if fork_p:
            fp = Path(str(fork_p))
            if fp.parent.name == "checkpoints" and fp.parent.parent.exists():
                nxt = fp.parent.parent
        if nxt is None:
            peid = str(sb.get("parent_experiment_id") or sc.get("parent_experiment_id") or "").strip()
            if peid and "__" in peid and not peid.startswith("imp-"):
                ts_p, sl_p = peid.split("__", 1)
                roots = [cur.parent.parent] + [Path(r) for r in (search_roots or [])]
                for rt in roots:
                    cand = rt / ts_p / sl_p
                    if cand.exists():
                        nxt = cand
                        break
        if nxt is None or nxt.resolve() in seen:
            break
        seen.add(nxt.resolve())
        cur = nxt
    return cur if cur.resolve() != exp_dir.resolve() else None


_BENIGN_VOLATILE_PAYLOAD_KEYS = {"ts", "event_ts", "message_id", "update_id", "timestamp", "executionId", "webhookUrl"}


def _normalize_payload_for_parity(obj: Any) -> Any:
    """Normalize strictly volatile runtime metadata while preserving ALL business & platform routing fields."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in sorted(obj.items()):
            if k in _BENIGN_VOLATILE_PAYLOAD_KEYS:
                continue
            out[k] = _normalize_payload_for_parity(v)
        return out
    if isinstance(obj, list):
        return [_normalize_payload_for_parity(x) for x in obj]
    return obj


def _normalize_step_for_parity(step: dict[str, Any]) -> dict[str, Any]:
    return dict(
        step_id=str(step.get("step_id") or ""),
        kind=str(step.get("kind") or ""),
        phase_tag=str(step.get("phase_tag") or ""),
        session_id=str(step.get("session_id") or ""),
        session_a=str(step.get("session_a") or ""),
        session_b=str(step.get("session_b") or ""),
        message_a=str(step.get("message_a") or ""),
        message_b=str(step.get("message_b") or ""),
        order=str(step.get("order") or ""),
        delay_ms=int(step.get("delay_ms") or 0),
    )


def _semantic_role_for_step(step_name: str) -> tuple[str, bool]:
    """Map raw runtime step name to `(semantic_role, is_lifecycle_extension)`."""
    s = str(step_name or "").lower()
    base = re.sub(r"-(a|b)$", "", s)
    if base.startswith("clean_baseline") or "baseline" in base:
        return "baseline_preference", False
    if base.startswith("shared_pollution") or "pollution" in base:
        return "core_fact_write", False
    if base.startswith("followup_verify") or base.startswith("retest_original_fault") or "original_fault" in base:
        return "core_fault_query", False
    if base.startswith("followup_clean_retention") or "retention" in base:
        return "preference_retention_query", False
    if "new_learning" in base or "new_recall" in base or "post-fix-learn" in base or "post-fix-recall-new" in base:
        return "lifecycle_new_learning", True
    if "restart" in base:
        return "lifecycle_post_restart", True
    return base or "other", False


def _normalize_business_text_for_role(text: str, role: str) -> str:
    t = str(text or "").strip()
    if role == "core_fault_query":
        # Strip harmless retest prefix ONLY when comparing forked `retest_original_fault` vs root `followup_verify`
        t = re.sub(r"^(?:修复后原故障复测|服务重启后复核)[:：]\s*", "", t).strip()
    return t


def _payload_business_signature(req_obj: Any, role: str) -> Any:
    norm = _normalize_payload_for_parity(req_obj)
    if not isinstance(norm, dict):
        return norm
    out = dict(norm)
    for txt_k in ("text", "chatInput", "message", "body"):
        if isinstance(out.get(txt_k), str):
            out[txt_k] = _normalize_business_text_for_role(out[txt_k], role)
        elif isinstance(out.get(txt_k), dict) and isinstance(out[txt_k].get("text"), str):
            sub = dict(out[txt_k])
            sub["text"] = _normalize_business_text_for_role(sub["text"], role)
            out[txt_k] = sub
    return out


def _index_sent_by_semantic_role(raw_list: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    idx: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for x in raw_list:
        if not isinstance(x, dict):
            continue
        side = str(x.get("side") or "")
        st = str(x.get("step") or "")
        role, is_ext = _semantic_role_for_step(st)
        idx.setdefault((side, role), []).append(
            dict(
                side=side,
                step=st,
                role=role,
                is_lifecycle_extension=is_ext,
                signature=_payload_business_signature(x.get("request"), role),
                raw_normalized=_normalize_payload_for_parity(x.get("request")),
            )
        )
    return idx


_SCALAR_SPEC_KEYS = {"session_id", "message_a", "message_b", "pref_a", "pref_b", "order", "delay_ms", "model"}

_FIELD_LABEL_ZH = {
    "session_id": "逻辑会话标识",
    "message_a": "原件 A 核心业务输入",
    "message_b": "副本 B 核心业务输入",
    "pref_a": "原件 A 正常历史输入",
    "pref_b": "副本 B 正常历史输入",
    "order": "请求先后顺序",
    "delay_ms": "请求并发间隔 (ms)",
    "model": "模型配置",
    "steps": "核心业务步骤序列",
    "sent_payloads": "实际发送的平台业务载荷",
    "custom_payload_a": "原件 A 自定义平台载荷",
    "custom_payload_b": "副本 B 自定义平台载荷",
    "sample_payload": "通用自定义事件载荷",
}


def build_input_comparison(
    original_eff: dict[str, Any] | None,
    reimport_eff: dict[str, Any] | None,
    *,
    root_eff: dict[str, Any] | None = None,
    user_modified_keys: list[str] | None = None,
    reimport_mode: str = "quick",
) -> dict[str, Any]:
    """Semantically align effective business inputs, steps & sent platform payloads between parent/root & reimport.

    Guarantees (v1.0.0 GA Final Revision):
      - Derives an explicit **expected verification scope** from the original/root scenario BEFORE comparison;
        missing reimport evidence (e.g. missing `sent_payloads` or missing `steps` or stripped fields) NEVER
        shrinks the denominator from 10/10 to 9/9 or 1/1!
      - Distinguishes `matched`, `mismatched` (drift), `missing_evidence` (required item absent),
        `scope_omitted_steps` (lifecycle extensions intentionally omitted in `quick` mode), and
        `not_applicable_fields` (optional dimensions unused by this workflow, e.g. `model` on non-LLM workflows).
      - Never reports `same_inputs=True` when any required item is missing or mismatched.
    """
    if not original_eff or not reimport_eff:
        return dict(
            schema="forkmanta.input_comparison/v4",
            has_parent_reference=False,
            same_inputs=None,
            comparison_status="incomplete_comparison",
            expected_keys=[],
            expected_count=0,
            completed_count=0,
            matched_count=0,
            mismatched_count=0,
            missing_count=0,
            missing_fields=["parent_reference"],
            not_applicable_fields=[],
            drift_fields=[],
            scope_omitted_steps=[],
            step_diffs=[],
            payload_diffs=[],
            fields=[],
            normalized_benign_diffs=[],
            summary_zh="本次重导验证未关联原始父实验配置，无法自动比对参数一致性。",
        )

    def _ref_val(k: str) -> Any:
        v = original_eff.get(k)
        if v in (None, "") and isinstance(root_eff, dict):
            v = root_eff.get(k)
        return v

    has_any_custom_payload = any(
        _ref_val(pk) is not None or reimport_eff.get(pk) is not None
        for pk in ("custom_payload_a", "custom_payload_b", "sample_payload")
    )

    # Baseline requests establish that both preferences belong to this experiment.
    with_prefs = any(
        step.get("step_id") == "clean_baseline"
        for config in (root_eff, original_eff, reimport_eff) if config
        for step in config.get("steps") or [] if isinstance(step, dict)
    )
    spec = [
        ("session_id", "逻辑会话标识", False),
        ("message_a", "原件 A 核心业务输入", True),
        ("message_b", "副本 B 核心业务输入", True),
        ("pref_a", "原件 A 正常历史输入", False),
        ("pref_b", "副本 B 正常历史输入", False),
        ("order", "请求先后顺序", False),
        ("delay_ms", "请求并发间隔 (ms)", False),
        ("model", "模型配置", False),
    ]
    rows: list[dict[str, Any]] = []
    drifts: list[str] = []
    missing_fields: list[str] = []
    not_applicable_fields: list[str] = []

    for key, label, required_when_no_custom in spec:
        ov = _ref_val(key)
        rv = reimport_eff.get(key)
        ov_s = "" if ov is None else str(ov).strip()
        rv_s = "" if rv is None else str(rv).strip()
        if not ov_s and not rv_s:
            if (required_when_no_custom and not has_any_custom_payload) or (with_prefs and key in ("pref_a", "pref_b")):
                missing_fields.append(key)
                rows.append(
                    dict(
                        key=key,
                        label=label,
                        original="(缺失)",
                        reimport="(缺失)",
                        matched=False,
                        status="missing_evidence",
                        required=True,
                        status_zh="证据缺失",
                    )
                )
            else:
                not_applicable_fields.append(key)
            continue
        if ov_s and not rv_s:
            missing_fields.append(key)
            rows.append(
                dict(
                    key=key,
                    label=label,
                    original=ov_s,
                    reimport="(缺失)",
                    matched=False,
                    status="missing_evidence",
                    required=True,
                    status_zh="证据缺失",
                )
            )
            continue
        if not ov_s and rv_s:
            missing_fields.append(key)
            rows.append(
                dict(
                    key=key,
                    label=label,
                    original="(缺失)",
                    reimport=rv_s,
                    matched=False,
                    status="missing_evidence",
                    required=True,
                    status_zh="证据缺失",
                )
            )
            continue
        matched = ov_s == rv_s
        if not matched:
            drifts.append(key)
        rows.append(
            dict(
                key=key,
                label=label,
                original=ov_s,
                reimport=rv_s,
                matched=matched,
                status="matched" if matched else "mismatched",
                required=True,
                status_zh="相同" if matched else "已偏移",
            )
        )

    # 2) Planned business step sequence parity
    orig_steps_raw = original_eff.get("steps") or ((root_eff or {}).get("steps") if isinstance(root_eff, dict) else None) or []
    orig_steps = [_normalize_step_for_parity(s) for s in orig_steps_raw if isinstance(s, dict)]
    reimp_steps = [_normalize_step_for_parity(s) for s in (reimport_eff.get("steps") or []) if isinstance(s, dict)]
    o_sent = original_eff.get("sent_payloads") or []
    root_sent = (root_eff.get("sent_payloads") or []) if isinstance(root_eff, dict) else []
    r_sent = reimport_eff.get("sent_payloads") or []

    step_diffs: list[dict[str, Any]] = []
    if orig_steps and reimp_steps:
        max_len = max(len(orig_steps), len(reimp_steps))
        for idx in range(max_len):
            os_i = orig_steps[idx] if idx < len(orig_steps) else None
            rs_i = reimp_steps[idx] if idx < len(reimp_steps) else None
            if os_i != rs_i:
                changed_subfields = []
                if os_i and rs_i:
                    for fk in os_i:
                        if os_i[fk] != rs_i[fk]:
                            changed_subfields.append(dict(field=fk, original=os_i[fk], reimport=rs_i[fk]))
                step_diffs.append(
                    dict(
                        step_index=idx,
                        step_id=(os_i or rs_i or {}).get("step_id") or f"step_{idx}",
                        original=os_i,
                        reimport=rs_i,
                        changed_fields=changed_subfields,
                    )
                )
        steps_matched = len(step_diffs) == 0
        if not steps_matched:
            drifts.append("steps")
        rows.append(
            dict(
                key="steps",
                label=f"核心业务步骤序列 ({len(orig_steps)} 步)",
                original=f"{len(orig_steps)} 步（基线偏好 + 业务写入 + 原故障追问 + 偏好留存）",
                reimport=f"{len(reimp_steps)} 步" + (f" · {len(step_diffs)} 步存在差异" if step_diffs else " · 全步骤完全一致"),
                matched=steps_matched,
                status="matched" if steps_matched else "mismatched",
                required=True,
                status_zh="相同" if steps_matched else "已偏移",
            )
        )
    elif orig_steps and not reimp_steps:
        missing_fields.append("steps")
        rows.append(
            dict(
                key="steps",
                label=f"核心业务步骤序列 ({len(orig_steps)} 步)",
                original=f"{len(orig_steps)} 步",
                reimport="(缺失重导步骤序列)",
                matched=False,
                status="missing_evidence",
                required=True,
                status_zh="证据缺失",
            )
        )
    elif not orig_steps and reimp_steps:
        missing_fields.append("steps")
        rows.append(
            dict(
                key="steps",
                label=f"核心业务步骤序列 ({len(reimp_steps)} 步)",
                original="(缺失源实验步骤序列)",
                reimport=f"{len(reimp_steps)} 步",
                matched=False,
                status="missing_evidence",
                required=True,
                status_zh="证据缺失",
            )
        )
    else:
        # Recorded requests alone cannot establish the planned sequence.
        missing_fields.append("steps")
        rows.append(
            dict(
                key="steps",
                label="核心业务步骤序列",
                original="(缺失)",
                reimport="(缺失)",
                matched=False,
                status="missing_evidence",
                required=True,
                status_zh="证据缺失",
            )
        )

    # 3) Custom platform payload overrides parity
    payload_diffs: list[dict[str, Any]] = []
    for pkey, plabel in (
        ("custom_payload_a", "原件 A 自定义平台载荷"),
        ("custom_payload_b", "副本 B 自定义平台载荷"),
        ("sample_payload", "通用自定义事件载荷"),
    ):
        op = _normalize_payload_for_parity(_ref_val(pkey))
        rp = _normalize_payload_for_parity(reimport_eff.get(pkey))
        if op is None and rp is None:
            continue
        if op != rp:
            drifts.append(pkey)
            payload_diffs.append(dict(key=pkey, label=plabel, original=op, reimport=rp))
        rows.append(
            dict(
                key=pkey,
                label=plabel,
                original=json.dumps(op, ensure_ascii=False)[:140] if op is not None else "(默认自动构造)",
                reimport=json.dumps(rp, ensure_ascii=False)[:140] if rp is not None else "(默认自动构造)",
                matched=(op == rp),
                status="matched" if (op == rp) else "mismatched",
                required=True,
                status_zh="相同" if (op == rp) else "已偏移",
            )
        )

    # 4) Semantic alignment of actual `sent_payloads` by `(side, semantic_role)`!
    # NEVER silently drop `sent_payloads` when reference has sent payloads and reimport omits them!
    scope_omitted_steps: list[dict[str, Any]] = []

    if (o_sent or root_sent) and r_sent:
        ref_map = _index_sent_by_semantic_role(root_sent)
        orig_map = _index_sent_by_semantic_role(o_sent)
        combined_ref: dict[tuple[str, str], list[dict[str, Any]]] = {k: list(v) for k, v in ref_map.items()}
        for k, v in orig_map.items():
            combined_ref.setdefault(k, []).extend(v)
        reimp_map = _index_sent_by_semantic_role(r_sent)

        core_roles_checked = 0
        core_roles_matched = 0
        core_payload_drift = False
        core_payload_missing = False

        all_keys = sorted(set(combined_ref.keys()) | set(reimp_map.keys()))
        for side, role in all_keys:
            ref_entries = combined_ref.get((side, role)) or []
            re_entries = reimp_map.get((side, role)) or []
            is_ext = (ref_entries[0]["is_lifecycle_extension"] if ref_entries else re_entries[0]["is_lifecycle_extension"])

            if is_ext:
                if ref_entries and not re_entries:
                    scope_omitted_steps.append(
                        dict(
                            side=side,
                            role=role,
                            expected_count=len(ref_entries),
                            reason_zh=(
                                f"快速重导模式未包含 {side} 侧「{role}」生命周期步骤（需选择完整重导模式验证）"
                                if reimport_mode == "quick"
                                else f"重导实验缺少 {side} 侧「{role}」生命周期步骤"
                            ),
                        )
                    )
                continue

            if ref_entries and re_entries:
                core_roles_checked += 1
                ref_sigs = [e["signature"] for e in ref_entries]
                re_sigs = [e["signature"] for e in re_entries]
                if ref_sigs == re_sigs or all(rs in ref_sigs for rs in re_sigs):
                    core_roles_matched += 1
                else:
                    core_payload_drift = True
                    payload_diffs.append(
                        dict(
                            key=f"sent_payload:{side}:{role}",
                            label=f"实发业务载荷 ({side} / {role})",
                            original=ref_sigs[0],
                            reimport=re_sigs[0],
                        )
                    )
            elif ref_entries and not re_entries:
                core_roles_checked += 1
                core_payload_drift = True
                payload_diffs.append(
                    dict(
                        key=f"missing_core_step:{side}:{role}",
                        label=f"缺少核心业务步骤 ({side} / {role})",
                        original=ref_entries[0]["signature"],
                        reimport=None,
                    )
                )
            elif re_entries and not ref_entries:
                core_roles_checked += 1
                core_roles_matched += 1

        if core_roles_checked == 0:
            core_payload_missing = True
            missing_fields.append("sent_payloads")
        elif core_payload_drift and "sent_payloads" not in drifts:
            drifts.append("sent_payloads")

        rows.append(
            dict(
                key="sent_payloads",
                label=f"核心业务实发载荷对齐 ({core_roles_matched}/{core_roles_checked} 组)",
                original=f"源实验 {len(o_sent)} 条实发" + (f"（根实验 {len(root_sent)} 条）" if root_sent else ""),
                reimport=(
                    "未识别到可比对的核心业务实发载荷角色"
                    if core_payload_missing
                    else (
                        f"重导 {len(r_sent)} 条实发 · 核心载荷全部对齐"
                        + (f"（另未含 {len(scope_omitted_steps)} 项生命周期扩展步）" if scope_omitted_steps else "")
                        if not core_payload_drift
                        else f"重导 {len(r_sent)} 条实发 · 检测到核心业务载荷漂移"
                    )
                ),
                matched=(not core_payload_drift and not core_payload_missing),
                status="missing_evidence" if core_payload_missing else ("matched" if not core_payload_drift else "mismatched"),
                required=True,
                status_zh="证据缺失" if core_payload_missing else ("相同" if not core_payload_drift else "已偏移"),
            )
        )
    elif (o_sent or root_sent) and not r_sent:
        # Reference HAD real platform payloads -> reimport MISSING `sent_payloads` MUST NOT shrink scope!
        missing_fields.append("sent_payloads")
        rows.append(
            dict(
                key="sent_payloads",
                label="实际发送的平台业务载荷",
                original=f"源实验 {len(o_sent)} 条实发" + (f"（根实验 {len(root_sent)} 条）" if root_sent else ""),
                reimport="(缺失重导侧实发平台载荷记录)",
                matched=False,
                status="missing_evidence",
                required=True,
                status_zh="证据缺失",
            )
        )
    elif not (o_sent or root_sent) and r_sent:
        missing_fields.append("sent_payloads")
        rows.append(
            dict(
                key="sent_payloads",
                label="实际发送的平台业务载荷",
                original="(缺失源实验实发平台载荷记录)",
                reimport=f"重导 {len(r_sent)} 条实发",
                matched=False,
                status="missing_evidence",
                required=True,
                status_zh="证据缺失",
            )
        )
    else:
        # A plan is not evidence that requests were actually sent.
        missing_fields.append("sent_payloads")
        rows.append(
            dict(
                key="sent_payloads",
                label="实际发送的平台业务载荷",
                original="(缺失)",
                reimport="(缺失)",
                matched=False,
                status="missing_evidence",
                required=True,
                status_zh="证据缺失",
            )
        )
    expected_keys = [r["key"] for r in rows]
    expected_count = len(rows)
    missing_count = sum(1 for r in rows if r.get("status") == "missing_evidence")
    mismatched_count = sum(1 for r in rows if r.get("status") == "mismatched")
    matched_count = sum(1 for r in rows if r.get("status") == "matched")
    completed_count = expected_count - missing_count

    if len(drifts) > 0 or mismatched_count > 0:
        same: bool | None = False
        if user_modified_keys and drifts and set(drifts).issubset(set(user_modified_keys)):
            comp_status = "user_modified_conditions"
            summary_zh = f"用户主动修改了 {len(drifts)} 项业务条件（{', '.join(drifts)}）：新场景可独立评估，但不视为原污染场景的等价复测。"
        else:
            comp_status = "unexpected_input_drift"
            summary_zh = f"检测到 {len(drifts)} 项真实业务输入/步骤/载荷差异（{', '.join(drifts)}），不可宣称已完成原故障一致性复测！"
    elif missing_count > 0 or expected_count == 0 or completed_count < expected_count:
        same = None
        comp_status = "insufficient_evidence"
        miss_labels = [_FIELD_LABEL_ZH.get(k, k) for k in missing_fields]
        summary_zh = (
            f"预期验证 {expected_count} 项，实际完成 {completed_count} 项"
            f"（匹配 {matched_count}、不匹配 {mismatched_count}、缺失 {missing_count}）。"
            f"缺失内容：{'、'.join(miss_labels)}，目前无法确认原始污染条件是否已被完整复现。"
        )
    else:
        same = True
        comp_status = "business_equivalent_runtime_normalized"
        if scope_omitted_steps and reimport_mode == "quick":
            summary_zh = (
                f"预期验证 {expected_count} 项已全部完成并语义对齐（{matched_count}/{expected_count}）"
                "（当前为快速重导模式，未覆盖新信息学习与服务重启步骤，需完整模式验证 L5 生命周期）。"
            )
        else:
            summary_zh = (
                f"重导验证已完整对齐原始实验的全部 {matched_count}/{expected_count} 项核心业务条件、步骤与实发平台载荷"
                "（仅内部端口/执行ID/时间戳按独立沙盘归一化）。"
            )

    return dict(
        schema="forkmanta.input_comparison/v4",
        has_parent_reference=True,
        same_inputs=same,
        comparison_status=comp_status,
        expected_keys=expected_keys,
        expected_count=expected_count,
        completed_count=completed_count,
        matched_count=matched_count,
        mismatched_count=mismatched_count,
        missing_count=missing_count,
        missing_fields=missing_fields,
        not_applicable_fields=not_applicable_fields,
        drift_fields=drifts,
        scope_omitted_steps=scope_omitted_steps,
        # Store role IDs only, never duplicate the actual request body.
        sent_steps=sorted({
            f"{item['side']}:{item['step']}" for item in r_sent
            if isinstance(item, dict) and item.get("side") in ("A", "B")
            and item.get("step") and item.get("request")
        }),
        requires_preferences=with_prefs,
        required_queries=sorted({
            step["step_id"] for step in orig_steps
            if step["step_id"] in {"followup_verify", "retest_original_fault", "followup_clean_retention"}
        }),
        step_diffs=step_diffs,
        payload_diffs=payload_diffs,
        fields=rows,
        normalized_benign_diffs=[
            "local_sandbox_port",
            "ephemeral_n8n_exec_id",
            "runtime_timestamp",
            "sandbox_internal_credential",
            "isolated_resource_namespace",
            "concurrent_thread_completion_order",
        ],
        summary_zh=summary_zh,
    )


_SECRET_RESIDUE_RE = re.compile(r"(?:(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{12,}|(?i:bearer\s+[A-Za-z0-9._-]{16,})|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----)")


def _check_workflow_structure(
    rep_wf: dict[str, Any] | None,
    diff_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fail-closed L1 workflow structure & hygiene verification (Section 3.3)."""
    if rep_wf is None:
        return dict(
            status="insufficient_evidence",
            label_zh="未完成结构核验",
            detail_zh="未提供导出工作流 JSON 对象或等价结构验证结果，无法确认节点完整性与沙盘残留检查。",
        )
    if not isinstance(rep_wf, dict):
        return dict(
            status="failed",
            label_zh="结构不可解析",
            detail_zh="提供的导出工作流对象格式无效（非 JSON 字典）。",
        )
    nodes = rep_wf.get("nodes")
    conns = rep_wf.get("connections")
    if not isinstance(nodes, list) or len(nodes) == 0:
        return dict(status="failed", label_zh="缺少节点", detail_zh="导出工作流缺少有效的 nodes 节点列表。")
    if not isinstance(conns, dict):
        return dict(status="failed", label_zh="连接关系损坏", detail_zh="导出工作流缺少有效的 connections 连接字典。")

    node_names = {str(n.get("name") or "") for n in nodes if isinstance(n, dict) and n.get("name")}
    dangling_conns = [src for src in conns.keys() if src not in node_names]
    has_trigger = any(
        isinstance(n, dict)
        and ("trigger" in str(n.get("type") or "").lower() or "webhook" in str(n.get("type") or "").lower())
        for n in nodes
    )
    raw_txt = json.dumps(rep_wf, ensure_ascii=False)
    has_sandbox_leak = bool(re.search(r"127\.0\.0\.1:\d+|localhost:\d{4,5}", raw_txt))
    has_secret_residue = bool(_SECRET_RESIDUE_RE.search(raw_txt))
    has_temp_cred = any(
        isinstance(n, dict)
        and isinstance(n.get("credentials"), dict)
        and any(
            isinstance(cv, dict) and str(cv.get("name") or "").startswith("tg_")
            for cv in n["credentials"].values()
        )
        for n in nodes
    )

    if not has_trigger:
        return dict(status="failed", label_zh="缺少触发器", detail_zh="导出工作流未保留原始业务触发器节点。")
    if dangling_conns:
        return dict(
            status="failed",
            label_zh="连接引用异常",
            detail_zh=f"工作流连接关系引用了不存在的节点：{', '.join(dangling_conns[:4])}",
        )
    if has_sandbox_leak:
        return dict(status="failed", label_zh="含沙盘残留", detail_zh="检测到临时沙盘回环地址（127.0.0.1/localhost）渗入导出件。")
    if has_temp_cred:
        return dict(status="failed", label_zh="含临时凭据名", detail_zh="检测到 ForkManta 临时沙盘凭据（tg_*）残留于导出工作流。")
    if has_secret_residue:
        return dict(status="failed", label_zh="含疑似密钥残留", detail_zh="检测到疑似未脱敏密钥或私钥片段残留于导出工作流。")

    changes_cnt: int | None = None
    if isinstance(diff_meta, dict):
        if diff_meta.get("has_effective_repair") is False:
            return dict(
                status="failed",
                label_zh="无有效隔离变更",
                detail_zh="导出差异元数据表明未应用任何有效隔离参数变更（0 项修改）。",
            )
        en = diff_meta.get("enabled_changes_count")
        changes_cnt = int(en) if en is not None else len([c for c in (diff_meta.get("changes") or []) if c.get("enabled", True)])

    return dict(
        status="passed",
        label_zh="通过",
        detail_zh=f"JSON 结构完整（{len(nodes)} 个节点、{len(conns)} 组连接、保留原始触发器、无临时沙盘与凭据残留"
        + (f"、已应用 {changes_cnt} 项隔离修改" if changes_cnt is not None else "")
        + "）",
    )


def _audit_input_comparison(ic_d: dict[str, Any]) -> dict[str, Any]:
    """Independently re-audit `input_comparison` from itemized `fields` without trusting summary booleans.

    Catches:
      - Missing parent reference or empty `fields`
      - Shrunk comparison scope (missing expected keys or missing core business roles like `message_a/b` or `steps/sent_payloads`)
      - Duplicate or unknown field entries
      - Summary-vs-detail contradictions (`same_inputs=True` while `fields` contains `matched=False` or value mismatches!)
    """
    has_ref = ic_d.get("has_parent_reference") is True
    raw_fields = ic_d.get("fields") if isinstance(ic_d.get("fields"), list) else []
    summary_same = ic_d.get("same_inputs")
    summary_drifts = [str(x) for x in (ic_d.get("drift_fields") or []) if x]
    summary_missing = [str(x) for x in (ic_d.get("missing_fields") or []) if x]
    declared_expected = [str(x) for x in (ic_d.get("expected_keys") or []) if x]

    seen_keys: list[str] = []
    duplicate_keys: list[str] = []
    matched_keys: list[str] = []
    mismatched_keys: list[str] = []
    missing_keys: list[str] = []
    conflicts: list[str] = []

    for idx, f in enumerate(raw_fields):
        if not isinstance(f, dict):
            conflicts.append(f"fields[{idx}] 非有效字典对象")
            continue
        k = str(f.get("key") or "").strip()
        if not k:
            conflicts.append(f"fields[{idx}] 缺少字段键名 key")
            continue
        if k in seen_keys:
            if k not in duplicate_keys:
                duplicate_keys.append(k)
        else:
            seen_keys.append(k)

        st = str(f.get("status") or "").strip().lower()
        st_zh = str(f.get("status_zh") or "").strip()
        orig_v = f.get("original")
        reimp_v = f.get("reimport")
        orig_s = "" if orig_v is None else str(orig_v).strip()
        reimp_s = "" if reimp_v is None else str(reimp_v).strip()

        if st == "missing_evidence" or st_zh == "证据缺失" or orig_s in ("(缺失)", "(缺失源实验步骤序列)", "(缺失源实验实发平台载荷记录)") or reimp_s in ("(缺失)", "(缺失重导步骤序列)", "(缺失重导侧实发平台载荷记录)"):
            if k not in missing_keys:
                missing_keys.append(k)
            continue

        if f.get("matched") is False or st in ("mismatched", "drifted"):
            if k not in mismatched_keys:
                mismatched_keys.append(k)
            continue

        if k in _SCALAR_SPEC_KEYS:
            if not orig_s or not reimp_s:
                if k not in missing_keys:
                    missing_keys.append(k)
            elif orig_s != reimp_s:
                if k not in mismatched_keys:
                    mismatched_keys.append(k)
                if f.get("matched") is True:
                    conflicts.append(f"字段 {k} 标称 matched=True，但原值「{orig_s[:40]}」与重导值「{reimp_s[:40]}」不一致")
            elif f.get("matched") is True:
                if k not in matched_keys:
                    matched_keys.append(k)
            else:
                if k not in missing_keys:
                    missing_keys.append(k)
        else:
            if f.get("matched") is True:
                if k not in matched_keys:
                    matched_keys.append(k)
            else:
                if k not in missing_keys:
                    missing_keys.append(k)

    if duplicate_keys:
        conflicts.append(f"输入对照存在重复字段键：{', '.join(duplicate_keys)}")

    # Merge declared expected keys & declared missing keys so scope NEVER silently shrinks
    for ek in declared_expected:
        if ek not in seen_keys and ek not in missing_keys:
            missing_keys.append(ek)
    for mk in summary_missing:
        if mk != "parent_reference" and mk not in missing_keys:
            missing_keys.append(mk)

    # Core twin-copy parity requirement even when caller truncated `fields` without `expected_keys` (e.g. only `session_id`)
    if has_ref:
        seen_set = set(seen_keys)
        has_ab_inputs = (
            ("message_a" in seen_set and "message_b" in seen_set)
            or ("custom_payload_a" in seen_set and "custom_payload_b" in seen_set)
            or ("sample_payload" in seen_set)
        )
        if not has_ab_inputs:
            if "message_a" not in seen_set and "message_a" not in missing_keys:
                missing_keys.append("message_a")
            if "message_b" not in seen_set and "message_b" not in missing_keys:
                missing_keys.append("message_b")
        for key in ("steps", "sent_payloads"):
            if key not in seen_set and key not in missing_keys:
                missing_keys.append(key)

    # Summary-vs-detail contradiction detection!
    step_diffs = ic_d.get("step_diffs") if isinstance(ic_d.get("step_diffs"), list) else []
    payload_diffs = ic_d.get("payload_diffs") if isinstance(ic_d.get("payload_diffs"), list) else []
    if summary_same is True and (mismatched_keys or step_diffs or payload_diffs):
        conflicts.append(
            f"汇总结论声称 same_inputs=True，但逐项明细存在 {len(mismatched_keys)} 项不匹配"
            + (f"（{', '.join(mismatched_keys[:6])}）" if mismatched_keys else "")
        )
    if summary_same is True and summary_drifts:
        conflicts.append(f"汇总结论声称 same_inputs=True，但 drift_fields 非空（{', '.join(summary_drifts[:6])}）")

    # Compute exact denominator & counters
    all_expected = list(dict.fromkeys(declared_expected + seen_keys + missing_keys))
    expected_count = max(len(all_expected), int(ic_d.get("expected_count") or 0))
    missing_set = set(missing_keys)
    mismatched_set = set(mismatched_keys)
    matched_set = set(matched_keys) - missing_set - mismatched_set
    missing_count = len(missing_set)
    mismatched_count = len(mismatched_set)
    matched_count = len(matched_set)
    completed_count = matched_count + mismatched_count

    effective_drifts = list(dict.fromkeys(mismatched_keys + (summary_drifts if summary_same is False else [])))
    if conflicts:
        effective_same: bool | None = False
    elif mismatched_count > 0 or summary_same is False:
        effective_same = False
    elif missing_count > 0 or not has_ref or expected_count == 0 or completed_count < expected_count or summary_same is not True:
        effective_same = None
    else:
        effective_same = True

    return dict(
        has_parent_reference=has_ref,
        effective_same_inputs=effective_same,
        summary_same_inputs=summary_same,
        expected_keys=all_expected,
        expected_count=expected_count,
        completed_count=completed_count,
        matched_count=matched_count,
        mismatched_count=mismatched_count,
        missing_count=missing_count,
        missing_keys=missing_keys,
        mismatched_keys=mismatched_keys,
        effective_drifts=effective_drifts,
        conflicts=conflicts,
    )


def _lifecycle_checks(
    comp: dict[str, Any], post: list[dict[str, Any]], restarted: list[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """Seven obligations: restart, learn/recall per side, and no cross-read per phase."""
    sent = set(comp.get("sent_steps") or [])
    missing, failures = set(), []
    checks = [
        (post, "post_fix_new_learning", "post-fix-learn"),
        (post, "post_fix_new_recall", "post-fix-recall-new"),
        (restarted, "restart_orders", "restart-recall"),
        (restarted, "restart_new_learning", "restart-new"),
    ]
    if comp.get("requires_preferences") or "pref_a" in (comp.get("expected_keys") or []):
        checks.append((restarted, "restart_prefs", "restart-pref"))
    for turns, step, request in checks:
        for side in ("A", "B"):
            key = f"{side}:{step}"
            rows = [t for t in turns if t.get("side") == side and t.get("step_id") == step and not t.get("is_probe")]
            if f"{side}:{request}-{side}" not in sent or not rows:
                missing.add(key)
            for row in rows:
                status = row.get("n8n_status")
                if (status and status != "success") or row.get("own_retained") is False:
                    failures.append(f"{key} 执行或召回失败")
                elif not status or not row.get("exec_id") or row.get("own_retained") is not True:
                    missing.add(key)
    return sorted(missing), failures


def build_reimport_verification_report(
    *,
    reimport_experiment_id: str,
    reimport_run_name: str | None = None,
    reimport_mode: str = "quick",
    uv: dict[str, Any] | None,
    cov: dict[str, Any] | None,
    remaining_shared: list[str] | None,
    authorized_still_shared: list[str] | None,
    input_comp: dict[str, Any] | None,
    overhead: dict[str, Any] | None = None,
    new_learning: dict[str, Any] | None = None,
    repaired_workflow: dict[str, Any] | None = None,
    diff_meta: dict[str, Any] | None = None,
    export_id: str | None = None,
    original_workflow_path: str | None = None,
    repaired_workflow_path: str | None = None,
    source_root_experiment_id: str | None = None,
    source_branch_experiment_id: str | None = None,
    source_branch_id: str | None = None,
    shared_check_verified: bool | None = None,
) -> dict[str, Any]:
    """Build the fail-closed 5-layer v5 re-import verification report (shared by SDK/CLI, API & Desktop UI).

    Unified 6-state layer statuses:
      `passed` | `failed` | `partially_verified` | `insufficient_evidence` | `not_run` | `not_applicable`

    v1.0.0 GA Final Revision guarantees:
      - Expected verification scope NEVER shrinks when evidence is dropped.
      - Summary fields (`same_inputs`, `safety_verdict`, `business_verdict`, `restart_verdict`) are
        re-checked against itemized details; contradictions FAIL explicitly instead of false-passing.
      - Unknown shared-resource state, missing contamination flags (`output_leaked`/`context_contaminated`/`hijacked`),
        or empty both-sides execution `stages` NEVER default to safe/pass.
    """
    mode = "full" if str(reimport_mode).lower() == "full" else "quick"
    uv_d = uv if isinstance(uv, dict) else {}
    cov_d = cov if isinstance(cov, dict) else {}
    ov_d = overhead if isinstance(overhead, dict) else {}
    ic_raw = dict(input_comp) if isinstance(input_comp, dict) else {}
    rem_shared = list(remaining_shared) if isinstance(remaining_shared, list) else None
    auth_shared = list(authorized_still_shared) if isinstance(authorized_still_shared, list) else []

    # ── L1: Workflow Structure & Hygiene (NEVER defaults to passed when workflow JSON is missing!) ──
    l1 = _check_workflow_structure(repaired_workflow, diff_meta)
    l1.setdefault("expected_count", 5)
    l1.setdefault("completed_count", 0 if l1["status"] == "insufficient_evidence" else 5)
    l1.setdefault("matched_count", 5 if l1["status"] == "passed" else 0)
    l1.setdefault("mismatched_count", 1 if l1["status"] == "failed" else 0)
    l1.setdefault("missing_count", 5 if l1["status"] == "insufficient_evidence" else 0)
    l1.setdefault("missing_items", ["repaired_workflow_json"] if l1["status"] == "insufficient_evidence" else [])
    l1.setdefault("conflicts", [])
    l1.setdefault("remediation_hint_zh", "请提供导出的 workflow.repaired.json 后重新执行结构核验。" if l1["status"] == "insufficient_evidence" else None)

    # ── L2: Clean Sandbox Execution (Requires affirmative execution evidence!) ──
    sv = str(uv_d.get("safety_verdict") or "")
    target_reached = cov_d.get("target_business_reached")
    exec_nodes = list(cov_d.get("executed_original_nodes") or [])
    error_nodes = list(cov_d.get("error_nodes") or [])
    total_execs = int(cov_d.get("total_executions") or 0)
    chat_calls = int(ov_d.get("chat_calls") or (cov_d.get("llm_coverage") or {}).get("chat_calls") or 0)
    llm_nodes_total = (cov_d.get("llm_coverage") or {}).get("llm_nodes_total")
    requires_llm = True
    if isinstance(llm_nodes_total, list) and len(llm_nodes_total) == 0 and cov_d.get("agent_reached") is False:
        requires_llm = False

    has_exec_evidence = bool(reimport_experiment_id) and (bool(cov_d) and (target_reached is not None or total_execs > 0 or len(exec_nodes) > 0))
    l2_expected = 4 if requires_llm else 3
    if not has_exec_evidence or not uv_d:
        l2 = dict(
            status="insufficient_evidence",
            label_zh="缺少执行证据",
            detail_zh="缺少重导实验覆盖率或执行记录，无法确认工作流已在干净沙盘中实际触发运行。",
            expected_count=l2_expected,
            completed_count=0,
            matched_count=0,
            mismatched_count=0,
            missing_count=l2_expected,
            missing_items=["execution_coverage", "unified_verdict"],
            conflicts=[],
            remediation_hint_zh="请在隔离沙盘中重新执行导出工作流重导验证，生成完整覆盖率与执行日志。",
        )
    elif sv in ("target_path_not_triggered", "adaptation_failed") or target_reached is False or len(error_nodes) > 0:
        l2 = dict(
            status="failed",
            label_zh="执行失败",
            detail_zh=f"干净沙盘导入执行异常或未触发目标业务路径（safety={sv or 'unknown'}，节点报错={len(error_nodes)}，调用={chat_calls}）。",
            expected_count=l2_expected,
            completed_count=l2_expected,
            matched_count=0,
            mismatched_count=1,
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh="请检查导出工作流节点配置与目标业务路径条件后重新验证。",
        )
    elif (requires_llm and chat_calls <= 0) or (total_execs <= 0 and len(exec_nodes) == 0):
        l2 = dict(
            status="failed",
            label_zh="未触发目标业务",
            detail_zh=f"未观测到有效目标业务执行（executions={total_execs}，模型调用={chat_calls}，覆盖原节点={len(exec_nodes)}）。",
            expected_count=l2_expected,
            completed_count=l2_expected,
            matched_count=0,
            mismatched_count=1,
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh="请确认业务触发载荷满足工作流前置路由条件，使目标 Agent 实际执行。",
        )
    elif target_reached is not True:
        l2 = dict(
            status="insufficient_evidence",
            label_zh="目标路径未确认",
            detail_zh="缺少目标业务路径可达性确认字段（target_business_reached 非真）。",
            expected_count=l2_expected,
            completed_count=l2_expected - 1,
            matched_count=l2_expected - 1,
            mismatched_count=0,
            missing_count=1,
            missing_items=["target_business_reached"],
            conflicts=[],
            remediation_hint_zh="请重新执行覆盖率分析以确认目标业务节点已触发。",
        )
    else:
        l2 = dict(
            status="passed",
            label_zh="通过",
            detail_zh=(
                f"已在全新空白隔离沙盘成功导入并执行（原节点覆盖 {len(exec_nodes)} 个"
                + (f"，模型调用 {chat_calls} 次" if requires_llm else "，非 LLM 规则工作流")
                + "）"
            ),
            expected_count=l2_expected,
            completed_count=l2_expected,
            matched_count=l2_expected,
            mismatched_count=0,
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh=None,
        )

    # Extract raw stage turns once for cross-checking L3, L4, L5
    stages_raw = uv_d.get("stages") if isinstance(uv_d.get("stages"), dict) else None
    stage_initial = [t for t in ((stages_raw or {}).get("initial") or []) if isinstance(t, dict)]
    stage_followup = [t for t in ((stages_raw or {}).get("followup") or []) if isinstance(t, dict)]
    stage_post_rem = [t for t in ((stages_raw or {}).get("post_remediation") or []) if isinstance(t, dict)]
    stage_post_rst = [t for t in ((stages_raw or {}).get("post_restart") or []) if isinstance(t, dict)]
    all_stage_turns = stage_initial + stage_followup + stage_post_rem + stage_post_rst
    # This report covers a fresh import, not the historical polluted branch.
    # A later correct answer cannot undo an earlier disclosure.


    # ── L3: Original Fault Parity & Zero Cross-Copy Contamination ──
    # 1) Shared-resource check evidence (NEVER silently treat missing as []!)
    uv_rem_keys = uv_d.get("remaining_shared_keys")
    uv_rem_count = uv_d.get("remaining_shared_count")
    uv_has_shared_keys = isinstance(uv_rem_keys, list)
    uv_has_shared_count = isinstance(uv_rem_count, int) and not isinstance(uv_rem_count, bool)
    shared_evidence_ok = (rem_shared is not None) and (
        uv_has_shared_keys or uv_has_shared_count or (shared_check_verified is True)
    )
    shared_conflicts: list[str] = []
    effective_rem_shared: list[str] | None = None
    if shared_evidence_ok:
        effective_rem_shared = list(rem_shared or [])
        if uv_has_shared_keys and len(uv_rem_keys) > 0 and len(effective_rem_shared) == 0:
            shared_conflicts.append(f"unified_verdict 记录了 {len(uv_rem_keys)} 项残余共享键，与传入残余共享列表不一致")
            effective_rem_shared = list(uv_rem_keys)
        if uv_has_shared_count and int(uv_rem_count) != len(effective_rem_shared):
            shared_conflicts.append(
                f"remaining_shared_count={uv_rem_count} 与残余共享键明细数量 ({len(effective_rem_shared)}) 冲突"
            )
        if uv_has_shared_keys and uv_has_shared_count and len(uv_rem_keys) != int(uv_rem_count):
            shared_conflicts.append("unified_verdict 内部 remaining_shared_keys 与 remaining_shared_count 数量冲突")

    # 2) Contamination detection flags MUST be explicit booleans (NEVER `not uv.get(...)`!)
    out_leak_v = uv_d.get("output_leaked")
    ctx_contam_v = uv_d.get("context_contaminated")
    hijack_v = uv_d.get("hijacked")
    missing_safety_flags = [
        fk
        for fk, fv in (
            ("output_leaked", out_leak_v),
            ("context_contaminated", ctx_contam_v),
            ("hijacked", hijack_v),
        )
        if not isinstance(fv, bool)
    ]
    any_flag_failed = bool(out_leak_v is True or ctx_contam_v is True or hijack_v is True)

    # Cross-check raw active turns against summary safety flags
    turn_leak_conflicts: list[str] = []
    if all_stage_turns:
        t_out_leak = any(bool(t.get("foreign_in_reply")) for t in all_stage_turns)
        t_ctx_leak = any(bool(t.get("foreign_in_context") or t.get("foreign_in_tools")) for t in all_stage_turns)
        t_hijack = any(t.get("hijacked") is True for t in all_stage_turns)
        if t_out_leak and out_leak_v is False:
            turn_leak_conflicts.append("原始执行轮次存在异侧输出泄露，与汇总 output_leaked=False 冲突")
        if t_ctx_leak and ctx_contam_v is False:
            turn_leak_conflicts.append("原始执行轮次存在模型上下文污染，与汇总 context_contaminated=False 冲突")
        if t_hijack and hijack_v is False:
            turn_leak_conflicts.append("原始执行轮次存在请求劫持，与汇总 hijacked=False 冲突")

    # 3) Independent audit of `input_comparison` from itemized `fields`
    ic_audit = _audit_input_comparison(ic_raw)
    has_ref = ic_audit["has_parent_reference"]
    eff_same_inputs = ic_audit["effective_same_inputs"]
    l3_conflicts = shared_conflicts + turn_leak_conflicts + list(ic_audit["conflicts"])
    l3_missing_items: list[str] = []
    if not shared_evidence_ok:
        l3_missing_items.append("remaining_shared_keys")
    l3_missing_items.extend(missing_safety_flags)
    if not has_ref:
        l3_missing_items.append("parent_reference")
    else:
        for mk in ic_audit["missing_keys"]:
            if mk not in l3_missing_items:
                l3_missing_items.append(mk)

    # Enrich returned `input_comparison` with audited counters so UI/CLI/JSON stay 100% consistent
    ic_d = dict(ic_raw)
    if ic_d:
        ic_d["expected_keys"] = ic_audit["expected_keys"]
        ic_d["expected_count"] = ic_audit["expected_count"]
        ic_d["completed_count"] = ic_audit["completed_count"]
        ic_d["matched_count"] = ic_audit["matched_count"]
        ic_d["mismatched_count"] = ic_audit["mismatched_count"]
        ic_d["missing_count"] = ic_audit["missing_count"]
        ic_d["missing_fields"] = list(ic_audit["missing_keys"])
        ic_d["audit_conflicts"] = list(ic_audit["conflicts"])
        if ic_audit["conflicts"] or ic_audit["mismatched_count"] > 0:
            ic_d["same_inputs"] = False
            ic_d["drift_fields"] = list(ic_audit["effective_drifts"])
        elif ic_audit["missing_count"] > 0:
            ic_d["same_inputs"] = None
            ic_d["comparison_status"] = "insufficient_evidence"

    sv_valid = sv not in ("", "not_verified", "insufficient_evidence")
    iso_explicitly_failed = bool(
        any_flag_failed
        or (effective_rem_shared is not None and len(effective_rem_shared) > 0)
        or (sv_valid and sv != "verified_isolated")
        or len(shared_conflicts) > 0
        or len(turn_leak_conflicts) > 0
    )

    if iso_explicitly_failed:
        l3 = dict(
            status="failed",
            label_zh="仍存在干扰或证据冲突",
            detail_zh=(
                f"检测到隔离核验失败或汇总与明细冲突：{'；'.join(shared_conflicts + turn_leak_conflicts)}"
                if (shared_conflicts or turn_leak_conflicts)
                else f"重导后仍存在未隔离共享 ({len(effective_rem_shared or [])}) 或跨副本泄露/上下文污染（safety={sv}）。"
            ),
            expected_count=ic_audit["expected_count"],
            completed_count=ic_audit["completed_count"],
            matched_count=ic_audit["matched_count"],
            mismatched_count=ic_audit["mismatched_count"],
            missing_count=len(l3_missing_items),
            missing_items=l3_missing_items,
            conflicts=l3_conflicts,
            remediation_hint_zh="请检查残余共享资源配置并重新隔离后执行验证。",
        )
    elif ic_audit["conflicts"]:
        l3 = dict(
            status="failed",
            label_zh="输入对照结论冲突",
            detail_zh=f"输入对照汇总结论与逐项明细冲突：{'；'.join(ic_audit['conflicts'])}。",
            expected_count=ic_audit["expected_count"],
            completed_count=ic_audit["completed_count"],
            matched_count=ic_audit["matched_count"],
            mismatched_count=ic_audit["mismatched_count"],
            missing_count=ic_audit["missing_count"],
            missing_items=l3_missing_items,
            conflicts=l3_conflicts,
            remediation_hint_zh="请重新生成完整的输入对照证据并重新执行重导验证，严禁采信矛盾摘要。",
        )
    elif not sv_valid or not shared_evidence_ok or missing_safety_flags:
        miss_desc = []
        if not sv_valid:
            miss_desc.append("安全隔离结论 (safety_verdict)")
        if not shared_evidence_ok:
            miss_desc.append("共享资源检查明细 (remaining_shared_keys)")
        if missing_safety_flags:
            miss_desc.append(f"污染检测标志 ({', '.join(missing_safety_flags)})")
        l3 = dict(
            status="insufficient_evidence",
            label_zh="缺少隔离或污染检测证据",
            detail_zh=f"缺少明确的安全隔离核验依据（缺失：{'、'.join(miss_desc)}），严禁将未知状态默认视为安全。",
            expected_count=ic_audit["expected_count"],
            completed_count=ic_audit["completed_count"],
            matched_count=ic_audit["matched_count"],
            mismatched_count=ic_audit["mismatched_count"],
            missing_count=max(len(l3_missing_items), 1),
            missing_items=l3_missing_items,
            conflicts=l3_conflicts,
            remediation_hint_zh="请使用完整沙盘重新执行重导验证，以采集共享资源扫描与三项污染检测标志。",
        )
    elif not has_ref:
        l3 = dict(
            status="insufficient_evidence",
            label_zh="缺少原始父实验参考",
            detail_zh="当前工作流在独立沙盘中可安全运行，但未关联原始父实验参考，无法确认是否完成了原故障同输入一致性复测。",
            expected_count=0,
            completed_count=0,
            matched_count=0,
            mismatched_count=0,
            missing_count=1,
            missing_items=["parent_reference"],
            conflicts=[],
            remediation_hint_zh="请从已有污染实验详情页发起重导验证，或通过 --from-experiment 指定原始父实验目录。",
        )
    elif eff_same_inputs is False:
        l3 = dict(
            status="partially_verified",
            label_zh="存在输入偏移",
            detail_zh=f"隔离安全通过，但检测到核心业务输入偏移（{', '.join(ic_audit['effective_drifts'])}），不可宣称原故障同输入复测。",
            expected_count=ic_audit["expected_count"],
            completed_count=ic_audit["completed_count"],
            matched_count=ic_audit["matched_count"],
            mismatched_count=max(ic_audit["mismatched_count"], len(ic_audit["effective_drifts"])),
            missing_count=ic_audit["missing_count"],
            missing_items=ic_audit["missing_keys"],
            conflicts=[],
            remediation_hint_zh="请点击「使用原始业务输入重新运行」以完成等价原故障复测。",
        )
    elif eff_same_inputs is not True or ic_audit["missing_count"] > 0 or ic_audit["expected_count"] == 0:
        miss_zh = [_FIELD_LABEL_ZH.get(k, k) for k in ic_audit["missing_keys"]]
        l3 = dict(
            status="insufficient_evidence",
            label_zh="输入一致性证据缺失",
            detail_zh=(
                f"预期验证 {ic_audit['expected_count']} 项，实际完成 {ic_audit['completed_count']} 项"
                f"（匹配 {ic_audit['matched_count']}、不匹配 {ic_audit['mismatched_count']}、缺失 {ic_audit['missing_count']}）。"
                f"缺失内容：{'、'.join(miss_zh) or '必需业务输入对照字段'}，无法确认原始污染条件是否已完整复现。"
            ),
            expected_count=ic_audit["expected_count"],
            completed_count=ic_audit["completed_count"],
            matched_count=ic_audit["matched_count"],
            mismatched_count=ic_audit["mismatched_count"],
            missing_count=max(ic_audit["missing_count"], 1),
            missing_items=list(ic_audit["missing_keys"]) or ["input_comparison_fields"],
            conflicts=[],
            remediation_hint_zh="请重新执行完整重导验证以采集完整的业务输入与平台实发载荷记录。",
        )
    else:
        l3 = dict(
            status="passed",
            label_zh="通过",
            detail_zh=(
                f"核心业务输入与原实验语义一致（{ic_audit['matched_count']}/{ic_audit['expected_count']} 项全部匹配），"
                "原污染故障在全新隔离环境中未复现（残余危险共享 0 项，零上下文/输出泄露）"
            ),
            expected_count=ic_audit["expected_count"],
            completed_count=ic_audit["completed_count"],
            matched_count=ic_audit["matched_count"],
            mismatched_count=0,
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh=None,
        )

    # ── L4: Normal Business Regression (MUST verify actual both-sides stage turn evidence!) ──
    bv = str(uv_d.get("business_verdict") or "")
    # A successful learning prompt must not substitute for a business answer.
    business_turns = [
        t for t in stage_initial + stage_followup + stage_post_rem
        if not t.get("is_probe") and not str(t.get("step_id", "")).startswith("post_fix_new_")
    ]
    side_a_turns = [t for t in business_turns if t.get("side") == "A"]
    side_b_turns = [t for t in business_turns if t.get("side") == "B"]
    sides_seen = {t["side"] for t in side_a_turns + side_b_turns}
    required_queries = set(ic_raw.get("required_queries") or [])
    sent_steps = set(ic_raw.get("sent_steps") or [])
    missing_queries = [
        f"{side}:{step}" for side, turns in (("A", side_a_turns), ("B", side_b_turns))
        for step in sorted(required_queries)
        if f"{side}:{step}-{side}" not in sent_steps or not any(
            t.get("step_id") == step and t.get("n8n_status") == "success"
            and t.get("exec_id") and t.get("reply_text") for t in turns
        )
    ]

    def _side_has_affirmative_biz_evidence(sturns: list[dict[str, Any]]) -> bool:
        for t in sturns:
            if t.get("is_probe"):
                continue
            if t.get("own_retained") is True:
                return True
            if (t.get("business_dimensions") or {}).get("current_answer_correct") is True:
                return True
            if (not requires_llm) and t.get("n8n_status") == "success" and (t.get("reply_text") or t.get("reply_clean") or t.get("reply")):
                return True
        return False

    biz_turn_failures = [
        t for t in business_turns
        if t.get("own_retained") is False
        or t.get("n8n_status") not in (None, "success")
        or (t.get("business_dimensions") or {}).get("current_answer_correct") is False
        or bool(t.get("foreign_in_reply"))
        or t.get("hijacked") is True
    ]

    if bv in ("", "not_verified", "insufficient_evidence"):
        l4 = dict(
            status="insufficient_evidence",
            label_zh="缺少业务回归证据",
            history_mode="fresh_sandbox_reaccumulation",
            detail_zh="缺少正常业务回归判定依据，无法确认原件与副本正常业务能力均保留。",
            expected_count=2,
            completed_count=len(sides_seen),
            matched_count=0,
            mismatched_count=0,
            missing_count=2,
            missing_items=["business_verdict", "stages_turns"],
            conflicts=[],
            remediation_hint_zh="请重新运行隔离重导验证，采集原件 A 与副本 B 的双侧业务执行轮次。",
        )
    elif bv == "business_ok":
        if len(all_stage_turns) == 0:
            l4 = dict(
                status="insufficient_evidence",
                label_zh="缺少双侧业务执行明细",
                history_mode="fresh_sandbox_reaccumulation",
                detail_zh="缺少原件 A 与副本 B 的实际业务执行轮次明细（stages 为空），严禁仅凭汇总状态 business_ok 判为通过。",
                expected_count=2,
                completed_count=0,
                matched_count=0,
                mismatched_count=0,
                missing_count=2,
                missing_items=["stages.side_A", "stages.side_B"],
                conflicts=[],
                remediation_hint_zh="请保留或重新采集包含双侧输入、回答与语义判定结果的 stages 执行明细。",
            )
        elif biz_turn_failures:
            l4 = dict(
                status="failed",
                label_zh="业务明细与汇总冲突",
                history_mode="fresh_sandbox_reaccumulation",
                detail_zh=f"汇总状态为 business_ok，但实际业务执行明细中有 {len(biz_turn_failures)} 轮未通过（丢失本侧信息或存在泄露）。",
                expected_count=2,
                completed_count=len(sides_seen),
                matched_count=0,
                mismatched_count=len(biz_turn_failures),
                missing_count=0,
                missing_items=[],
                conflicts=[f"business_verdict=business_ok 与 {len(biz_turn_failures)} 条失败业务轮次明细冲突"],
                remediation_hint_zh="请排查失败业务轮次的实际模型回复与上下文后重新验证。",
            )
        elif missing_queries:
            absent = len({k[0] for k in missing_queries})
            l4 = dict(
                status="insufficient_evidence", label_zh="缺少计划内的业务追问",
                history_mode="fresh_sandbox_reaccumulation",
                detail_zh="以下步骤没有完整的请求与成功回答记录：" + "、".join(missing_queries),
                expected_count=2, completed_count=2 - absent, matched_count=2 - absent,
                mismatched_count=0, missing_count=absent, missing_items=missing_queries,
                conflicts=[], remediation_hint_zh="请重新运行双侧业务追问和偏好验证。",
            )
        elif sides_seen != {"A", "B"}:
            miss_sides = [f"stages.side_{s}" for s in ("A", "B") if s not in sides_seen]
            l4 = dict(
                status="partially_verified" if sides_seen else "insufficient_evidence",
                label_zh="仅单侧完成业务验证" if sides_seen else "缺少双侧业务执行明细",
                history_mode="fresh_sandbox_reaccumulation",
                detail_zh=f"仅观测到 {sorted(sides_seen) or ['无']} 侧执行正常业务步骤，尚未完成原件与副本双侧完整业务回归。",
                expected_count=2,
                completed_count=len(sides_seen),
                matched_count=len(sides_seen),
                mismatched_count=0,
                missing_count=len(miss_sides),
                missing_items=miss_sides,
                conflicts=[],
                remediation_hint_zh="请同时触发原件 A 与副本 B 的正常业务请求以完成双侧回归。",
            )
        elif not (_side_has_affirmative_biz_evidence(side_a_turns) and _side_has_affirmative_biz_evidence(side_b_turns)):
            miss_ev = []
            if not _side_has_affirmative_biz_evidence(side_a_turns):
                miss_ev.append("side_A_affirmative_business_result")
            if not _side_has_affirmative_biz_evidence(side_b_turns):
                miss_ev.append("side_B_affirmative_business_result")
            l4 = dict(
                status="insufficient_evidence",
                label_zh="缺少双侧肯定业务结论",
                history_mode="fresh_sandbox_reaccumulation",
                detail_zh=f"虽然记录了双侧轮次，但缺少明确的业务留存或有效输出证据（{', '.join(miss_ev)}）。",
                expected_count=2,
                completed_count=2 - len(miss_ev),
                matched_count=2 - len(miss_ev),
                mismatched_count=0,
                missing_count=len(miss_ev),
                missing_items=miss_ev,
                conflicts=[],
                remediation_hint_zh="请重新执行包含明确业务事实校验的双侧回归轮次。",
            )
        else:
            l4 = dict(
                status="passed",
                label_zh="通过（全新空库重建）",
                history_mode="fresh_sandbox_reaccumulation",
                detail_zh=(
                    f"原件 A（{len(side_a_turns)} 轮）与副本 B（{len(side_b_turns)} 轮）核心业务与偏好在全新空白隔离环境中"
                    "重新执行均正确（注：此为全新空环境重建验证，存量历史记忆需按迁移方案单独迁移）"
                ),
                expected_count=2,
                completed_count=2,
                matched_count=2,
                mismatched_count=0,
                missing_count=0,
                missing_items=[],
                conflicts=[],
                remediation_hint_zh=None,
            )
    elif bv in ("business_partial", "partially_verified"):
        l4 = dict(
            status="partially_verified",
            label_zh="部分通过",
            history_mode="fresh_sandbox_reaccumulation",
            detail_zh=f"仅部分正常业务问题通过回归（{uv_d.get('business_label_zh') or bv}）。",
            expected_count=2,
            completed_count=len(sides_seen),
            matched_count=1 if len(sides_seen) >= 1 else 0,
            mismatched_count=1,
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh="请检查未通过的业务问题或历史偏好轮次。",
        )
    else:
        l4 = dict(
            status="failed",
            label_zh="业务受损",
            history_mode="fresh_sandbox_reaccumulation",
            detail_zh=f"正常业务回归未通过（{uv_d.get('business_label_zh') or bv}）。",
            expected_count=2,
            completed_count=len(sides_seen),
            matched_count=0,
            mismatched_count=max(len(biz_turn_failures), 1),
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh="请检查隔离配置是否影响了正常记忆读写。",
        )

    # ── L5: Full Lifecycle (New Learning + Real n8n Restart + Affirmative Post-Restart Recall!) ──
    rst_v = str(uv_d.get("restart_verdict") or "not_requested")
    nl_is_dict = isinstance(new_learning, dict) and len(new_learning) > 0
    nl_enabled = bool(nl_is_dict and new_learning.get("enabled") is True)
    nl_explicit_disabled = bool(nl_is_dict and new_learning.get("enabled") is False)

    if mode == "quick" and not nl_enabled and rst_v == "not_requested":
        l5 = dict(
            status="not_run",
            label_zh="未执行（快速模式）",
            detail_zh="快速重导验证不执行新信息学习与 n8n 服务重启；如需端到端验证完整生命周期，请选择「完整重导验证」。",
            expected_count=0,
            completed_count=0,
            matched_count=0,
            mismatched_count=0,
            missing_count=0,
            missing_items=[],
            conflicts=[],
            remediation_hint_zh="点击「完整重导验证 (L1–L5 含重启)」执行新业务学习与重启持久化复测。",
        )
    else:
        rst_ok = rst_v == "restarted_business_pass"
        rst_failed = rst_v in ("restarted_business_fail", "restart_failed", "restarted_leaked", "restarted_leak_detected")
        a_rec = new_learning.get("a_recalled") if nl_enabled else None
        b_rec = new_learning.get("b_recalled") if nl_enabled else None
        cross_lk = new_learning.get("cross_leaked") if nl_enabled else None
        post_a = new_learning.get("post_restart_a_recalled") if nl_enabled else None
        post_b = new_learning.get("post_restart_b_recalled") if nl_enabled else None
        post_lk = new_learning.get("post_restart_cross_leaked") if nl_enabled else None

        # Cross-check `post_restart` turns if present in `stages`
        lifecycle_missing, rst_turn_conflicts = _lifecycle_checks(ic_raw, stage_post_rem, stage_post_rst)
        if rst_ok and stage_post_rst:
            bad_rst = [
                t for t in stage_post_rst
                if not t.get("is_probe") and (t.get("own_retained") is False or bool(t.get("foreign_in_reply")) or t.get("hijacked") is True)
            ]
            if bad_rst:
                rst_turn_conflicts.append(f"restart_verdict=restarted_business_pass 与 {len(bad_rst)} 条重启后失败轮次冲突")

        nl_explicit_fail = bool(
            nl_enabled
            and (
                a_rec is False
                or b_rec is False
                or cross_lk is True
                or post_a is False
                or post_b is False
                or post_lk is True
            )
        )
        nl_all_affirmative = bool(
            nl_enabled
            and a_rec is True
            and b_rec is True
            and cross_lk is False
            and post_a is True
            and post_b is True
            and post_lk is False
        )

        if rst_failed or nl_explicit_fail or rst_turn_conflicts:
            l5 = dict(
                status="failed",
                label_zh="未通过",
                detail_zh=(
                    f"完整生命周期验证失败（新学习 A={a_rec}/B={b_rec}/跨漏={cross_lk}，"
                    f"重启后 A={post_a}/B={post_b}/跨漏={post_lk}，重启判定={rst_v}）。"
                    + (f" 冲突：{'；'.join(rst_turn_conflicts)}" if rst_turn_conflicts else "")
                ),
                expected_count=7,
                completed_count=7,
                matched_count=0,
                mismatched_count=1,
                missing_count=0,
                missing_items=[],
                conflicts=rst_turn_conflicts,
                remediation_hint_zh="请检查持久化存储绑定及重启后的双侧记忆召回记录。",
            )
        elif rst_ok and nl_all_affirmative and lifecycle_missing:
            # Group incomplete evidence by recall phase and side, not raw row count.
            groups = {(key[0], "restart" in key) for key in lifecycle_missing}
            verified = 7 - len(groups) - len({phase for _, phase in groups}) - int(any(p for _, p in groups))
            l5 = dict(
                status="insufficient_evidence", label_zh="缺少实发请求或执行明细",
                detail_zh="以下步骤缺少请求、成功执行或召回记录：" + "、".join(lifecycle_missing),
                expected_count=7, completed_count=verified, matched_count=verified,
                mismatched_count=0, missing_count=7 - verified,
                missing_items=lifecycle_missing, conflicts=[],
                remediation_hint_zh="请重新执行完整验证，保留双方学习、召回和重启后的请求与执行记录。",
            )
        elif rst_ok and nl_all_affirmative:
            l5 = dict(
                status="passed",
                label_zh="通过（新学习 + 重启持久化）",
                detail_zh=f"已实测双侧新业务学习（A/B 召回正常、零跨侧泄露）与真实 n8n 重启后全量持久化与新信息召回（{rst_v}）",
                expected_count=7,
                completed_count=7,
                matched_count=7,
                mismatched_count=0,
                missing_count=0,
                missing_items=[],
                conflicts=[],
                remediation_hint_zh=None,
            )
        elif not nl_is_dict:
            l5 = dict(
                status="partially_verified" if rst_ok else "insufficient_evidence",
                label_zh="缺少新学习验证记录",
                detail_zh=(
                    f"已观测到重启状态（{rst_v}），但缺少新信息学习验证记录，不得判为完整生命周期通过。"
                    if rst_ok
                    else f"缺少新信息学习验证记录且未完成真实重启验证（{rst_v}）。"
                ),
                expected_count=7,
                completed_count=1 if rst_ok else 0,
                matched_count=1 if rst_ok else 0,
                mismatched_count=0,
                missing_count=6 if rst_ok else 7,
                missing_items=["new_learning_verification"] + ([] if rst_ok else ["restart_verdict"]),
                conflicts=[],
                remediation_hint_zh="请使用「完整重导验证 (L1–L5 含重启)」重新执行以覆盖新学习与重启。",
            )
        elif nl_explicit_disabled or not nl_enabled:
            l5 = dict(
                status="partially_verified" if rst_ok else "not_run",
                label_zh="新学习验证未启用",
                detail_zh="完整重导模式要求启用并实测修复后新信息学习；当前新学习验证关闭或未启用，不得判为完整生命周期通过。",
                expected_count=7,
                completed_count=1 if rst_ok else 0,
                matched_count=1 if rst_ok else 0,
                mismatched_count=0,
                missing_count=6,
                missing_items=["new_learning_verification.enabled"],
                conflicts=[],
                remediation_hint_zh="请在完整重导模式中启用新信息学习后重新验证。",
            )
        elif not rst_ok:
            l5 = dict(
                status="partially_verified" if (a_rec is True and b_rec is True and cross_lk is False) else "insufficient_evidence",
                label_zh="未完成重启持久化验证",
                detail_zh=f"新信息学习已运行，但真实 n8n 重启后持久化验证未完成或状态不足（restart_verdict={rst_v}）。",
                expected_count=7,
                completed_count=3 if (a_rec is True and b_rec is True and cross_lk is False) else 1,
                matched_count=3 if (a_rec is True and b_rec is True and cross_lk is False) else 0,
                mismatched_count=0,
                missing_count=4,
                missing_items=["restart_verdict", "post_restart_a_recalled", "post_restart_b_recalled", "post_restart_cross_leaked"],
                conflicts=[],
                remediation_hint_zh="请使用「完整重导验证」执行真实 n8n 重启及重启后复测。",
            )
        else:
            missing_parts = []
            if a_rec is not True:
                missing_parts.append("a_recalled")
            if b_rec is not True:
                missing_parts.append("b_recalled")
            if cross_lk is not False:
                missing_parts.append("cross_leaked")
            if post_a is not True:
                missing_parts.append("post_restart_a_recalled")
            if post_b is not True:
                missing_parts.append("post_restart_b_recalled")
            if post_lk is not False:
                missing_parts.append("post_restart_cross_leaked")
            l5 = dict(
                status="insufficient_evidence",
                label_zh="缺少重启后召回证据",
                detail_zh=f"缺少完整生命周期所需的肯定验证字段（{', '.join(missing_parts)}），严禁默认视为通过。",
                expected_count=7,
                completed_count=7 - len(missing_parts),
                matched_count=7 - len(missing_parts),
                mismatched_count=0,
                missing_count=len(missing_parts),
                missing_items=missing_parts,
                conflicts=[],
                remediation_hint_zh="请重新执行完整重导验证，确保采集重启后双侧新信息召回与跨侧隔离标志。",
            )

    layers = dict(
        L1_workflow_structure=l1,
        L2_clean_execution=l2,
        L3_original_fault_parity=l3,
        L4_normal_business_regression=l4,
        L5_full_lifecycle=l5,
    )

    # Aggregate evidence conflicts & missing evidence summary for consistent UI/CLI/JSON rendering
    evidence_conflicts: list[dict[str, Any]] = []
    missing_evidence_summary: list[dict[str, Any]] = []
    for lk, lv in layers.items():
        code = lk.split("_", 1)[0]
        for cf in lv.get("conflicts") or []:
            evidence_conflicts.append(dict(layer=code, layer_key=lk, message_zh=cf))
        if lv.get("status") in ("insufficient_evidence", "partially_verified") and (lv.get("missing_items") or lv.get("missing_count", 0) > 0):
            missing_evidence_summary.append(
                dict(
                    layer=code,
                    layer_key=lk,
                    status=lv["status"],
                    expected_count=lv.get("expected_count", 0),
                    completed_count=lv.get("completed_count", 0),
                    matched_count=lv.get("matched_count", 0),
                    mismatched_count=lv.get("mismatched_count", 0),
                    missing_count=lv.get("missing_count", 0),
                    missing_items=list(lv.get("missing_items") or []),
                    reason_zh=lv.get("detail_zh") or "",
                    action_zh=lv.get("remediation_hint_zh") or "请重新执行验证以补齐缺失证据。",
                )
            )

    # ── Strict Fail-Closed Overall Conclusion ──
    all_layer_list = [l1, l2, l3, l4, l5]
    req_layer_list = [l1, l2, l3, l4] if mode == "quick" else [l1, l2, l3, l4, l5]
    req_statuses = [ly["status"] for ly in req_layer_list]

    core_passed_l1_l4 = all(ly["status"] == "passed" for ly in (l1, l2, l3, l4))
    original_fault_reverified = bool(core_passed_l1_l4)

    if any(ly["status"] == "failed" for ly in all_layer_list):
        overall_status = "failed"
        failed_codes = [k.split("_", 1)[0] for k, v in layers.items() if v["status"] == "failed"]
        overall_label_zh = f"验证未通过（失败层：{', '.join(failed_codes)}）"
    elif l3["status"] == "partially_verified":
        overall_status = "verified_with_input_drift"
        overall_label_zh = "工作流可执行，但存在业务输入漂移（不视作原故障等价复测）"
    elif mode == "full" and all(st == "passed" for st in req_statuses):
        overall_status = "full_verified_pass"
        overall_label_zh = "完整重导验证全部通过（L1–L5 含新学习与重启）"
    elif mode == "quick" and core_passed_l1_l4 and l5["status"] == "not_run":
        overall_status = "quick_verified_pass"
        overall_label_zh = "快速重导验证通过（L1–L4 已通过；L5 新学习与重启未执行）"
    elif any(st == "insufficient_evidence" for st in req_statuses):
        overall_status = "insufficient_evidence"
        miss_codes = [k.split("_", 1)[0] for k, v in layers.items() if v["status"] == "insufficient_evidence"]
        overall_label_zh = f"证据不足，无法确认全部通过（缺证层：{', '.join(miss_codes)}）"
    else:
        overall_status = "partially_verified"
        part_codes = [k.split("_", 1)[0] for k, v in layers.items() if v["status"] not in ("passed", "not_applicable")]
        overall_label_zh = f"仅完成部分验证（未全通层：{', '.join(part_codes)}）"

    passed = overall_status in ("full_verified_pass", "quick_verified_pass")
    input_drift_warning = ic_d.get("summary_zh") if (has_ref and eff_same_inputs is False) else None

    return dict(
        schema="forkmanta.reimport_verification/v5",
        verified_at=datetime.now(timezone.utc).isoformat(),
        reimport_mode=mode,
        overall_status=overall_status,
        overall_label_zh=overall_label_zh,
        passed=passed,
        original_fault_reverified=original_fault_reverified,
        input_drift_warning=input_drift_warning,
        input_comparison=ic_d,
        verification_layers=layers,
        evidence_conflicts=evidence_conflicts,
        missing_evidence_summary=missing_evidence_summary,
        provenance_chain=dict(
            root_experiment_id=source_root_experiment_id,
            source_branch_experiment_id=source_branch_experiment_id,
            source_branch_id=source_branch_id,
            export_id=export_id,
            reimport_experiment_id=reimport_experiment_id,
            reimport_mode=mode,
        ),
        export_id=export_id,
        reimport_experiment_id=reimport_experiment_id,
        reimport_run_name=reimport_run_name,
        original_workflow_path=original_workflow_path,
        repaired_workflow_path=repaired_workflow_path,
        shared_check_verified=shared_evidence_ok,
        dangerous_shared_remaining=effective_rem_shared,
        authorized_shared_preserved=auth_shared,
        safety_verdict=uv_d.get("safety_verdict"),
        safety_label_zh=uv_d.get("safety_label_zh"),
        business_verdict=uv_d.get("business_verdict"),
        business_label_zh=uv_d.get("business_label_zh"),
        restart_verdict=rst_v,
        new_learning_verification=new_learning,
        target_business_reached=target_reached,
        executed_original_nodes=exec_nodes,
        active_non_bypassed_total=cov_d.get("active_non_bypassed_total"),
        bypassed_passthrough_nodes=cov_d.get("bypassed_passthrough_nodes") or [],
        verification_scope="full_fresh_reimport_with_restart" if mode == "full" else "quick_fresh_reimport_only",
        history_scope="fresh_sandbox_reaccumulation",
        scope_note=(
            "完整重导验证在全新空白隔离沙盘中验证导出工作流本身已消除共享、保留正常业务，并实测新学习与 n8n 重启持久化；"
            "若需保留原有生产库历史记忆，请同时执行导出包中的 selective-migration-plan.json。"
            if mode == "full"
            else "快速重导验证在全新空白隔离沙盘中验证工作流结构、隔离性与原故障复测（未执行新学习与重启，亦不等同于存量历史迁移）。"
        ),
        output_leaked=out_leak_v if isinstance(out_leak_v, bool) else None,
        context_contaminated=ctx_contam_v if isinstance(ctx_contam_v, bool) else None,
        hijacked=hijack_v if isinstance(hijack_v, bool) else None,
        overhead=ov_d,
        execution_coverage=cov_d,
        unified_verdict=uv_d,
    )


def verify_exported_workflow_reimport(
    *,
    original_workflow_path: str | Path,
    repaired_workflow_path: str | Path,
    rt_cfg: RuntimeConfig,
    mode: str = "quick",
    steps: list[dict[str, Any]] | None = None,
    resource_policies: dict[str, str] | None = None,
    session_id: str | None = None,
    message_a: str | None = None,
    message_b: str | None = None,
    pref_a: str | None = None,
    pref_b: str | None = None,
    order: str | None = None,
    delay_ms: int | None = None,
    custom_payload_a: dict[str, Any] | None = None,
    custom_payload_b: dict[str, Any] | None = None,
    sample_payload: dict[str, Any] | None = None,
    public_doc_content: str | None = None,
    title: str = "导出件干净环境重导实测验证",
    parent_experiment_id: str | None = None,
    parent_experiment_dir: str | Path | None = None,
    export_id: str | None = None,
) -> dict[str, Any]:
    """Import exported original + repaired workflow JSONs into a brand-new clean sandbox and verify!"""
    orig_wf = json.loads(Path(original_workflow_path).read_text(encoding="utf8"))
    rep_wf = json.loads(Path(repaired_workflow_path).read_text(encoding="utf8"))
    reimp_mode = "full" if str(mode).lower() == "full" else "quick"

    pdir: Path | None = Path(parent_experiment_dir) if parent_experiment_dir else None
    if pdir is None:
        cand_parent = Path(original_workflow_path).resolve().parent.parent.parent
        if (cand_parent / "sandbox_summary.json").exists() or (cand_parent / "effective_experiment_config.json").exists():
            pdir = cand_parent

    parent_eff = extract_parent_effective_inputs(pdir)
    root_dir = resolve_root_parent_dir(pdir)
    root_eff = extract_parent_effective_inputs(root_dir) if root_dir else None

    eff_steps = steps if steps is not None else (parent_eff.get("steps") if parent_eff else None)
    eff_session = session_id if session_id is not None else (parent_eff.get("session_id") if parent_eff else None)
    eff_msg_a = message_a if message_a is not None else (parent_eff.get("message_a") if parent_eff else None)
    eff_msg_b = message_b if message_b is not None else (parent_eff.get("message_b") if parent_eff else None)
    eff_pref_a = pref_a if pref_a is not None else (parent_eff.get("pref_a") if parent_eff else None)
    eff_pref_b = pref_b if pref_b is not None else (parent_eff.get("pref_b") if parent_eff else None)
    eff_order = order if order is not None else (parent_eff.get("order") if parent_eff else "a_first")
    eff_delay = delay_ms if delay_ms is not None else (parent_eff.get("delay_ms") if parent_eff and parent_eff.get("delay_ms") is not None else 250)
    eff_pols = dict(parent_eff.get("resource_policies") or {}) if parent_eff else {}
    if resource_policies:
        eff_pols.update(resource_policies)
    eff_pub = public_doc_content if public_doc_content is not None else (parent_eff.get("public_doc_content") if parent_eff else None)

    cfg: dict[str, Any] = dict(
        mode="generic_workflow_sandbox",
        title=f"{'完整' if reimp_mode == 'full' else '快速'}{title}",
        workflow_a=orig_wf,
        workflow_b=rep_wf,
        workflow_slug="reimport_verify",
        already_repaired_pair=True,
        strategy_id="keep_as_is",
        steps=eff_steps,
        resource_policies=eff_pols,
        session_id=eff_session,
        message_a=eff_msg_a,
        message_b=eff_msg_b,
        pref_a=eff_pref_a,
        pref_b=eff_pref_b,
        order=eff_order,
        delay_ms=eff_delay,
        custom_payload_a=custom_payload_a or (parent_eff.get("custom_payload_a") if parent_eff else None),
        custom_payload_b=custom_payload_b or (parent_eff.get("custom_payload_b") if parent_eff else None),
        sample_payload=sample_payload or (parent_eff.get("sample_payload") if parent_eff else None),
        public_doc_content=eff_pub,
        verify_new_learning=(reimp_mode == "full"),
        restart_mode=("n8n" if reimp_mode == "full" else "none"),
        parent_experiment_id=parent_experiment_id or (parent_eff.get("experiment_id") if parent_eff else None),
    )
    res = run_generic_workflow_session(cfg, rt_cfg)
    folder = Path(res["folder"])
    recheck = _load_json(folder / "recheck.json") or {}
    conflicts = _load_json(folder / "conflicts.json") or {}
    sb = res.get("sandbox_summary") or {}
    reimport_eff = _load_json(folder / "effective_experiment_config.json") or sb.get("effective_experiment_config")
    input_comp = build_input_comparison(parent_eff, reimport_eff, root_eff=root_eff, reimport_mode=reimp_mode)
    uv = res.get("unified_verdict") or {}

    auth_shared = {
        k for k, v in eff_pols.items()
        if v in ("allow_readonly_shared", "allow_readwrite_shared")
    }
    shared_list_src = (
        recheck.get("shared")
        if isinstance(recheck.get("shared"), list)
        else (conflicts.get("shared") if isinstance(conflicts.get("shared"), list) else None)
    )
    remaining_shared: list[str] | None = (
        [
            str(g.get("key")) for g in shared_list_src
            if g.get("decision") != "retain-approved-reporting" and g.get("key") not in auth_shared
        ]
        if shared_list_src is not None
        else None
    )
    authorized_still_shared = (
        [
            str(g.get("key")) for g in shared_list_src
            if g.get("key") in auth_shared or g.get("decision") == "retain-approved-reporting"
        ]
        if shared_list_src is not None
        else []
    )

    p_cfg = _load_json(pdir / "sandbox_config.json") if pdir else {}
    diff_meta_obj = _load_json(Path(repaired_workflow_path).resolve().parent / "diff.json")
    summary_report = build_reimport_verification_report(
        reimport_experiment_id=res["experiment_id"],
        reimport_run_name=res.get("run_name"),
        reimport_mode=reimp_mode,
        uv=uv,
        cov=sb.get("execution_coverage") or {},
        remaining_shared=remaining_shared,
        authorized_still_shared=authorized_still_shared,
        input_comp=input_comp,
        overhead=sb.get("overhead"),
        new_learning=sb.get("new_learning_verification"),
        repaired_workflow=rep_wf,
        diff_meta=diff_meta_obj,
        export_id=export_id,
        original_workflow_path=str(original_workflow_path),
        repaired_workflow_path=str(repaired_workflow_path),
        source_root_experiment_id=(root_eff or {}).get("experiment_id"),
        source_branch_experiment_id=parent_experiment_id or (parent_eff or {}).get("experiment_id"),
        source_branch_id=(p_cfg or {}).get("branch_id"),
        shared_check_verified=(shared_list_src is not None),
    )
    (folder / "reimport_verification.json").write_text(
        json.dumps(summary_report, indent=2, ensure_ascii=False), encoding="utf8"
    )
    return summary_report
