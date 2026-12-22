import { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Code2,
  Download,
  FileArchive,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { api } from '../api/client'
import type {
  ExperimentDetail,
  LiveJob,
  ReimportVerificationReport,
  WorkflowDiffResult,
} from '../types/forkmanta'
import { cleanText, safetyPillMeta } from '../utils/format'

interface WorkflowExportStudioProps {
  detail: ExperimentDetail
  liveAvailable: boolean
  runningAnyJob: boolean
  onJobStarted: (job: LiveJob) => void
  onOpenExperiment: (expId: string) => void
}

export function WorkflowExportStudio({
  detail,
  liveAvailable,
  runningAnyJob,
  onJobStarted,
  onOpenExperiment,
}: WorkflowExportStudioProps) {
  const [targetSide, setTargetSide] = useState<'B' | 'A'>('B')
  const [suffix, setSuffix] = useState('isolated')
  const [diff, setDiff] = useState<WorkflowDiffResult | null>(null)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [exportsHistory, setExportsHistory] = useState<Array<{ export_id: string; files: string[]; download_url: string }>>(
    detail.exports_history || [],
  )
  const [reimportReport, setReimportReport] = useState<ReimportVerificationReport | null>(
    detail.reimport_verification || null,
  )
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [reverifying, setReverifying] = useState(false)
  const [lastExport, setLastExport] = useState<{ export_id: string; download_url: string; files: string[] } | null>(null)
  const [showRawJson, setShowRawJson] = useState(false)
  const [showEvidenceTable, setShowEvidenceTable] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const loadPreview = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await api.exportPreview(detail.summary.id, targetSide, suffix.trim() || 'copy')
      setDiff(res.diff)
      setSelectedIds((res.diff.changes || []).filter((c) => c.enabled).map((c) => c.change_id))
      setExportsHistory(res.exports_history || [])
      if (res.reimport_verification) setReimportReport(res.reimport_verification)
    } catch (e: any) {
      setError(e?.message || '生成导出差异预览失败')
    } finally {
      setLoading(false)
    }
  }, [detail.summary.id, targetSide, suffix])

  useEffect(() => {
    loadPreview()
  }, [loadPreview])

  const toggleChange = (cid: string) => {
    setSelectedIds((prev) => (prev.includes(cid) ? prev.filter((x) => x !== cid) : [...prev, cid]))
  }

  const handleExportPackage = async () => {
    setExporting(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.exportPackage(detail.summary.id, {
        selected_change_ids: selectedIds,
        target_side: targetSide,
        namespace_suffix: suffix.trim() || 'copy',
      })
      setDiff(res.diff)
      setLastExport({ export_id: res.export_id, download_url: res.download_url, files: res.files })
      setNotice(`已生成 8 文件完整修复交付包 (${res.export_id})，可直接导入 n8n 或点击下方按钮在新隔离环境中重导实测！`)
      loadPreview()
    } catch (e: any) {
      setError(e?.message || '导出修复包失败')
    } finally {
      setExporting(false)
    }
  }

  const handleReverify = async (mode: 'quick' | 'full' = 'quick') => {
    setReverifying(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.exportReverify(detail.summary.id, {
        export_id: lastExport?.export_id || exportsHistory[0]?.export_id || null,
        mode,
        selected_change_ids: selectedIds,
        target_side: targetSide,
        namespace_suffix: suffix.trim() || 'copy',
      })
      onJobStarted(res.job)
      setNotice(
        mode === 'full'
          ? `已启动完整生命周期重导验证 (${res.job.job_id})，将执行结构隔离 + 原故障复测 + 正常业务 + 新信息学习 + 真实 n8n 重启复测！`
          : `已启动快速重导验证 (${res.job.job_id})，将在全新空白隔离沙盘直接导入 workflow.repaired.json 并验证隔离与原故障复测！`,
      )
    } catch (e: any) {
      setError(e?.message || '启动重导验证失败')
    } finally {
      setReverifying(false)
    }
  }

  const origSafety = safetyPillMeta(detail.unified_verdict?.safety_verdict)
  const hasEffectiveRepair = Boolean(diff && (diff.has_effective_repair ?? selectedIds.length > 0) && selectedIds.length > 0)
  const vScope = diff?.verification_scope

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* Explicit "原始工作流 → 导出后的修复工作流" Visual Contrast Card (Never confuse original FAIL with re-import PASS!) */}
      <div className="sec-card" style={{ background: '#fafbfd', padding: '12px 14px' }}>
        <div style={{ fontSize: 11.5, fontWeight: 750, color: 'var(--ink-muted)', marginBottom: 8 }}>
          原件与导出修复件对照（两者独立标识，不混淆原实验结论与导出重导结论）
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 72px minmax(0, 1fr)', gap: 8, alignItems: 'center' }}>
          <div style={{ padding: '9px 10px', borderRadius: 8, background: '#fff', border: '1px solid var(--border)', minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 4, marginBottom: 4 }}>
              <span className="tg-pill agent-a" style={{ fontSize: 10 }}>当前原始工作流</span>
              <span className={`tg-pill ${origSafety.cls}`} style={{ fontSize: 10 }}>{origSafety.label}</span>
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
              剩余危险共享：{detail.unified_verdict?.remaining_shared_count ?? detail.discovery?.shared?.length ?? 0} 项
            </div>
          </div>

          <div style={{ textAlign: 'center', color: 'var(--brand)', fontWeight: 750, fontSize: 11 }}>
            <div>{selectedIds.length} 项修改</div>
            <ArrowRight size={15} />
          </div>

          <div
            style={{
              padding: '9px 10px',
              borderRadius: 8,
              background: reimportReport
                ? reimportReport.passed
                  ? '#f0fdf4'
                  : reimportReport.overall_status === 'insufficient_evidence' || reimportReport.overall_status === 'partially_verified' || reimportReport.overall_status === 'verified_with_input_drift'
                    ? '#fffbeb'
                    : '#fef2f2'
                : '#fff',
              border: `1px solid ${
                reimportReport
                  ? reimportReport.passed
                    ? '#86efac'
                    : reimportReport.overall_status === 'insufficient_evidence' || reimportReport.overall_status === 'partially_verified' || reimportReport.overall_status === 'verified_with_input_drift'
                      ? '#fcd34d'
                      : '#fca5a5'
                  : 'var(--border)'
              }`,
              minWidth: 0,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 4, marginBottom: 4 }}>
              <span className="tg-pill pass" style={{ fontSize: 10 }}>导出后修复件</span>
              {reimportReport ? (
                <span
                  className={`tg-pill ${
                    reimportReport.passed
                      ? 'pass'
                      : reimportReport.overall_status === 'insufficient_evidence' || reimportReport.overall_status === 'partially_verified' || reimportReport.overall_status === 'verified_with_input_drift'
                        ? 'warn'
                        : 'fail'
                  }`}
                  style={{ fontSize: 10 }}
                >
                  {reimportReport.passed
                    ? reimportReport.overall_status === 'full_verified_pass'
                      ? '完整验证通过'
                      : '快速验证通过'
                    : reimportReport.overall_status === 'insufficient_evidence'
                      ? '证据不足'
                      : reimportReport.overall_status === 'partially_verified' || reimportReport.overall_status === 'verified_with_input_drift'
                        ? '部分验证'
                        : '验证未通过'}
                </span>
              ) : (
                <span className="tg-pill neutral" style={{ fontSize: 10 }}>待重导实测</span>
              )}
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
              {reimportReport
                ? `残余共享：${
                    reimportReport.shared_check_verified === false || reimportReport.dangerous_shared_remaining == null
                      ? '未核验'
                      : `${reimportReport.dangerous_shared_remaining.length} 项`
                  } · ${reimportReport.business_label_zh || reimportReport.business_verdict || '待核验'}`
                : hasEffectiveRepair
                  ? '已生成隔离补丁，可点击下方重导验证'
                  : '当前无有效节点参数修改'}
            </div>
          </div>
        </div>
      </div>

      {/* Zero-Change Warning Banner (Honest v0.6.0 disclosure!) */}
      {diff && !hasEffectiveRepair && (
        <div className="sec-card" style={{ background: '#fffbeb', borderColor: '#fcd34d', color: '#92400e', fontSize: 12.5 }}>
          <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
            <AlertTriangle size={15} color="#d97706" /> 未生成有效隔离修改（0 项节点参数变更）
          </strong>
          <div>
            {(diff.warnings || []).length > 0
              ? diff.warnings!.join('；')
              : '导出工作流相比原件没有任何资源绑定变更，请勿将其视为已修复版本。若存在动态表达式或未识别存储，需人工核查节点参数。'}
          </div>
        </div>
      )}

      {/* Clean Re-Import Verification Result Banner (5-layer fail-closed v5 report!) */}
      {reimportReport && (() => {
        const os = reimportReport.overall_status || (reimportReport.passed && reimportReport.original_fault_reverified !== false ? 'quick_verified_pass' : reimportReport.passed ? 'verified_with_input_drift' : 'failed')
        const isFullPass = os === 'full_verified_pass'
        const isQuickPass = os === 'quick_verified_pass'
        const isDrift = os === 'verified_with_input_drift'
        const isPartialOrInsuff = os === 'partially_verified' || os === 'insufficient_evidence'
        const boxBg = isFullPass ? '#f0fdf4' : isQuickPass ? '#ecfdf5' : (isDrift || isPartialOrInsuff) ? '#fffbeb' : '#fef2f2'
        const boxBorder = isFullPass || isQuickPass ? '#86efac' : (isDrift || isPartialOrInsuff) ? '#fcd34d' : '#fca5a5'
        const headColor = isFullPass || isQuickPass ? '#065f46' : (isDrift || isPartialOrInsuff) ? '#92400e' : '#991b1b'
        const layers = reimportReport.verification_layers
        const layerRows = layers
          ? [
              { code: 'L1', title: '工作流结构与清洁度', data: layers.L1_workflow_structure },
              { code: 'L2', title: '全新沙盘实际执行', data: layers.L2_clean_execution },
              { code: 'L3', title: '原故障一致性复测', data: layers.L3_original_fault_parity },
              { code: 'L4', title: '正常业务回归（空库重建）', data: layers.L4_normal_business_regression },
              { code: 'L5', title: '完整生命周期（新学习+重启）', data: layers.L5_full_lifecycle },
            ]
          : []
        const pillForLayer = (st?: string) =>
          st === 'passed' || st === 'pass'
            ? 'pass'
            : st === 'failed' || st === 'fail'
              ? 'fail'
              : st === 'partially_verified' || st === 'partial' || st === 'insufficient_evidence'
                ? 'warn'
                : 'neutral'
        return (
          <div className="sec-card" style={{ borderColor: boxBorder, background: boxBg }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
              <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13.5, color: headColor }}>
                {isFullPass || isQuickPass ? <ShieldCheck size={16} color="#059669" /> : (isDrift || isPartialOrInsuff) ? <AlertTriangle size={16} color="#d97706" /> : <ShieldAlert size={16} color="#dc2626" />}
                {reimportReport.overall_label_zh ||
                  (isFullPass
                    ? '完整重导验证全部通过（L1–L5）'
                    : isQuickPass
                      ? '快速重导验证通过（L1–L4；L5 未执行）'
                      : isDrift
                        ? '工作流可执行，但检测到业务输入偏移'
                        : isPartialOrInsuff
                          ? '证据不足或仅部分验证（未宣称全部通过）'
                          : '重导验证未通过')}
              </strong>
              <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                {isQuickPass && (
                  <button
                    className="tg-btn xs brand"
                    disabled={!liveAvailable || runningAnyJob || reverifying}
                    onClick={() => handleReverify('full')}
                  >
                    <Play size={11} /> 升级执行完整验证（含新学习与重启）
                  </button>
                )}
                <button className="tg-btn xs primary" onClick={() => onOpenExperiment(reimportReport.reimport_experiment_id)}>
                  查看重导实验详情 <ArrowRight size={11} />
                </button>
              </div>
            </div>

            {/* 5-Layer Independent Verification Matrix with Explicit Scope Counters */}
            {layerRows.length > 0 && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, minmax(0, 1fr))', gap: 6, marginBottom: 8 }}>
                {layerRows.map(({ code, title, data }) => {
                  const expC = data?.expected_count
                  const compC = data?.completed_count
                  const missC = data?.missing_count || 0
                  const mmC = data?.mismatched_count || 0
                  return (
                    <div
                      key={code}
                      style={{
                        background: '#fff',
                        border: `1px solid ${
                          data?.status === 'failed'
                            ? '#fca5a5'
                            : data?.status === 'insufficient_evidence' || data?.status === 'partially_verified'
                              ? '#fcd34d'
                              : 'var(--border)'
                        }`,
                        borderRadius: 8,
                        padding: '8px 9px',
                        minWidth: 0,
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 3,
                      }}
                      title={data?.detail_zh}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4 }}>
                        <span className="mono" style={{ fontSize: 10.5, fontWeight: 750, color: 'var(--ink-muted)' }}>{code}</span>
                        <span className={`tg-pill ${pillForLayer(data?.status)}`} style={{ fontSize: 9.8 }}>
                          {data?.label_zh || data?.status || '未知'}
                        </span>
                      </div>
                      <div style={{ fontSize: 11.2, fontWeight: 700, color: 'var(--ink)' }}>{title}</div>
                      {typeof expC === 'number' && expC > 0 && (
                        <div className="mono" style={{ fontSize: 10, color: missC > 0 || mmC > 0 ? '#b45309' : '#047857', fontWeight: 650 }}>
                          {compC ?? 0}/{expC} 项完成
                          {missC > 0 ? ` · 缺 ${missC}` : ''}
                          {mmC > 0 ? ` · 异 ${mmC}` : ''}
                        </div>
                      )}
                      <div style={{ fontSize: 10.5, color: 'var(--ink-muted)', lineHeight: 1.38 }}>
                        {cleanText(data?.detail_zh || '')}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

            {/* Explicit Evidence Conflict Alert (Summary vs Detail Contradiction) */}
            {(reimportReport.evidence_conflicts?.length || 0) > 0 && (
              <div style={{ marginBottom: 8, padding: '8px 10px', borderRadius: 7, background: '#fef2f2', border: '1px solid #fca5a5', color: '#991b1b', fontSize: 12 }}>
                <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 5, marginBottom: 4 }}>
                  <ShieldAlert size={14} color="#dc2626" /> 检测到汇总结论与逐项明细冲突（已阻止误判通过）
                </strong>
                {reimportReport.evidence_conflicts!.map((cf, i) => (
                  <div key={i} style={{ marginTop: 2 }}>
                    • [{cf.layer}] {cleanText(cf.message_zh)}
                  </div>
                ))}
              </div>
            )}

            {/* Explicit Missing-Evidence Guidance Card (Expected vs Completed vs Missing + Action Buttons) */}
            {(reimportReport.missing_evidence_summary?.length || 0) > 0 && (
              <div style={{ marginBottom: 8, padding: '9px 11px', borderRadius: 8, background: '#fffbeb', border: '1px solid #fcd34d', color: '#92400e', fontSize: 12 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 6 }}>
                  <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <AlertTriangle size={14} color="#d97706" /> 证据不足说明（验证范围不因缺失而缩减）
                  </strong>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <button className="tg-btn xs" onClick={() => setShowEvidenceTable((v) => !v)}>
                      {showEvidenceTable ? '收起已有证据' : '查看已有证据'}
                    </button>
                    <button
                      className="tg-btn xs brand"
                      disabled={!liveAvailable || runningAnyJob || reverifying}
                      onClick={() => handleReverify(reimportReport.reimport_mode || 'full')}
                    >
                      <RefreshCw size={11} /> 重新执行验证
                    </button>
                  </div>
                </div>
                {reimportReport.missing_evidence_summary!.map((ms, i) => (
                  <div key={i} style={{ marginTop: i > 0 ? 6 : 0, paddingTop: i > 0 ? 6 : 0, borderTop: i > 0 ? '1px dashed #fcd34d' : 'none' }}>
                    <div style={{ fontWeight: 700 }}>
                      {ms.layer}：{ms.completed_count} / {ms.expected_count} 项完成 · {ms.matched_count} 项匹配 · {ms.missing_count} 项证据缺失
                    </div>
                    <div style={{ marginTop: 2 }}>{cleanText(ms.reason_zh)}</div>
                    <div style={{ marginTop: 2, fontSize: 11.2, color: '#78350f' }}>建议操作：{cleanText(ms.action_zh)}</div>
                  </div>
                ))}
              </div>
            )}

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, fontSize: 12 }}>
              <span className={`tg-pill ${safetyPillMeta(reimportReport.safety_verdict).cls}`}>
                安全：{reimportReport.safety_label_zh || reimportReport.safety_verdict || '未核验'}
              </span>
              <span className={`tg-pill ${reimportReport.verification_layers?.L4_normal_business_regression?.status === 'passed' ? 'pass' : reimportReport.verification_layers?.L4_normal_business_regression?.status === 'insufficient_evidence' || reimportReport.verification_layers?.L4_normal_business_regression?.status === 'partially_verified' ? 'warn' : 'fail'}`}>
                业务：{reimportReport.business_label_zh || reimportReport.business_verdict || '未核验'}
              </span>
              <span className={`tg-pill ${reimportReport.shared_check_verified === false || reimportReport.dangerous_shared_remaining == null ? 'warn' : reimportReport.dangerous_shared_remaining.length === 0 ? 'pass' : 'fail'} mono`}>
                残余危险共享：{reimportReport.shared_check_verified === false || reimportReport.dangerous_shared_remaining == null ? '未核验' : `${reimportReport.dangerous_shared_remaining.length} 项`}
              </span>
              {reimportReport.overhead?.total_tokens != null && (
                <span className="tg-pill neutral mono">
                  实测开销：{reimportReport.overhead.chat_calls} 次调用 · {reimportReport.overhead.total_tokens} tokens
                </span>
              )}
              {reimportReport.provenance_chain?.export_id && (
                <span className="tg-pill neutral mono">
                  导出链路：{reimportReport.provenance_chain.source_branch_experiment_id || detail.summary.id} → {reimportReport.provenance_chain.export_id} → {reimportReport.reimport_experiment_id}
                </span>
              )}
            </div>

            {reimportReport.input_drift_warning && (
              <div style={{ marginTop: 8, padding: '7px 10px', borderRadius: 6, background: '#fffbeb', border: '1px solid #fcd34d', color: '#92400e', fontSize: 12, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
                <span>
                  <AlertTriangle size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />
                  {cleanText(reimportReport.input_drift_warning)}
                </span>
                {!reimportReport.input_comparison?.same_inputs && (
                  <button
                    className="tg-btn xs brand"
                    disabled={!liveAvailable || runningAnyJob || reverifying}
                    onClick={() => handleReverify(reimportReport.reimport_mode || 'quick')}
                  >
                    <RefreshCw size={11} /> 使用原始业务输入重新运行
                  </button>
                )}
              </div>
            )}

          {reimportReport.input_comparison?.has_parent_reference && (reimportReport.input_comparison.step_diffs?.length || 0) > 0 && (
            <div style={{ marginTop: 8, padding: '8px 10px', borderRadius: 6, background: '#fef2f2', border: '1px solid #fecaca', fontSize: 11.5, color: '#991b1b' }}>
              <strong>步骤序列差异明细 ({reimportReport.input_comparison.step_diffs!.length} 项)：</strong>
              {reimportReport.input_comparison.step_diffs!.map((sd, i) => (
                <div key={i} className="mono" style={{ marginTop: 3 }}>
                  • 步骤 #{sd.step_index + 1} ({sd.step_id})：
                  {(sd.changed_fields || []).map((cf: any) => `${cf.field}: 「${cf.original}」→「${cf.reimport}」`).join('；') || '步骤增删'}
                </div>
              ))}
            </div>
          )}

          {reimportReport.input_comparison?.has_parent_reference && (reimportReport.input_comparison.payload_diffs?.length || 0) > 0 && (
            <div style={{ marginTop: 8, padding: '8px 10px', borderRadius: 6, background: '#fef2f2', border: '1px solid #fecaca', fontSize: 11.5, color: '#991b1b' }}>
              <strong>平台载荷差异明细 ({reimportReport.input_comparison.payload_diffs!.length} 项)：</strong>
              {reimportReport.input_comparison.payload_diffs!.slice(0, 4).map((pd, i) => (
                <div key={i} className="mono" style={{ marginTop: 3 }}>
                  • {pd.label} ({pd.key})
                </div>
              ))}
            </div>
          )}

          {/* Input Parity Comparison Table with Explicit Expected/Completed/Matched/Missing Scope Bar */}
          {showEvidenceTable && reimportReport.input_comparison?.has_parent_reference && (reimportReport.input_comparison.fields?.length || 0) > 0 && (
            <div style={{ marginTop: 10, background: '#fff', border: '1px solid var(--border)', borderRadius: 7, overflowX: 'auto', maxWidth: '100%' }}>
              <div style={{ padding: '7px 10px', background: 'var(--bg-subtle)', borderBottom: '1px solid var(--border)', fontSize: 11.5, fontWeight: 750, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                <span>有效业务输入一致性对照（原始实验 vs 重导验证）</span>
                {typeof reimportReport.input_comparison.expected_count === 'number' && (
                  <span className="mono" style={{ fontSize: 10.8, fontWeight: 650, color: 'var(--ink-secondary)' }}>
                    预期 {reimportReport.input_comparison.expected_count} 项 · 完成 {reimportReport.input_comparison.completed_count ?? 0} · 匹配 {reimportReport.input_comparison.matched_count ?? 0} · 不匹配 {reimportReport.input_comparison.mismatched_count ?? 0} · 缺失 {reimportReport.input_comparison.missing_count ?? 0}
                  </span>
                )}
              </div>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5, minWidth: 440 }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid var(--border)', color: 'var(--ink-muted)' }}>
                    <th style={{ padding: '5px 8px', textAlign: 'left' }}>输入维度</th>
                    <th style={{ padding: '5px 8px', textAlign: 'left' }}>原始实验实际输入</th>
                    <th style={{ padding: '5px 8px', textAlign: 'left' }}>重导验证实际输入</th>
                    <th style={{ padding: '5px 8px', textAlign: 'center', width: 78 }}>核验状态</th>
                  </tr>
                </thead>
                <tbody>
                  {reimportReport.input_comparison.fields.map((f) => {
                    const isMiss = f.status === 'missing_evidence' || f.status_zh === '证据缺失'
                    return (
                      <tr key={f.key} style={{ borderBottom: '1px solid var(--border)', background: isMiss ? '#fffbeb' : undefined }}>
                        <td style={{ padding: '5px 8px', fontWeight: 600 }}>{f.label}</td>
                        <td style={{ padding: '5px 8px', maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={f.original}>
                          {cleanText(f.original)}
                        </td>
                        <td style={{ padding: '5px 8px', maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={f.reimport}>
                          {cleanText(f.reimport)}
                        </td>
                        <td style={{ padding: '5px 8px', textAlign: 'center' }}>
                          <span className={`tg-pill ${isMiss ? 'warn' : f.matched ? 'pass' : 'fail'}`} style={{ fontSize: 10 }}>
                            {f.status_zh}
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          </div>
        )
      })()}

      {/* Deliverable Hygiene & Target Namespace Controls */}
      <div className="sec-card">
        <div className="sec-card-head">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <FileArchive size={14} color="var(--brand)" /> 修复工作流差异预览与交付配置
          </span>
          {diff && (
            <span className={`tg-pill ${diff.hygiene_ok ? 'pass' : 'warn'}`}>
              {diff.hygiene_ok ? '✓ 清洁度校验通过（无本地沙盘端口/密钥残留）' : '存在交付警告'}
            </span>
          )}
        </div>

        <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginBottom: 12 }}>
          ForkManta 始终基于<strong>用户原始工作流 JSON</strong> 生成局部最小修改，完整保留原触发器与业务逻辑，绝不掺入沙盘回环地址（<code>127.0.0.1</code>）或临时凭据。
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr auto', gap: 10, alignItems: 'end' }}>
          <div>
            <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, marginBottom: 4 }}>修复目标工作流侧别</label>
            <select className="tg-select" value={targetSide} onChange={(e) => setTargetSide(e.target.value as 'A' | 'B')}>
              <option value="B">副本 B（推荐：保留原件不变，隔离副本命名空间）</option>
              <option value="A">原件 A（同步隔离原件命名空间）</option>
            </select>
          </div>
          <div>
            <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, marginBottom: 4 }}>独立命名空间后缀</label>
            <input
              className="tg-input mono"
              value={suffix}
              onChange={(e) => setSuffix(e.target.value.replace(/[^a-zA-Z0-9_]/g, ''))}
              placeholder="例如: staging 或 customer_b"
            />
          </div>
          <button className="tg-btn sm" onClick={loadPreview} disabled={loading}>
            <RefreshCw size={12} /> 刷新预览
          </button>
        </div>
      </div>

      {notice && (
        <div className="sec-card" style={{ background: '#f0fdf4', borderColor: '#86efac', color: '#065f46', fontSize: 12.5 }}>
          <CheckCircle2 size={14} style={{ verticalAlign: 'middle', marginRight: 6 }} />
          {notice}
        </div>
      )}
      {error && (
        <div className="sec-card" style={{ background: '#fef2f2', borderColor: '#fca5a5', color: '#dc2626', fontSize: 12.5 }}>
          <AlertTriangle size={14} style={{ verticalAlign: 'middle', marginRight: 6 }} />
          {error}
        </div>
      )}

      {/* Granular Node & Parameter Diff Table */}
      <div className="sec-card" style={{ padding: 0, overflow: 'hidden' }}>
        <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <strong style={{ fontSize: 13 }}>
            节点参数修改清单（已勾选 {selectedIds.length} / {diff?.changes?.length || 0} 项）
          </strong>
          <button className="tg-btn xs ghost" onClick={() => setShowRawJson((v) => !v)}>
            <Code2 size={12} /> {showRawJson ? '隐藏导出 JSON' : '查看 workflow.repaired.json'}
          </button>
        </div>

        {loading ? (
          <div style={{ padding: 18, fontSize: 12.5, color: 'var(--ink-muted)' }}>正在计算工作流参数差异…</div>
        ) : !diff || diff.changes.length === 0 ? (
          <div style={{ padding: 18, fontSize: 12.5, color: 'var(--ink-muted)' }}>
            当前工作流没有需要修改的危险共享参数（或所有共享资源已被标记为允许共享/已隔离）。
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead>
                <tr style={{ background: 'var(--bg-subtle)', borderBottom: '1px solid var(--border)' }}>
                  <th style={{ padding: '8px 10px', width: 34 }}>启用</th>
                  <th style={{ padding: '8px 10px', textAlign: 'left' }}>节点与参数</th>
                  <th style={{ padding: '8px 10px', textAlign: 'left' }}>修改前（原共享绑定）</th>
                  <th style={{ padding: '8px 10px', textAlign: 'left' }}>修改后（独立隔离目标）</th>
                  <th style={{ padding: '8px 10px', textAlign: 'left' }}>消除风险</th>
                </tr>
              </thead>
              <tbody>
                {diff.changes.map((c) => {
                  const checked = selectedIds.includes(c.change_id)
                  return (
                    <tr key={c.change_id} style={{ borderBottom: '1px solid var(--border)', opacity: checked ? 1 : 0.55 }}>
                      <td style={{ padding: '8px 10px', textAlign: 'center' }}>
                        <input type="checkbox" checked={checked} onChange={() => toggleChange(c.change_id)} />
                      </td>
                      <td style={{ padding: '8px 10px' }}>
                        <strong>{c.node_name}</strong>
                        <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)' }}>{c.parameter_path}</div>
                      </td>
                      <td style={{ padding: '8px 10px' }}>
                        <code style={{ background: '#fef2f2', color: '#991b1b', padding: '2px 5px', borderRadius: 4, fontSize: 11 }}>
                          {typeof c.before_value === 'string' ? c.before_value : JSON.stringify(c.before_value)}
                        </code>
                      </td>
                      <td style={{ padding: '8px 10px' }}>
                        <code style={{ background: '#ecfdf5', color: '#065f46', padding: '2px 5px', borderRadius: 4, fontSize: 11 }}>
                          {typeof c.after_value === 'string' ? c.after_value : JSON.stringify(c.after_value)}
                        </code>
                      </td>
                      <td style={{ padding: '8px 10px', color: 'var(--ink-secondary)' }}>{cleanText(c.risk_resolved)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {showRawJson && diff && (
          <div style={{ padding: 12, borderTop: '1px solid var(--border)', background: '#f8fafc' }}>
            <pre className="code-box" style={{ maxHeight: 260, margin: 0 }}>
              {JSON.stringify(diff.repaired_workflow, null, 2)}
            </pre>
          </div>
        )}
      </div>

      {/* Verification Scope & Unverified External Capabilities Disclosure (v0.6.0) */}
      {vScope && (
        <div className="sec-card" style={{ background: '#f8fafc', fontSize: 12 }}>
          <div className="sec-card-head">
            <span>验证覆盖范围与未验证边界说明</span>
            <span className="tg-pill neutral mono" style={{ fontSize: 10 }}>
              {vScope.fresh_reimport_only ? '全新空环境重导验证（非生产库原地迁移）' : '含数据迁移验证'}
            </span>
          </div>
          <div style={{ color: 'var(--ink-secondary)', marginBottom: 6 }}>{cleanText(vScope.scope_note)}</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {vScope.executed_original_nodes?.length > 0 && (
              <span className="tg-pill pass" style={{ fontSize: 10.5 }}>
                已实机验证原节点：{vScope.executed_original_nodes.length} 个
              </span>
            )}
            {vScope.mocked_or_bypassed_components?.length > 0 && (
              <span className="tg-pill warn" style={{ fontSize: 10.5 }}>
                沙盘受控替代/旁路：{vScope.mocked_or_bypassed_components.join(', ')}
              </span>
            )}
            {vScope.unverified_external_capabilities?.length > 0 && (
              <span className="tg-pill neutral" style={{ fontSize: 10.5 }}>
                未实测外部能力：{vScope.unverified_external_capabilities.join(', ')}
              </span>
            )}
          </div>
        </div>
      )}

      {/* Generated Package Download History */}
      {(lastExport || exportsHistory.length > 0) && (
        <div className="sec-card">
          <div className="sec-card-head">
            <span>已生成的修复交付包 ({exportsHistory.length})</span>
            <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
              包含 workflow.repaired.json + resource-mapping.json + migration-plan.json + HTML 报告
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {(exportsHistory.length > 0 ? exportsHistory : lastExport ? [lastExport] : []).slice(0, 4).map((ex) => (
              <div
                key={ex.export_id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  padding: '8px 10px',
                  border: '1px solid var(--border)',
                  borderRadius: 8,
                  background: '#fafbfc',
                  fontSize: 12,
                }}
              >
                <div>
                  <strong className="mono">{ex.export_id}</strong>
                  <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)' }}>{ex.files.length} 个交付文件</div>
                </div>
                <a className="tg-btn xs primary" href={ex.download_url} download style={{ textDecoration: 'none' }}>
                  <Download size={12} /> 下载完整 ZIP
                </a>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Bottom Export & Clean Re-Import Action Bar (static layout so it never overlaps scrolled inputs) */}
      <div
        className="sec-card"
        style={{
          borderRadius: 10,
          border: '1px solid var(--border-strong)',
          background: '#f8fafc',
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'stretch',
          gap: 8,
        }}
      >
        <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
          导出后可在全新空沙盘直接重新导入 <code>workflow.repaired.json</code>：<strong>快速验证</strong>覆盖 L1–L4（约 8–10 次调用）；<strong>完整验证</strong>额外执行新信息学习与真实 n8n 重启复测（L1–L5，约 14–20 次调用）。存量历史数据需通过包内 <code>migration-plan.json</code> 单独迁移。
        </div>
        {runningAnyJob && (
          <div style={{ padding: '6px 10px', borderRadius: 7, background: '#fffbeb', border: '1px solid #fcd34d', color: '#92400e', fontSize: 11.5 }}>
            <AlertTriangle size={12} style={{ verticalAlign: 'middle', marginRight: 5 }} />
            当前已有隔离实机任务正在运行中，请通过右上角 <strong>「活跃/任务」</strong> 面板查看当前进度，避免重复提交。
          </div>
        )}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          <button className="tg-btn sm primary" disabled={exporting || !diff} onClick={handleExportPackage}>
            <Download size={13} /> {exporting ? '正在打包…' : '导出修复工作流包 (ZIP)'}
          </button>
          <button
            className="tg-btn sm"
            style={{ borderColor: '#2563eb', color: '#1d4ed8', background: '#eff6ff', fontWeight: 700 }}
            disabled={!liveAvailable || runningAnyJob || reverifying || !diff}
            onClick={() => handleReverify('quick')}
            title={!liveAvailable ? '本地隔离运行时未就绪' : '快速重导验证（L1–L4：结构、执行、原故障复测、正常业务）'}
          >
            <Play size={13} /> {reverifying ? '正在启动…' : '快速重导验证 (L1–L4)'}
          </button>
          <button
            className="tg-btn sm brand"
            disabled={!liveAvailable || runningAnyJob || reverifying || !diff}
            onClick={() => handleReverify('full')}
            title={!liveAvailable ? '本地隔离运行时未就绪' : '完整重导验证（L1–L5：含新业务学习与真实 n8n 重启复测）'}
          >
            <ShieldCheck size={13} /> {reverifying ? '正在启动…' : '完整重导验证 (L1–L5 含重启)'}
          </button>
        </div>
      </div>
    </div>
  )
}
