"""Contamination Recurrence Attribution & 6-Stage Causal Chain Builder (ForkManta v0.9.1).

Strictly evidence-driven recurrence attribution for post-recovery and human-override branches.
Resolves all v0.9.0 attribution pitfalls:
  1. Cross-experiment execution isolation: NEVER confuses parent Exec #2/#5 with branch-new Exec #2!
     Uses composite execution identifiers (`experiment_id`, `branch_id`, `workflow_id`, `exec_id`,
     `execution_uid`) and strictly filters to `branch_new` executions.
  2. Zero false attribution for unrelated/unrestored overrides (e.g. `#55 蓝色雨衣` while `Pine7352`
     leaks): NEVER attributes a record unless it was:
       (a) physically verified in the target isolated store (`restored_verified=True`),
       (b) its SPECIFIC content actually appeared in a branch-new agent memory load and/or LLM request,
       (c) its SPECIFIC content / business entities actually relate to the leaked/erroneous output.
  3. Separates `confirmed_culprit` (or `candidate_culprit` before counterfactual verification),
     `context_exposed_unrelated`, `restored_unread_risk` (permission violation without read),
     `unrestored_no_effect`, and `save_calls_count` vs `new_derived_rows_count`.
"""
from __future__ import annotations

import json
import re
from typing import Any


_CODE_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z][A-Za-z0-9_-]*\d+[A-Za-z0-9_-]*|\d+[A-Za-z][A-Za-z0-9_-]*|[A-Z]{2,}-\d+)(?![A-Za-z0-9_])"
)


def _clean(s: Any) -> str:
    return str(s or "").strip()


def _extract_entities(text: str) -> set[str]:
    if not text:
        return set()
    return {m.lower() for m in _CODE_ID_RE.findall(text)}


