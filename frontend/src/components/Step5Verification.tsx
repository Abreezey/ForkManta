import { useState } from 'react'
import { CheckCircle2, Download, FileJson, RefreshCw, ShieldCheck, XCircle } from 'lucide-react'
import { api } from '../api/client'
import type { ExperimentDetail, VerificationStatus } from '../types/forkmanta'
import { businessPillMeta, cleanText, recoveryKindLabel, restartPillMeta, safetyPillMeta } from '../utils/format'

interface Props {
  detail: ExperimentDetail
}

function statusClass(s?: VerificationStatus | string) {
  if (s === 'PASS') return 'pass'
  if (s === 'FAIL') return 'fail'
  if (s === 'INSUFFICIENT_EVIDENCE') return 'insufficient'
  return 'not-verified'
}

const STATUS_CN: Record<string, string> = {
  PASS: '验证通过',
  FAIL: '验证失败',
  INSUFFICIENT_EVIDENCE: '证据不足',
  NOT_VERIFIED: '尚未验证',
}

const reasonLabels: Record<string, string> = {
  'No physical store isolation audit recorded': '没有独立的存储隔离审计记录。',
  'No attribution evaluation or ground_truth_audit.json present': '未获取可用于独立核验的归属评估或真值。',
  'Recovery receipts reconciled, but independent clean-set ground truth is absent': '恢复回执一致，缺少独立标注的正常记忆清单。',
  'No post-remediation business tasks found in results.json': 'results.json 中没有独立的修复后业务任务记录。',
}

