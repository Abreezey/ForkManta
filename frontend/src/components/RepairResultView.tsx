/**
 * ForkManta v1.0.0-rc.1 — Dedicated Security Repair Result Page (Section 7.4).
 *
 * Cleanly separates ALREADY-EXECUTED repair outcomes (this branch's real storage verification,
 * business retest, 5-state permission compliance, normal preference retention, new learning,
 * and restart persistence) from NEXT-ROUND checkpoint branch previews!
 *
 * Never mixes `8/8 verified` with `0/0/12 next-round preview` or `INSUFF`!
 */
import { useState } from 'react'
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Download,
  GitBranch,
  Layers,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  XCircle,
} from 'lucide-react'
import type { ExperimentDetail } from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface RepairResultViewProps {
  detail: ExperimentDetail
  onViewPropagation: () => void
  onOpenCompare: () => void
  onOpenExport: () => void
  onContinueBranching: () => void
  onOpenCounterfactual?: () => void
  onOpenExperiment: (expId: string) => void
}

type CheckState = 'pass' | 'fail' | 'warn' | 'neutral'

function checkPill(state: CheckState, text: string) {
  return (
    <span className={`tg-pill ${state}`} style={{ fontSize: 11, fontWeight: 700 }}>
      {state === 'pass' && <CheckCircle2 size={12} />}
      {state === 'fail' && <XCircle size={12} />}
      {state === 'warn' && <AlertTriangle size={12} />}
      {text}
    </span>
  )
}