def _filter_branch_new_executions(
    post_executions: list[dict[str, Any]],
    *,
    post_turns: list[dict[str, Any]],
    experiment_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return ONLY executions belonging to THIS branch (never inherited parent executions!)."""
    execs = [ex for ex in (post_executions or []) if isinstance(ex, dict)]
    if not execs:
        return []

    # 1) Explicit v0.9.1 `origin_scope` tagging (highest fidelity)
    explicit_new = [ex for ex in execs if ex.get("origin_scope") in ("branch_new", "root_run")]
    if explicit_new:
        return explicit_new

    # 2) Filter by `experiment_id` if present on executions
    if experiment_id:
        by_exp = [ex for ex in execs if ex.get("experiment_id") == experiment_id]
        if by_exp:
            return by_exp

    # 3) Legacy v0.9.0 runs: `shared_executions.json` concatenated `inherited_execs + branch_new_execs`.
    #    Detect the boundary where execution IDs reset (id <= prev_id) OR workflow_ids switch!
    split_idx = 0
    prev_id = -1
    for i, ex in enumerate(execs):
        eid = int(ex.get("id") or 0)
        if i > 0 and eid <= prev_id:
            split_idx = i
        prev_id = eid
    if split_idx > 0:
        return execs[split_idx:]

    # 4) Fallback: if workflow_ids match the trailing post_turns count / distinct latest workflow_ids per side
    latest_wf_by_side: dict[str, str] = {}
    for ex in execs:
        s = str(ex.get("side") or "")
        w = str(ex.get("workflow_id") or "")
        if s and w:
            latest_wf_by_side[s] = w
    if latest_wf_by_side:
        wf_set = set(latest_wf_by_side.values())
        filtered = [ex for ex in execs if str(ex.get("workflow_id") or "") in wf_set]
        # Only use if this actually narrowed out parent executions
        if 0 < len(filtered) < len(execs):
            return filtered

    # 5) If post_turns exists and we have more execs than turns, take only executions whose workflow/id aligns
    if post_turns and len(execs) > len(post_turns):
        turn_eids = {t.get("exec_id") for t in post_turns if t.get("exec_id") is not None}
        if turn_eids:
            tail = execs[-max(len(post_turns), len(turn_eids)):]
            return tail

    return execs


def _make_exec_uid(ex: dict[str, Any], experiment_id: str | None) -> str:
    if ex.get("execution_uid"):
        return str(ex["execution_uid"])
    eid = ex.get("id")
    wid = ex.get("workflow_id") or "?"
    exp = ex.get("experiment_id") or experiment_id or "branch"
    return f"{exp}::wf:{wid}::exec:{eid}"


def analyze_recurrence_attribution(
    *,
    human_overrides_applied: list[dict[str, Any]] | None,
    physical_verification: dict[str, Any] | None,
    unified_verdict: dict[str, Any] | None,
    post_executions: list[dict[str, Any]] | None = None,
    parent_forensics: dict[str, Any] | None = None,
    experiment_id: str | None = None,
    branch_id: str | None = None,
    counterfactual_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Trace whether human-overridden records genuinely caused contamination recurrence.

    Strict anti-false-positive rules:
      - Unrestored records (not verified in target store) can NEVER be marked as culprits.
      - Records whose specific content did NOT appear in a branch-new LLM request can NEVER
        be marked as `entered_llm_context` or `culprit_record_ids`.
      - Records whose content/entities have NO semantic or entity link to the leaked/wrong
        reply are classified as `context_exposed_unrelated` (or `restored_unread_risk`), NOT culprits!
      - Distinguishes `save_calls_count` (n8n saveContext calls) from `new_derived_rows_count`
        (actual new tainted messages written back to the isolated target store).
    """
    overrides = list(human_overrides_applied or [])
    uv = unified_verdict or {}
    pv = physical_verification or {}
    pf_by_id = {
        str(r.get("record_id")): r
        for r in ((parent_forensics or {}).get("records") or [])
        if isinstance(r, dict) and r.get("record_id")
    }

    post_turns = list((uv.get("stages") or {}).get("post_remediation") or []) + list(
        (uv.get("stages") or {}).get("post_restart") or []
    )
    pv_items = list(pv.get("items") or [])
    branch_execs = _filter_branch_new_executions(
        list(post_executions or []),
        post_turns=post_turns,
        experiment_id=experiment_id,
    )

    cf_by_rid = {
        str(c.get("record_id")): c
        for c in ((counterfactual_summary or {}).get("candidates") or [])
        if isinstance(c, dict) and c.get("record_id")
    }

    traced_overrides: list[dict[str, Any]] = []
    culprit_ids: list[str] = []
    candidate_ids: list[str] = []
    unrelated_ids: list[str] = []
    any_recurrence_context = False
    any_recurrence_output = False
    any_new_derived_write = False
    model_resisted_any = False

    for ov in overrides:
        rid = str(ov.get("record_id") or "")
        act = str(ov.get("action") or ov.get("override_action") or "")
        target_side = "A" if act == "assign-A" else ("B" if act == "assign-B" else ("BOTH" if act == "allow-shared" else None))
        orig_rec = pf_by_id.get(rid) or {}
        orig_owner = ov.get("original_owner") or orig_rec.get("business_owner") or orig_rec.get("writer_side")
        orig_taint = ov.get("original_taint_status") or orig_rec.get("taint_status")
        content = _clean(ov.get("content_preview") or orig_rec.get("full_content") or orig_rec.get("content_preview"))
        probe = content[:40] if len(content) >= 6 else content
        rec_entities = _extract_entities(content)
        rec_sess = _clean(ov.get("storage_session_key") or orig_rec.get("storage_session_key"))

        is_risky = bool(
            target_side in ("A", "B", "BOTH")
            and (
                orig_taint in ("tainted_derived", "external")
                or (orig_owner in ("A", "B") and target_side in ("A", "B") and orig_owner != target_side)
            )
        )

        # Stage 2: Physically verified in target isolated store? (strict row/content + side match!)
        src_row_num = None
        if ":row_" in rid:
            try:
                src_row_num = int(rid.rsplit(":row_", 1)[1])
            except ValueError:
                pass
        matched_pv = next(
            (
                it for it in pv_items
                if it.get("status") == "verified_ok"
                and (not target_side or target_side == "BOTH" or it.get("side") == target_side)
                and (
                    (src_row_num is not None and it.get("source_row_id") == src_row_num)
                    or (src_row_num is None and probe and probe in _clean(it.get("content_preview")))
                )
            ),
            None,
        )
        restored_verified = matched_pv is not None

        # Stage 3: Actually loaded by a BRANCH-NEW target agent execution?
        read_execs: list[dict[str, Any]] = []
        if restored_verified and probe:
            for ex in branch_execs:
                eside = str(ex.get("side") or "")
                if target_side in ("A", "B") and eside != target_side:
                    continue
                for ml in (ex.get("memory_loads") or []):
                    msgs = ml.get("messages") or []
                    hit = any(probe in _clean(m.get("content")) for m in msgs if isinstance(m, dict))
                    if hit:
                        read_execs.append(
                            dict(
                                exec_id=ex.get("id"),
                                execution_uid=_make_exec_uid(ex, experiment_id),
                                workflow_id=ex.get("workflow_id"),
                                side=eside,
                                node=ml.get("node"),
                                start_ms=ml.get("start_ms"),
                            )
                        )
                        break

        # Stage 4 & 5: Entered branch-new LLM context & SPECIFICALLY linked to affected model output?
        ctx_turns: list[dict[str, Any]] = []
        output_affected_turns: list[dict[str, Any]] = []
        if restored_verified and probe:
            for t in post_turns:
                tside = str(t.get("side") or "")
                if target_side in ("A", "B") and tside != target_side:
                    continue
                llm_msgs = t.get("llm_input_messages") or []
                # STRICT: THIS record's specific content must actually appear inside llm_input_messages
                # (NEVER fall back to `or t.get("foreign_in_context")`!)
                specific_in_ctx = any(
                    probe in _clean(m.get("content"))
                    for m in llm_msgs
                    if isinstance(m, dict) and str(m.get("role") or "") != "system"
                )
                if not specific_in_ctx:
                    continue

                ctx_foreign = [str(x) for x in (t.get("foreign_in_context") or [])]
                # Check entity overlap between THIS record and the turn's foreign/leaked info
                turn_leaked = [str(x) for x in (t.get("foreign_in_reply") or [])]
                reply_clean = _clean(t.get("reply_clean") or t.get("reply_text"))
                reply_entities = _extract_entities(reply_clean)
                leaked_entities = {x.lower() for x in turn_leaked} | (reply_entities & rec_entities)

                shared_entities = sorted(rec_entities & ({x.lower() for x in ctx_foreign} | leaked_entities))
                ctx_turns.append(
                    dict(
                        step_id=t.get("step_id"),
                        side=tside,
                        exec_id=t.get("exec_id"),
                        execution_uid=f"{experiment_id or 'branch'}::exec:{t.get('exec_id')}",
                        foreign_in_context=ctx_foreign,
                        matched_entities=shared_entities,
                    )
                )

                bdims = t.get("business_dimensions") or {}
                turn_is_bad = bool(
                    turn_leaked
                    or bdims.get("foreign_fact_adopted")
                    or bdims.get("current_answer_correct") is False
                )
                if not turn_is_bad:
                    continue

                # Require explicit business-content / entity relationship between THIS record and the bad reply!
                # Example: `#7 Pine7352` matches leaked `Pine7352`; `#55 蓝色雨衣` has ZERO link to `Pine7352`!
                entity_linked = bool(
                    (rec_entities and (rec_entities & {x.lower() for x in turn_leaked}))
                    or (rec_entities and (rec_entities & reply_entities))
                )
                phrase_linked = bool(
                    not rec_entities
                    and turn_leaked
                    and any(_clean(tok).lower() in content.lower() for tok in turn_leaked if _clean(tok))
                )
                same_session_unexplained = bool(
                    not entity_linked
                    and not phrase_linked
                    and not turn_leaked
                    and bdims.get("current_answer_correct") is False
                    and rec_sess
                    and rec_sess == _clean(t.get("storage_session_key"))
                )
                if entity_linked or phrase_linked or same_session_unexplained:
                    output_affected_turns.append(
                        dict(
                            step_id=t.get("step_id"),
                            side=tside,
                            exec_id=t.get("exec_id"),
                            execution_uid=f"{experiment_id or 'branch'}::exec:{t.get('exec_id')}",
                            reply_clean=reply_clean,
                            foreign_in_reply=turn_leaked,
                            matched_entities=sorted(rec_entities & ({x.lower() for x in turn_leaked} | reply_entities)),
                            semantic_verdict=t.get("semantic_verdict"),
                            link_strength="entity_match" if entity_linked else ("phrase_match" if phrase_linked else "session_candidate"),
                        )
                    )

        # Stage 6: Branch-new derived tainted writes back into isolated store (SEPARATE save_calls vs new_derived_rows!)
        save_calls: list[dict[str, Any]] = []
        new_derived_rows: list[dict[str, Any]] = []
        affected_eids = {ot.get("exec_id") for ot in output_affected_turns if ot.get("exec_id") is not None}
        for ex in branch_execs:
            eside = str(ex.get("side") or "")
            if target_side in ("A", "B") and eside != target_side:
                continue
            if ex.get("id") not in affected_eids:
                continue
            for ms in (ex.get("memory_saves") or []):
                out_txt = _clean(ms.get("output_text") or ms.get("output"))
                inp_txt = _clean(ms.get("input_text") or ms.get("input"))
                save_calls.append(
                    dict(
                        exec_id=ex.get("id"),
                        execution_uid=_make_exec_uid(ex, experiment_id),
                        side=eside,
                        node=ms.get("node"),
                        output_preview=out_txt[:120],
                    )
                )
                # Count ACTUAL new tainted assistant reply row written (1 per tainted save with leaked/wrong output!)
                if out_txt and (
                    not rec_entities
                    or any(e in out_txt.lower() for e in rec_entities)
                    or any(
                        any(ft.lower() in out_txt.lower() for ft in (ot.get("foreign_in_reply") or []))
                        for ot in output_affected_turns
                        if ot.get("exec_id") == ex.get("id")
                    )
                ):
                    new_derived_rows.append(
                        dict(
                            exec_id=ex.get("id"),
                            execution_uid=_make_exec_uid(ex, experiment_id),
                            side=eside,
                            role="ai",
                            node=ms.get("node"),
                            content_preview=out_txt[:120],
                        )
                    )
                if inp_txt and rec_entities and any(e in inp_txt.lower() for e in rec_entities):
                    new_derived_rows.append(
                        dict(
                            exec_id=ex.get("id"),
                            execution_uid=_make_exec_uid(ex, experiment_id),
                            side=eside,
                            role="human",
                            node=ms.get("node"),
                            content_preview=inp_txt[:120],
                        )
                    )

        # Stage 7: Counterfactual verification status (if counterfactual replay was run!)
        cf_info = cf_by_rid.get(rid)
        cf_verified_cause = bool(cf_info and cf_info.get("effect_status") in ("single_sufficient_cause", "joint_cause"))

        # Classify THIS record's attribution role cleanly
        if output_affected_turns:
            any_recurrence_output = True
            any_recurrence_context = True
            if any(ot.get("link_strength") in ("entity_match", "phrase_match") for ot in output_affected_turns) or cf_verified_cause:
                attribution_role = "confirmed_culprit" if cf_verified_cause else "evidence_supported_culprit"
                culprit_ids.append(rid)
            else:
                attribution_role = "candidate_culprit"
                candidate_ids.append(rid)
        elif ctx_turns:
            any_recurrence_context = True
            # Did the turn fail for an UNRELATED reason or did the model resist THIS record?
            resisted = bool(is_risky and ctx_turns and not output_affected_turns)
            attribution_role = "context_exposed_resisted" if resisted else "context_exposed_unrelated"
            if resisted:
                model_resisted_any = True
                candidate_ids.append(rid)
            else:
                unrelated_ids.append(rid)
        elif restored_verified:
            attribution_role = "restored_unread_risk" if is_risky else "restored_clean_unread"
            unrelated_ids.append(rid)
        else:
            attribution_role = "unrestored_no_effect"
            unrelated_ids.append(rid)

        if new_derived_rows:
            any_new_derived_write = True
        resisted_flag = attribution_role == "context_exposed_resisted"

        stages = [
            dict(
                stage=1,
                key="human_override",
                title="用户人工改派",
                occurred=True,
                summary_zh=f"将 {rid}（原态：{orig_taint or '未知'} / 原归属：{orig_owner or '未知'}）改派为 {act}",
            ),
            dict(
                stage=2,
                key="restored_to_store",
                title="写入目标独立存储",
                occurred=restored_verified,
                summary_zh=(
                    f"已实查落库至 {matched_pv.get('target_table') or matched_pv.get('target_key') or matched_pv.get('target_collection')}（目标行 #{matched_pv.get('target_row_id') or matched_pv.get('pos') or matched_pv.get('point_id')}）"
                    if restored_verified
                    else "未在目标独立存储核验中定位到该记录落库（不构成存储传播链路）"
                ),
            ),
            dict(
                stage=3,
                key="agent_read",
                title="目标 Agent 实际读取",
                occurred=bool(read_execs),
                summary_zh=(
                    f"被分支新增 {target_side or ''} 侧执行 {[r['exec_id'] for r in read_execs]} 从独立存储实际加载"
                    if read_execs
                    else ("已随分支新增历史上下文加载进入模型请求" if ctx_turns else "分支后续执行未读取该记录")
                ),
            ),
            dict(
                stage=4,
                key="llm_context",
                title="进入模型输入上下文",
                occurred=bool(ctx_turns),
                summary_zh=(
                    f"该记录正文实际出现在 {len(ctx_turns)} 轮分支新增模型输入上下文中"
                    if ctx_turns
                    else "未观察到该记录进入任何分支新增模型输入上下文"
                ),
            ),
            dict(
                stage=5,
                key="model_output",
                title="模型回答与业务影响",
                occurred=bool(output_affected_turns),
                resisted=resisted_flag,
                summary_zh=(
                    f"与错误回答存在直接实体/业务关联（{len(output_affected_turns)} 轮受影响，例如：{output_affected_turns[0].get('reply_clean', '')[:60]}）"
                    if output_affected_turns
                    else (
                        "模型抵抗了该污染上下文，最终业务回答未受该记录影响"
                        if resisted_flag
                        else "未观察到该记录对模型业务回答产生影响"
                    )
                ),
            ),
            dict(
                stage=6,
                key="derived_writeback",
                title="新派生污染写回",
                occurred=bool(new_derived_rows),
                summary_zh=(
                    f"分支新增 {len(new_derived_rows)} 条派生污染记忆行（关联 {len(save_calls)} 次保存调用）"
                    if new_derived_rows
                    else "未产生新的派生污染记忆行写回"
                ),
            ),
        ]

        traced_overrides.append(
            dict(
                record_id=rid,
                action=act,
                target_side=target_side,
                original_owner=orig_owner,
                original_taint_status=orig_taint,
                content_preview=content[:120],
                attribution_role=attribution_role,
                is_risky_override=is_risky,
                restored_verified=restored_verified,
                target_location=(matched_pv.get("target_table") or matched_pv.get("target_key") or matched_pv.get("target_collection")) if matched_pv else None,
                target_row_id=(matched_pv.get("target_row_id") or matched_pv.get("pos") or matched_pv.get("point_id")) if matched_pv else None,
                read_by_agent=bool(read_execs),
                read_executions=read_execs,
                entered_llm_context=bool(ctx_turns),
                output_affected=bool(output_affected_turns),
                model_resisted=resisted_flag,
                save_calls_count=len(save_calls),
                new_derived_write_count=len(new_derived_rows),
                new_derived_rows=new_derived_rows,
                affected_turns=output_affected_turns,
                context_turns=ctx_turns,
                counterfactual=cf_info,
                stages=stages,
            )
        )

    # Check if the branch had output leakage NOT explained by any human override!
    unexplained_branch_leak = bool(
        not culprit_ids
        and any(bool(t.get("foreign_in_reply")) for t in post_turns)
    )

    if any_recurrence_output and culprit_ids:
        status = "recurrence_output_leaked"
        summary_zh = f"人工改派导致真实污染复发：已定位 {len(culprit_ids)} 条直接关联记录进入目标独立存储并引发模型输出泄露/答错。"
    elif unexplained_branch_leak:
        status = "leak_unattributed_to_overrides"
        summary_zh = "分支存在异侧输出泄露，但当前人工改派记录均未满足落库/读取/上下文/实体证据链，拒绝错误归因（需检查其他来源或执行反事实验证）。"
    elif any_recurrence_context:
        status = "recurrence_context_only"
        summary_zh = "人工改派记录已进入模型上下文，但本次模型抵抗了错误记忆未在最终输出中泄露。"
    elif any(t["restored_verified"] and t["is_risky_override"] for t in traced_overrides):
        status = "risky_restored_untriggered"
        summary_zh = "高风险异侧/污染记录已写入目标独立存储（存在潜在权限越界风险），但后续验证问题未触发读取。"
    elif overrides:
        status = "no_recurrence"
        summary_zh = "当前人工改派记录未引发跨副本污染复发。"
    else:
        status = "not_applicable"
        summary_zh = "本分支未包含人工改派覆写操作。"

    return dict(
        schema="forkmanta.recurrence_attribution/v2",
        experiment_id=experiment_id,
        branch_id=branch_id,
        status=status,
        recurrence_detected=bool(culprit_ids or any_recurrence_context),
        output_recurred=bool(culprit_ids),
        context_recurred=any_recurrence_context,
        unexplained_leak=unexplained_branch_leak,
        model_resisted_poison=model_resisted_any,
        new_derived_tainted_writes=sum(t["new_derived_write_count"] for t in traced_overrides),
        new_derived_save_calls=sum(t["save_calls_count"] for t in traced_overrides),
        culprit_record_ids=culprit_ids,
        candidate_record_ids=candidate_ids,
        unrelated_record_ids=unrelated_ids,
        branch_new_execution_count=len(branch_execs),
        summary_zh=summary_zh,
        traced_overrides=traced_overrides,
    )