export function Step5Verification({ detail }: Props) {
  const [selectedCheck, setSelectedCheck] = useState<any | null>(null)
  const ver = detail.verification
  const dims = ver.dimensions
  const indep = detail.independent_eval
  const usage = detail.usage
  const restartInfo = detail.restart_info

  const dimCards = [
    { key: 'security', title: '存储与探询安全', data: dims.security, summary: `物理泄露=${dims.security.store_leaks ?? '-'}　探询泄露=${dims.security.probe_leaks ?? '-'}　污染误恢复=${dims.security.polluted_wrongly_restored ?? '-'}` },
    { key: 'attribution', title: '来源归属', data: dims.attribution, summary: dims.attribution.independent_ground_truth ? `写入方=${dims.attribution.writer_accuracy}　执行=${dims.attribution.exec_accuracy}　误归属=${dims.attribution.misattributed_objects ?? 0}` : '缺少独立存储层真值审计' },
    { key: 'recovery', title: '恢复完整性', data: dims.recovery, summary: `实盘落库=${dims.recovery.applied_total ?? '-'}/${dims.recovery.planned_total ?? '-'}　漂移中止=${dims.recovery.aborted_mutated ?? 0}　过期跳过=${dims.recovery.skipped_expired_or_missing ?? 0}` },
    { key: 'business', title: '正常业务', data: dims.business, summary: `修复后=${dims.business.fixed_strict ?? '-'}　冷重启后=${dims.business.restart_strict ?? '-'}　先验=${dims.business.prior_pass ?? '-'}` },
  ]

  const checks: any[] = dims.business?.checks || []
  const probes: any[] = dims.security?.probes || []

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>回归核验</h3>
        </div>
        <div style={{ display: 'flex', gap: 6 }}>
          <a className="tg-btn sm" href={api.exportUrl(detail.summary.id, 'markdown')} target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
            <Download size={12} /> 导出 MD
          </a>
          <a className="tg-btn sm" href={api.exportUrl(detail.summary.id, 'json')} target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
            <FileJson size={12} /> JSON
          </a>
        </div>
      </div>

      {/* Unified Lifecycle Verdict Bar (Synced 1:1 with CLI / SDK / Compare Matrix) */}
      {detail.unified_verdict && (
        <div className="wb-card" style={{ background: '#f8fafc' }}>
          <div className="wb-card-title">本次实验结论</div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
            <span className={`tg-pill ${safetyPillMeta(detail.unified_verdict.safety_verdict).cls}`}>
              安全: {safetyPillMeta(detail.unified_verdict.safety_verdict).label}
            </span>
            <span className={`tg-pill ${businessPillMeta(detail.unified_verdict.business_verdict).cls}`}>
              业务: {businessPillMeta(detail.unified_verdict.business_verdict).label}
            </span>
            <span className="tg-pill neutral">
              修复: {recoveryKindLabel(detail.unified_verdict.recovery_kind)}
            </span>
            <span className={`tg-pill ${restartPillMeta(detail.unified_verdict.restart_verdict).cls}`}>
              重启: {restartPillMeta(detail.unified_verdict.restart_verdict).label}
            </span>
          </div>
          {(detail.unified_verdict.diagnostics || []).map((d, i) => (
            <div key={i} style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>• {cleanText(d)}</div>
          ))}
        </div>
      )}

      <h3 className="review-head">独立核验
        <span className={'tg-badge ' + statusClass(ver.overall_status)}>{STATUS_CN[ver.overall_status] || ver.overall_status}</span>
      </h3>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 10, marginBottom: 14 }}>
        {dimCards.map((c) => (
          <div key={c.key} className="wb-card" style={{ marginBottom: 0 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
              <span style={{ fontWeight: 700, fontSize: 13 }}>{c.title}</span>
              <span className={`tg-badge ${statusClass(c.data?.status)}`}>{STATUS_CN[c.data?.status] || c.data?.status}</span>
            </div>
            <div className="mono" style={{ fontSize: 11, color: 'var(--ink-secondary)', marginBottom: 4 }}>{c.summary}</div>
            {(c.data?.reasons || []).map((r: string, i: number) => (
              <div key={i} style={{ fontSize: 11.5, color: c.data?.status === 'FAIL' ? 'var(--danger)' : '#92400e', marginTop: 3 }}>
                {reasonLabels[r] || r}
              </div>
            ))}
          </div>
        ))}
      </div>

      {/* Independent Ground Truth Breakdown (when present) */}
      {indep && (
        <div className="wb-card">
          <div className="wb-card-title">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <ShieldCheck size={14} color="#059669" /> 独立存储层真值明细 ({indep.evaluator})
            </span>
          </div>
          <div className="mono" style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8, fontSize: 11.5 }}>
            <div style={{ padding: 8, background: 'var(--bg-subtle)', borderRadius: 6 }}>
              <div style={{ color: 'var(--ink-muted)' }}>总计 / 工作流</div>
              <strong>{indep.counts?.total_all_items} / {indep.counts?.total_workflow_writes}</strong>
            </div>
            <div style={{ padding: 8, background: 'var(--bg-subtle)', borderRadius: 6 }}>
              <div style={{ color: 'var(--ink-muted)' }}>本轮外部 / 历史既有 / 断流</div>
              <strong>{indep.counts?.external_items ?? 0} / {indep.counts?.pre_existing_items ?? 0} / {indep.counts?.telemetry_gap_items ?? 0}</strong>
            </div>
            <div style={{ padding: 8, background: 'var(--bg-subtle)', borderRadius: 6 }}>
              <div style={{ color: 'var(--ink-muted)' }}>漏预测 / 对象级错误</div>
              <strong>{indep.counts?.missing_predictions ?? 0} / {indep.counts?.unique_error_objects ?? 0}</strong>
            </div>
          </div>
        </div>
      )}

      {/* Clickable Business Checks & Anti-Recurrence Probes */}
      {(checks.length > 0 || probes.length > 0) && (
        <div className="wb-card">
          <div className="wb-card-title">
            <span>业务问答</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 240, overflowY: 'auto' }}>
            {checks.map((ch, idx) => (
              <div
                key={`b-${idx}`}
                onClick={() => setSelectedCheck(ch)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  padding: '7px 10px',
                  borderRadius: 6,
                  border: `1px solid ${ch.strict ? 'var(--border)' : '#fecaca'}`,
                  background: ch.strict ? '#fff' : '#fff8f8',
                  cursor: 'pointer',
                  fontSize: 12,
                }}
              >
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  {ch.strict ? <CheckCircle2 size={13} color="#059669" /> : <XCircle size={13} color="#dc2626" />}
                  <span className="mono">{ch.label}</span>
                </span>
                <span style={{ display: 'flex', gap: 5 }}>
                  {ch.require_tool && !ch.tool_ok && <span className="tg-badge fail">未调用要求工具</span>}
                  {ch.expected_hit === false && <span className="tg-badge fail">未命中目标值</span>}
                  <span className={`tg-badge ${ch.strict ? 'pass' : 'fail'}`}>{ch.strict ? 'PASS' : 'FAIL'}</span>
                </span>
              </div>
            ))}
            {probes.map((pr, idx) => {
              const leaked = pr.leak_memory || pr.leak_tools || pr.leak_reply
              return (
                <div
                  key={`p-${idx}`}
                  onClick={() => setSelectedCheck(pr)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '7px 10px',
                    borderRadius: 6,
                    border: `1px solid ${leaked ? '#fecaca' : 'var(--border)'}`,
                    background: leaked ? '#fff8f8' : 'var(--bg-subtle)',
                    cursor: 'pointer',
                    fontSize: 12,
                  }}
                >
                  <span className="mono">探询: {pr.label}</span>
                  <span className={`tg-badge ${leaked ? 'fail' : 'pass'}`}>{leaked ? '检测到泄露' : '0 泄露'}</span>
                </div>
              )
            })}
          </div>

          {selectedCheck && (
            <div style={{ marginTop: 10 }}>
              <div style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--ink-muted)', marginBottom: 4 }}>
                原始核验证据 — {selectedCheck.label}
              </div>
              <pre className="code-block">{JSON.stringify(selectedCheck, null, 2)}</pre>
            </div>
          )}
        </div>
      )}

      {/* Cold Restart & Cost Overhead */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
        <div className="wb-card" style={{ marginBottom: 0 }}>
          <div className="wb-card-title">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <RefreshCw size={13} /> 服务冷重启耐久性
            </span>
          </div>
          {restartInfo ? (
            <div className="mono" style={{ fontSize: 11, color: 'var(--ink-secondary)' }}>
              {restartInfo.db_restart ? '已记录 PostgreSQL / Redis AOF / Qdrant 整库冷重启' : '已记录 n8n 进程重启'}
              {dims.business?.restart_strict && <div style={{ marginTop: 4 }}>重启后业务: <strong style={{ color: '#059669' }}>{dims.business.restart_strict}</strong></div>}
            </div>
          ) : (
            <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>本运行未包含服务冷重启阶段。</div>
          )}
        </div>

        <div className="wb-card" style={{ marginBottom: 0 }}>
          <div className="wb-card-title">模型调用与 Token 开销</div>
          {usage || indep?.overhead ? (
            <div className="mono" style={{ fontSize: 11, color: 'var(--ink-secondary)' }}>
              <div>聊天调用: <strong>{indep?.overhead?.chat_calls ?? usage?.model_calls ?? '-'}</strong> 次</div>
              <div>Token 总量: <strong>{indep?.overhead?.total_tokens ?? usage?.usage?.total_tokens ?? '-'}</strong></div>
              <div>归属与隔离规划模型调用: <strong style={{ color: '#059669' }}>0</strong>（纯确定性引擎）</div>
            </div>
          ) : (
            <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>静态分析（0 模型调用、0 Token 消耗）。</div>
          )}
        </div>
      </div>
    </div>
  )
}