export function RepairResultView({
  detail,
  onViewPropagation,
  onOpenCompare,
  onOpenExport,
  onContinueBranching,
  onOpenCounterfactual,
  onOpenExperiment,
}: RepairResultViewProps) {
  const [showAuditDetail, setShowAuditDetail] = useState(false)

  const uv = detail.unified_verdict || null
  const sb = detail.sandbox_summary || {}
  const pv = detail.physical_recovery_verification || null
  const perm = detail.permission_audit || sb.permission_audit || null
  const nl = sb.new_learning_verification || null
  const overhead = sb.overhead || {}
  const parentId = String(sb.parent_experiment_id || '')

  const postTurns = [
    ...(uv?.stages?.post_remediation || []),
    ...(uv?.stages?.post_restart || []),
  ]
  const pickOrderTurn = (side: 'A' | 'B') =>
    postTurns.find(
      (t) =>
        t.side === side &&
        (String(t.step_id || '').includes('retest') ||
          String(t.user_input || '').includes('订单') ||
          String(t.user_input || '').includes('编号')),
    ) || postTurns.find((t) => t.side === side)

  const turnA = pickOrderTurn('A')
  const turnB = pickOrderTurn('B')
  const prefTurns = postTurns.filter(
    (t) =>
      String(t.step_id || '').includes('clean_retention') ||
      String(t.step_id || '').includes('pref') ||
      String(t.user_input || '').includes('偏好') ||
      String(t.user_input || '').includes('售后') ||
      String(t.user_input || '').includes('配送'),
  )

  const histInc = uv?.historical_incident || null

  // 1. Storage Verification
  const pvStatus = pv?.status || 'not_applicable'
  const storageCheck: { state: CheckState; label: string; detail: string } =
    pvStatus === 'verified'
      ? {
          state: 'pass',
          label: `通过 (${pv?.verified_ok_total ?? 0}/${pv?.planned_total ?? 0})`,
          detail: '逐条内容 SHA-256、会话键、顺序与零污染混入核验通过',
        }
      : pvStatus === 'failed'
        ? {
            state: 'fail',
            label: `失败 (${(pv as any)?.error_count ?? (pv as any)?.errors_total ?? 1} 错)`,
            detail: '目标存储存在缺失、顺序错乱或污染混入项',
          }
        : pvStatus === 'partially_verified'
          ? {
              state: 'warn',
              label: `部分核验 (${pv?.verified_ok_total ?? 0}/${pv?.planned_total ?? 0})`,
              detail: '部分恢复对象未能完成目标库读取核验',
            }
          : pvStatus === 'not_applicable'
            ? {
                state: 'neutral',
                label: '无历史迁移 (N/A)',
                detail: '本分支未规划历史记录迁移（例如清空历史或新建隔离）',
              }
            : {
                state: 'warn',
                label: '尚未核验',
                detail: '缺少物理存储逐条核验记录',
              }

  // 2. Business Retest
  const sv = uv?.safety_verdict || 'not_verified'
  const bv = uv?.business_verdict || 'not_verified'
  const bizCheck: { state: CheckState; label: string; detail: string } =
    sv === 'verified_isolated' && bv === 'business_ok'
      ? {
          state: 'pass',
          label: '通过（零泄露）',
          detail: uv?.business_label_zh || '原污染故障已消除，双侧独立回答正确',
        }
      : sv === 'output_leaked' || sv === 'context_contaminated'
        ? {
            state: 'fail',
            label: sv === 'output_leaked' ? '存在泄露' : '上下文污染',
            detail: uv?.safety_label_zh || '复测中仍检测到跨副本信息泄露或上下文暴露',
          }
        : bv === 'business_degraded' || bv === 'leak_stopped_business_lost'
          ? {
              state: 'warn',
              label: '业务受损',
              detail: uv?.business_label_zh || '泄露已停止但部分正常业务能力或历史受损',
            }
          : {
              state: 'warn',
              label: '未完整验证',
              detail: uv?.safety_label_zh || '缺少完整业务复测证据',
            }

  // 3. 5-State Permission Compliance
  const pStatus = perm?.permission_status || 'insufficient_evidence'
  const permCheck: { state: CheckState; label: string; detail: string } =
    pStatus === 'compliant'
      ? {
          state: 'pass',
          label: `合规 (${perm.objects_verified}/${perm.objects_to_verify})`,
          detail: `0 条权限违规　已全量核验 ${perm.objects_verified} 项（来源：${perm.provenance_source}）`,
        }
      : pStatus === 'not_applicable'
        ? {
            state: 'pass',
            label: '无越权对象 (N/A)',
            detail: '无恢复对象且无未隔离共享键',
          }
        : pStatus === 'non_compliant'
          ? {
              state: 'fail',
              label: `违规 (${perm?.confirmed_violation_count ?? 0} 项)`,
              detail: (perm?.violations || []).map((v: any) => v.reason_zh).slice(0, 2).join('；') || '存在跨租户私有记忆或未隔离共享资源',
            }
          : {
              state: 'warn',
              label: pStatus === 'partially_verified' ? '部分核验' : '证据不足',
              detail: `缺失来源证据 ${perm?.missing_evidence_count ?? '?'} 项（绝不按零违规误判为合规）`,
            }

  // 4. Normal Preferences Retention
  const prefAllOk =
    prefTurns.length > 0 &&
    prefTurns.every(
      (pt) =>
        ((pt as any).business_dimensions?.current_answer_correct ?? pt.own_retained === true) &&
        !(pt.foreign_in_reply?.length),
    )
  const prefCheck: { state: CheckState; label: string; detail: string } =
    prefTurns.length === 0
      ? { state: 'neutral', label: '本次未测试', detail: '本分支未包含独立偏好保留追问' }
      : prefAllOk
        ? { state: 'pass', label: `保留 (${prefTurns.length}/${prefTurns.length})`, detail: '双方原有正常配送/售后偏好完整保留' }
        : { state: 'fail', label: '部分丢失', detail: '至少一项正常业务偏好未能正确回答' }

  // 5. New Learning Verification (handles both explicit `passed` and granular `a_recalled`/`b_recalled`/`cross_leaked` fields!)
  const nlPassed: boolean =
    nl != null
      ? Boolean(
          nl.passed ??
            (nl.enabled &&
              nl.a_recalled &&
              nl.b_recalled &&
              !nl.cross_leaked &&
              (nl.post_restart_a_recalled ?? true) &&
              (nl.post_restart_b_recalled ?? true) &&
              !(nl.post_restart_cross_leaked ?? false)),
        )
      : false
  const nlCheck: { state: CheckState; label: string; detail: string } =
    nl == null || nl.enabled === false
      ? { state: 'neutral', label: '未启用', detail: '本分支未开启修复后新增业务学习复测' }
      : nlPassed
        ? {
            state: 'pass',
            label: '通过',
            detail:
              nl.summary_zh ||
              `双侧独立学会新编号（A: ${nl.new_token_a || 'OK'}　B: ${nl.new_token_b || 'OK'}）且零跨副本泄露`,
          }
        : { state: 'fail', label: '失败', detail: nl.summary_zh || '新增业务学习复测未全部通过' }

  // 6. Restart Persistence Verification
  const rv = uv?.restart_verdict || 'not_requested'
  const restartCheck: { state: CheckState; label: string; detail: string } =
    rv === 'restarted_business_pass'
      ? { state: 'pass', label: '重启后通过', detail: '本次 n8n 重启后的业务与隔离检查通过' }
      : rv === 'restarted_business_fail'
        ? { state: 'fail', label: '重启后失败', detail: '重启后出现业务丢失或污染复发' }
        : rv === 'not_requested'
          ? { state: 'neutral', label: '未请求重启', detail: '本分支未启用真实进程重启测试' }
          : { state: 'warn', label: '未完成核验', detail: `重启验证状态：${rv}` }

  // Overall Hero Disposition (Strict! NEVER claim full pass if permission is unverified/non-compliant or storage failed!)
  const hasAnyFail = [storageCheck, bizCheck, permCheck, prefCheck, nlCheck, restartCheck].some((c) => c.state === 'fail')
  const hasAnyWarn = [storageCheck, bizCheck, permCheck, prefCheck, nlCheck, restartCheck].some((c) => c.state === 'warn')
  const overallState: CheckState = hasAnyFail ? 'fail' : hasAnyWarn ? 'warn' : 'pass'

  const heroTitle =
    overallState === 'pass'
      ? '本次修复检查通过'
      : overallState === 'warn'
        ? '修复已执行，部分验证待补充或证据不足'
        : '修复验证发现风险或未通过项'

  const restoredCnt = pv?.verified_ok_total ?? sb.recovery_stats?.restored_total ?? 0
  const quarCnt = sb.recovery_stats?.quarantined_total ?? 0
  const overrideCnt = Object.keys(sb.human_overrides || detail.sandbox_config?.human_overrides || {}).length

  const heroSub =
    overallState === 'pass'
      ? `已恢复 ${restoredCnt} 条，隔离 ${quarCnt} 条${overrideCnt > 0 ? `（含 ${overrideCnt} 项归属调整）` : ''}。`
      : overallState === 'warn'
        ? `已恢复 ${restoredCnt} 条记录、隔离 ${quarCnt} 条，但存在未完成或缺少证据的核验维度，请检查下方 6 项核验状态后再决定是否导出上线。`
        : `检测到隔离安全、业务复测或权限合规未通过项，请勿将该分支作为最终安全方案导出。`

  const heroColors =
    overallState === 'pass'
      ? { bg: '#fff', border: '#86efac', title: '#065f46', icon: '#059669' }
      : overallState === 'warn'
        ? { bg: '#fff', border: '#fcd34d', title: '#92400e', icon: '#d97706' }
        : { bg: '#fff', border: '#fca5a5', title: '#991b1b', icon: '#dc2626' }

  const checks = [
    { title: '存储逐条核验', ...storageCheck },
    { title: '原故障业务复测', ...bizCheck },
    { title: '数据权限合规', ...permCheck },
    { title: '正常业务偏好', ...prefCheck },
    { title: '新信息学习', ...nlCheck },
    { title: '重启持久化验证', ...restartCheck },
  ]

  return (
    <div style={{ maxWidth: 1120, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* HERO RESULT BANNER */}
      <div
        className="sec-card"
        style={{
          background: heroColors.bg,
          border: '1px solid var(--border)',
          borderRadius: 14,
          padding: '22px 24px',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: 14, alignItems: 'flex-start', flex: 1, minWidth: 300 }}>
            <div
              style={{
                width: 44,
                height: 44,
                borderRadius: 12,
                background: '#fff',
                border: `1px solid ${heroColors.border}`,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}
            >
              {overallState === 'pass' ? (
                <ShieldCheck size={24} color={heroColors.icon} />
              ) : overallState === 'warn' ? (
                <AlertTriangle size={24} color={heroColors.icon} />
              ) : (
                <ShieldAlert size={24} color={heroColors.icon} />
              )}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <h2 style={{ margin: 0, fontSize: 20, fontWeight: 800, color: heroColors.title }}>{heroTitle}</h2>
              </div>
              <p style={{ margin: '6px 0 0', fontSize: 13.5, color: '#334155', lineHeight: 1.55 }}>{heroSub}</p>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            {overhead.chat_calls != null && (
              <span className="tg-pill neutral mono" style={{ fontSize: 11 }}>
                {overhead.chat_calls} 次模型调用　{overhead.total_tokens ?? 0} tokens
              </span>
            )}
            {parentId && !parentId.startsWith('imp-') && (
              <button className="tg-btn sm" onClick={() => onOpenExperiment(parentId)}>
                返回父实验 <ArrowRight size={12} />
              </button>
            )}
          </div>
        </div>
      </div>

      {/* BEFORE VS AFTER REAL BUSINESS DIALOGUE COMPARISON (Section 5.4) */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
        <div className="sec-card" style={{ padding: '16px 18px', background: 'white' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <strong style={{ fontSize: 14, color: '#991b1b' }}>修复前　{sb.fork_checkpoint_name || ''}</strong>
            {histInc?.incident_occurred && <span className="tg-pill fail">存在跨副本干扰</span>}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12.5, color: '#475569' }}>
            <div style={{ background: 'var(--bg-subtle)', borderRadius: 13, padding: '12px 14px' }}>
              <div style={{ color: '#7f1d1d', fontWeight: 650, lineHeight: 1.5 }}>
                {histInc?.incident_occurred
                  ? `${histInc.leaked_tokens?.length ? `跨副本信息　${histInc.leaked_tokens.join(', ')}` : `已确认发生 ${histInc.incident_kind || '跨副本泄露'}`}`
                  : '未记录到已确认的历史干扰事件'}
              </div>
            </div>

            {histInc?.incident_occurred && <details className="disclose"><summary>事件详情</summary>{cleanText(histInc.summary_zh)}</details>}
          </div>
        </div>

        <div className="sec-card" style={{ padding: '16px 18px', background: 'white' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <strong style={{ fontSize: 14, color: overallState === 'pass' ? '#065f46' : '#0f172a' }}>修复后</strong>
            {checkPill(bizCheck.state, bizCheck.label)}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12.5 }}>
            <div style={{ background: 'var(--bg-subtle)', borderRadius: 13, padding: '12px 14px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 3 }}>
                <span className="tg-pill agent-a" style={{ fontSize: 10 }}>原件 A</span>
              </div>
              <div style={{ color: '#0f172a', fontWeight: 650, lineHeight: 1.45 }}>{cleanText(turnA?.reply_clean || turnA?.reply_text || '未采集到原件 A 复测回复')}</div>
            </div>
            <div style={{ background: 'var(--bg-subtle)', borderRadius: 13, padding: '12px 14px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 3 }}>
                <span className="tg-pill agent-b" style={{ fontSize: 10 }}>副本 B</span>
              </div>
              <div style={{ color: '#0f172a', fontWeight: 650, lineHeight: 1.45 }}>{cleanText(turnB?.reply_clean || turnB?.reply_text || '未采集到副本 B 复测回复')}</div>
            </div>
          </div>
        </div>
      </div>

      {/* 6-DIMENSION REAL VERIFICATION MATRIX */}
      <div className="sec-card" style={{ padding: '16px 18px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <strong style={{ fontSize: 14 }}>分项检查</strong>
        </div>
        <div className="check-list">
          {checks.map(c => (
            <details key={c.title} className="check-line" open={c.state === 'fail' || c.state === 'warn'}>
              <summary><span>{c.title}</span>{checkPill(c.state,c.label)}</summary>
              <p>{c.detail}</p>
            </details>
          ))}
        </div>
      </div>


      {/* COLLAPSIBLE TECHNICAL AUDIT TABLE (Default collapsed so first screen stays ultra-crisp!) */}
      <div className="sec-card" style={{ padding: '12px 16px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <strong style={{ fontSize: 13 }}>
            逐条核验　恢复 {pv?.verified_ok_total ?? 0}/{pv?.planned_total ?? 0}　权限 {perm?.objects_verified ?? 0}/{perm?.objects_to_verify ?? 0}
          </strong>
          <button className="tg-btn xs ghost" onClick={() => setShowAuditDetail((v) => !v)}>
            {showAuditDetail ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
            {showAuditDetail ? '收起技术明细' : '展开逐条明细'}
          </button>
        </div>

        {showAuditDetail && (
          <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 10 }}>
            {perm && (
              <div style={{ fontSize: 12, background: '#f8fafc', padding: '9px 12px', borderRadius: 8, border: '1px solid var(--border)' }}>
                <strong>权限核验计数：</strong>
                应核验 {perm.objects_to_verify}　已核验 {perm.objects_verified}　确认合规 {perm.confirmed_compliant_count}　确认违规 {perm.confirmed_violation_count}　缺失证据 {perm.missing_evidence_count}　未知归属 {perm.unknown_owner_count}　合理共享 {perm.approved_shared_count}　来源通道 <code className="mono">{perm.provenance_source}</code>
              </div>
            )}
            {(pv?.items || []).length > 0 && (
              <div style={{ overflowX: 'auto' }}>
                <table className="tg-table" style={{ width: '100%', fontSize: 11.5 }}>
                  <thead>
                    <tr>
                      <th>存储 / 目标侧</th>
                      <th>源记录</th>
                      <th>目标位置</th>
                      <th>内容摘要</th>
                      <th>物理核验</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(pv?.items || []).map((it: any, i: number) => (
                      <tr key={i}>
                        <td className="mono">{it.store || 'pg'}　{it.side}</td>
                        <td className="mono">{it.source_table || it.source_collection || it.source_key || ''} #{it.source_row_id ?? it.point_id ?? it.index ?? '?'}</td>
                        <td className="mono">{it.target_table || it.target_collection || it.target_key || '—'}</td>
                        <td style={{ maxWidth: 340 }}>{cleanText(it.content_preview || it.reason_zh || '—')}</td>
                        <td>
                          <span className={`tg-pill ${it.status === 'verified_ok' ? 'pass' : 'fail'}`} style={{ fontSize: 10 }}>
                            {it.status}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
