import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Columns,
  Download,
  Eye,
  Filter,
  GitBranch,
  Layers,
  Play,
  Radio,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react'
import { api } from '../api/client'
import { BranchEvolutionTree } from './BranchEvolutionTree'
import type {
  BranchCompareResponse,
  BranchGraphDiff,
  BranchTreeNode,
  ExperimentDetail,
  LiveJob,
  VerdictTurn,
} from '../types/forkmanta'
import {
  businessPillMeta,
  cleanText,
  clipClean,
  recoveryKindLabel,
  restartPillMeta,
  safetyPillMeta,
} from '../utils/format'

interface BranchCompareStudioProps {
  detail: ExperimentDetail
  activeStepIndex: number
  liveAvailable: boolean
  runningAnyJob: boolean
  preselectedStrategy?: string | null
  onExpandFullWidth?: () => void
  onOpenExportTab?: (expId?: string) => void
  onCreateDraft: (payload: { title: string; strategy_id: string; source_step_index?: number | null; note: string }) => Promise<void>
  onExecuteBranch: (payload: {
    title: string
    strategy_id: string
    source_step_index?: number | null
    checkpoint_file?: string | null
    branch_execution_mode?: 'checkpoint_inherit' | 'full_replay_from_start'
    parent_branch_id?: string | null
    target_parent_experiment_id?: string | null
    note: string
    restart_mode?: 'none' | 'n8n' | 'full'
    human_overrides?: Record<string, string>
    verify_new_learning?: boolean
  }) => Promise<LiveJob>
  onOpenExperiment: (expId: string) => void
  onOpenLiveJob: (jobId: string) => void
}

const STRATEGIES_8238 = [
  { id: 'keep_as_is', title: '保持原状（不修复对照）', desc: '保留全部当前共享状态，观察污染是否持续扩散。', badge: '基准对照' },
  { id: 'split_queue_and_counter', title: '仅拆队列与计数（保留共享记忆）', desc: '隔离缓冲队列/计数器，但仍共享 memory_{session}，易触发后续追问泄露。', badge: '部分隔离' },
  { id: 'split_memory_only', title: '仅拆长期记忆（保留共享队列）', desc: '仅拆分会话记忆键，保留缓冲队列共享，验证队列合并是否复发。', badge: '部分隔离' },
  { id: 'isolate_keep_history', title: '全量隔离但保留已有历史', desc: '切断未来共享，同时将原混合历史复制到双侧独立键，观察旧污染复发。', badge: '仅隔离' },
  { id: 'isolate_clear_history', title: '全量隔离并清空历史', desc: '切断共享并清空全部旧记忆，零泄露但会丢失用户先前偏好（业务受损）。', badge: '清空历史' },
  { id: 'post_pollution_selective_recovery', title: '全量隔离 + 污染后选择性恢复', desc: '在污染发生后自动拆解并仅迁移各自合法历史与订单，隔离污染/歧义项。', badge: '选择性恢复' },
]

const STRATEGIES_5508 = [
  { id: 'keep_as_is', title: '保持原状（不修复对照）', desc: '继续共享 Qdrant 向量集合与 PG 历史记忆。', badge: '基准对照' },
  { id: 'split_vector_only', title: '仅隔离向量知识库（保留共享 PG 记忆）', desc: '拆分 Qdrant 集合但保留共享 PG 记忆，观察工具不再泄露后历史记忆仍复发。', badge: '部分隔离' },
  { id: 'isolate_keep_history', title: '全量隔离但保留已有记忆历史', desc: '拆分 Qdrant 与 PG 表，但将含污染的旧历史完整保留进独立表。', badge: '仅隔离' },
  { id: 'isolate_clear_history', title: '全量隔离并清空历史记忆', desc: '拆分 Qdrant（保留公共规则 PUB-100）并清空全部 PG 历史会话。', badge: '清空历史' },
  { id: 'post_pollution_selective_recovery', title: '全量隔离 + 因果选择性恢复', desc: '隔离 Qdrant 与 PG，仅迁移未受污染的正常会话与公共知识，隔离受污染记忆。', badge: '选择性恢复' },
]

function highlightTokens(text: string, foreignTokens: string[]) {
  const cleaned = cleanText(text)
  if (!foreignTokens.length) return cleaned
  const escaped = foreignTokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  const re = new RegExp(`(${escaped})`, 'gi')
  const parts = cleaned.split(re)
  return parts.map((p, i) =>
    foreignTokens.some((ft) => ft.toLowerCase() === p.toLowerCase()) ? (
      <mark key={i} style={{ background: '#fee2e2', color: '#b91c1c', fontWeight: 750, padding: '0 3px', borderRadius: 3 }}>
        {p}
      </mark>
    ) : (
      <span key={i}>{p}</span>
    ),
  )
}

export function BranchCompareStudio({
  detail,
  activeStepIndex,
  liveAvailable,
  runningAnyJob,
  preselectedStrategy,
  onExpandFullWidth,
  onOpenExportTab,
  onCreateDraft,
  onExecuteBranch,
  onOpenExperiment,
  onOpenLiveJob,
}: BranchCompareStudioProps) {
  const tid = Number(detail.summary.template_id || 0)
  const is5508 = tid === 5508
  const isGenericRun = detail.sandbox_summary?.mode === 'generic_workflow_sandbox'
  const isLiveExecutable = (tid === 8238 || tid === 5508 || isGenericRun) && liveAvailable
  const strategies = is5508 ? STRATEGIES_5508 : STRATEGIES_8238

  const checkpoints = detail.checkpoints || []
  const defaultCkptIdx = useMemo(() => {
    const firstContam = checkpoints.find((c) => c.contaminated)
    if (firstContam) return firstContam.step_index
    return checkpoints.length > 0 ? checkpoints[checkpoints.length - 1].step_index : activeStepIndex
  }, [checkpoints, activeStepIndex])

  const [subTab, setSubTab] = useState<'matrix' | 'diff' | 'fork'>('matrix')
  const [selectedStrat, setSelectedStrat] = useState<string>(preselectedStrategy || 'post_pollution_selective_recovery')
  const [forkStepIdx, setForkStepIdx] = useState<number>(defaultCkptIdx)
  const [forkCheckpointFile, setForkCheckpointFile] = useState<string | null>(null)
  const [forkParentNode, setForkParentNode] = useState<BranchTreeNode | null>(null)
  const [execMode, setExecMode] = useState<'checkpoint_inherit' | 'full_replay_from_start'>('checkpoint_inherit')
  const [restartMode, setRestartMode] = useState<'none' | 'n8n' | 'full'>('none')
  const [verifyNewLearning, setVerifyNewLearning] = useState(false)
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [errMsg, setErrMsg] = useState<string | null>(null)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)

  const [onlyDiffs, setOnlyDiffs] = useState(false)
  const [hideIncomplete, setHideIncomplete] = useState(true)
  const [selectedColIds, setSelectedColIds] = useState<string[]>([])
  const [showTree, setShowTree] = useState(false)

  const [compareData, setCompareData] = useState<BranchCompareResponse | null>(null)
  const [loadingCompare, setLoadingCompare] = useState(false)
  const [evidenceModal, setEvidenceModal] = useState<{ branchTitle: string; turn: VerdictTurn } | null>(null)

  const [diffLeft, setDiffLeft] = useState<string>(detail.summary.id)
  const [diffRight, setDiffRight] = useState<string>('')
  const [diffData, setDiffData] = useState<BranchGraphDiff | null>(null)
  const [loadingDiff, setLoadingDiff] = useState(false)

  // v0.5.0: Sync Timeline step selection directly into Fork checkpoint selection!
  useEffect(() => {
    if (checkpoints.length > 0) {
      const exact = checkpoints.find((c) => c.step_index === activeStepIndex && (c.event_kind || 'step_boundary') === 'step_boundary')
      const nearest = exact || checkpoints.filter((c) => c.step_index <= activeStepIndex).slice(-1)[0]
      if (nearest) {
        setForkStepIdx(nearest.step_index)
        setForkCheckpointFile(nearest.checkpoint_file || null)
      }
    }
  }, [activeStepIndex, checkpoints])

  useEffect(() => {
    if (preselectedStrategy) {
      setSelectedStrat(preselectedStrategy)
      setSubTab('fork')
    }
  }, [preselectedStrategy])

  const compareRootId = useMemo(() => {
    const pid = String(detail.sandbox_summary?.parent_experiment_id || '')
    return pid && !pid.startsWith('imp-') ? pid : detail.summary.id
  }, [detail.sandbox_summary?.parent_experiment_id, detail.summary.id])

  const refreshCompare = async () => {
    setLoadingCompare(true)
    try {
      const res = await api.compareBranches(compareRootId)
      setCompareData(res)
      const cols = (res.comparisons || []).filter((c) => c.experiment_id || c.executed_experiment_id)
      if (cols.length >= 2 && !diffRight) {
        const lid = cols[0].executed_experiment_id || cols[0].experiment_id
        const rid = cols[cols.length - 1].executed_experiment_id || cols[cols.length - 1].experiment_id
        if (lid) setDiffLeft(lid)
        if (rid && rid !== lid) setDiffRight(rid)
      }
    } catch {
      setCompareData(null)
    } finally {
      setLoadingCompare(false)
    }
  }

  useEffect(() => {
    refreshCompare()
  }, [compareRootId, detail.branches.length])

  useEffect(() => {
    if (subTab === 'diff' && diffLeft && diffRight && diffLeft !== diffRight) {
      setLoadingDiff(true)
      api
        .branchGraphDiff(detail.summary.id, diffLeft, diffRight)
        .then(setDiffData)
        .catch(() => setDiffData(null))
        .finally(() => setLoadingDiff(false))
    }
  }, [subTab, diffLeft, diffRight, detail.summary.id])

  const activeStratObj = strategies.find((s) => s.id === selectedStrat) || strategies[0]
  const activeCkptsList = forkParentNode?.checkpoints?.length ? forkParentNode.checkpoints : checkpoints
  const activeCkptObj =
    activeCkptsList.find((c) => (forkCheckpointFile ? c.checkpoint_file === forkCheckpointFile : c.step_index === forkStepIdx)) ||
    activeCkptsList.find((c) => c.step_index === forkStepIdx) ||
    null

  const handleRealExec = async () => {
    setSubmitting(true)
    setErrMsg(null)
    setStatusMsg(null)
    try {
      const ckptLabel = activeCkptObj ? `检查点#${activeCkptObj.step_index + 1}` : `步骤#${forkStepIdx + 1}`
      const job = await onExecuteBranch({
        title: `${activeStratObj.title} (${ckptLabel})`,
        strategy_id: selectedStrat,
        source_step_index: forkStepIdx,
        checkpoint_file: activeCkptObj?.checkpoint_file || forkCheckpointFile,
        branch_execution_mode: execMode,
        parent_branch_id: forkParentNode && forkParentNode.branch_id !== 'parent' ? forkParentNode.branch_id : null,
        target_parent_experiment_id: forkParentNode?.experiment_id || null,
        note: note.trim(),
        restart_mode: restartMode,
        verify_new_learning: verifyNewLearning,
      })
      setStatusMsg(`已启动真实反事实分支执行 (${job.job_id})，完成后将自动刷新演化树与横向对比矩阵。`)
      setNote('')
      setForkParentNode(null)
      setSubTab('matrix')
    } catch (e: any) {
      setErrMsg(e?.message || '启动分支实测失败')
    } finally {
      setSubmitting(false)
    }
  }

  const handleSaveDraft = async () => {
    setSubmitting(true)
    setErrMsg(null)
    try {
      await onCreateDraft({
        title: `${activeStratObj.title}（未执行草稿）`,
        strategy_id: selectedStrat,
        source_step_index: forkStepIdx,
        note: note.trim(),
      })
      setStatusMsg('已保存静态推演草稿（标记为未执行，不冒充实测结果）。')
      setNote('')
    } catch (e: any) {
      setErrMsg(e?.message || '保存草稿失败')
    } finally {
      setSubmitting(false)
    }
  }

  const allColumns = compareData?.comparisons || []
  const incompleteCount = allColumns.filter((c) => c.execution_status === 'interrupted' || c.execution_status === 'failed').length
  const visiblePool = hideIncomplete
    ? allColumns.filter((c) => c.branch_id === 'parent' || (c.execution_status !== 'interrupted' && c.execution_status !== 'failed'))
    : allColumns
  const columns =
    selectedColIds.length >= 2
      ? visiblePool.filter((c) => selectedColIds.includes(c.branch_id))
      : visiblePool
  const diffCandidates = allColumns.filter((c) => (c.executed_experiment_id || c.experiment_id) && c.execution_status === 'completed')

  // Helper to detect whether a matrix row actually differs across displayed branches
  const rowDiffers = (extractor: (c: any) => string) => {
    if (columns.length < 2) return false
    const vals = new Set(columns.map(extractor))
    return vals.size > 1
  }
  const firstDivKey = useMemo(() => {
    if (columns.length < 2) return null
    const checks: Array<[string, (c: any) => string]> = [
      ['safety', (c) => String(c.unified_verdict?.safety_verdict || '')],
      ['retest', (c) => String(c.unified_verdict?.original_failure_retest?.status || '')],
      ['recovery_kind', (c) => String(c.unified_verdict?.recovery_kind || '')],
      ['business', (c) => String(c.unified_verdict?.business_verdict || '')],
      ['shared', (c) => String(c.unified_verdict?.remaining_shared_count ?? '')],
      ['restored', (c) => String(c.unified_verdict?.restored_count ?? '')],
    ]
    for (const [k, fn] of checks) {
      if (new Set(columns.map(fn)).size > 1) return k
    }
    return null
  }, [columns])

  return (
    <div>
      {/* Sub-View Switcher + Full-Width Toggle */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 12, flexWrap: 'wrap' }}>
        <div className="seg-control">
          <button className={`seg-btn ${subTab === 'matrix' ? 'active' : ''}`} onClick={() => setSubTab('matrix')}>
            <Columns size={12} /> 分支树与并排对比 ({columns.length})
          </button>
          <button className={`seg-btn ${subTab === 'diff' ? 'active' : ''}`} onClick={() => setSubTab('diff')}>
            <Layers size={12} /> 图谱差异对比
          </button>
          <button className={`seg-btn ${subTab === 'fork' ? 'active' : ''}`} onClick={() => setSubTab('fork')}>
            <GitBranch size={12} /> 从历史节点创建分支
          </button>
        </div>

        <div style={{ display: 'flex', gap: 6 }}>
          {onExpandFullWidth && (
            <button className="tg-btn xs" onClick={onExpandFullWidth} title="切换全宽桌面视角查看横向矩阵">
              全宽对比视角
            </button>
          )}
          <button className="tg-btn xs ghost" onClick={refreshCompare} disabled={loadingCompare}>
            <RefreshCw size={12} /> 刷新
          </button>
        </div>
      </div>

      {statusMsg && (
        <div className="sec-card" style={{ background: 'var(--success-soft)', borderColor: '#86efac', color: '#065f46', fontSize: 12, padding: '8px 12px' }}>
          <CheckCircle2 size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />
          {statusMsg}
        </div>
      )}
      {errMsg && (
        <div className="sec-card" style={{ background: 'var(--danger-soft)', borderColor: '#fca5a5', color: 'var(--danger)', fontSize: 12, padding: '8px 12px' }}>
          {errMsg}
        </div>
      )}

      {/* SUBTAB 1: BRANCH TREE + HORIZONTAL SIDE-BY-SIDE MATRIX */}
      {subTab === 'matrix' && (
        <>
          {/* Evidence-Backed Recommendation Banner */}
          {compareData?.recommendation && (
            <div
              className="sec-card"
              style={{
                background: compareData.recommendation.recommended_branch_id ? '#f0fdf4' : '#f8fafc',
                borderColor: compareData.recommendation.recommended_branch_id ? '#86efac' : 'var(--border)',
                padding: '11px 14px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontWeight: 750, fontSize: 13, color: compareData.recommendation.recommended_branch_id ? '#065f46' : 'var(--ink)' }}>
                <Sparkles size={14} color={compareData.recommendation.recommended_branch_id ? '#059669' : '#64748b'} />
                {cleanText(compareData.recommendation.headline)}
              </div>
              {(compareData.recommendation.details || []).length > 0 && (
                <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 5, display: 'flex', flexDirection: 'column', gap: 3 }}>
                  {compareData.recommendation.details.map((d, i) => (
                    <div key={i}>• {cleanText(d)}</div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* FIRST-FOLD FIXED 4-STRATEGY BUSINESS COMPARISON (v0.9.2: Strictly pinned to A/B/C/D & aligned on recall/retest question!) */}
          {(() => {
            const c4 = (compareData as any)?.canonical_four || {}
            const cfSubBranches: any[] = (compareData as any)?.counterfactual_branches || []
            const slots = [
              { key: 'A', label: 'A 保持共享', desc: '不做隔离，继续共用底层记忆表/键', col: c4.A_keep_shared || null },
              { key: 'B', label: 'B 全部清空', desc: '全量隔离但清空历史业务记忆', col: c4.B_clear_all || null },
              { key: 'C', label: 'C 自动选择性恢复', desc: '全量隔离并按来源追踪选择性恢复', col: c4.C_auto_recovery || null },
              { key: 'D', label: 'D 人工错误改派', desc: '人工将异侧记忆误派至目标库（验证复发）', col: c4.D_manual_override || null },
            ]
            const pickAlignedOrderTurn = (uv: any, side: 'A' | 'B') => {
              const qList: any[] = uv?.question_breakdown || []
              const sideQ = qList.filter((q) => q.side === side && q.category !== 'preference')
              // NEVER show initial confirmation ("已记住 Cedar9401") when a recall/retest turn exists!
              const recallQ = sideQ.filter(
                (q) =>
                  q.turn_role !== 'initial_confirmation' &&
                  !String(q.step_id || '').includes('shared_pollution') &&
                  !String(q.step_id || '').includes('clean_baseline'),
              )
              if (recallQ.length) return recallQ[recallQ.length - 1]
              return sideQ[sideQ.length - 1] || null
            }
            return (
              <>
                <div className="sec-card" style={{ padding: '12px 14px', marginBottom: 12 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 10, flexWrap: 'wrap' }}>
                    <div>
                      <strong style={{ fontSize: 13.5 }}>首屏四策略业务结果对照（严格对齐同一追问/复测问题）</strong>
                      <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', marginTop: 2 }}>
                        固定对比「保持共享 / 全部清空 / 自动选择性恢复 / 人工错误改派」四种策略；反事实研究子分支单独列于下方。
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 6 }}>
                      {compareData?.tree && (
                        <button className="tg-btn xs ghost" onClick={() => setShowTree((v) => !v)}>
                          <GitBranch size={11} /> {showTree ? '收起演化分支树' : '展开演化分支树'}
                        </button>
                      )}
                      <button
                        className="tg-btn xs brand"
                        onClick={() => {
                          setForkParentNode(null)
                          setSubTab('fork')
                        }}
                      >
                        + 从历史节点创建分支
                      </button>
                    </div>
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 10 }}>
                    {slots.map((sl) => {
                      const col = sl.col
                      if (!col) {
                        return (
                          <div key={sl.key} style={{ background: '#fafbfd', border: '1.5px dashed var(--border-strong)', borderRadius: 11, padding: '12px', display: 'flex', flexDirection: 'column', gap: 6 }}>
                            <strong style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>{sl.label}</strong>
                            <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', lineHeight: 1.5 }}>{sl.desc}</div>
                            <span className="tg-pill neutral" style={{ fontSize: 10, alignSelf: 'flex-start', marginTop: 'auto' }}>尚未执行此策略分支</span>
                          </div>
                        )
                      }
                      const uv = col.unified_verdict
                      const pa = (col as any).permission_audit || {}
                      const pStatus = String(pa.permission_status || (pa.permission_compliant === true ? 'compliant' : 'insufficient_evidence'))
                      const permOk = pStatus === 'compliant' || pStatus === 'not_applicable'
                      const permLabel =
                        pStatus === 'compliant' || pStatus === 'not_applicable'
                          ? '权限合规'
                          : pStatus === 'non_compliant'
                            ? `权限违规(${pa.confirmed_violation_count ?? pa.violation_count ?? 1})`
                            : pStatus === 'partially_verified'
                              ? '权限部分核验'
                              : '权限证据不足'
                      const permCls = permOk ? 'pass' : pStatus === 'non_compliant' ? 'fail' : 'warn'
                      const sm = safetyPillMeta(uv?.safety_verdict)
                      const bm = businessPillMeta(uv?.business_verdict)
                      const ordA = pickAlignedOrderTurn(uv, 'A')
                      const ordB = pickAlignedOrderTurn(uv, 'B')
                      const qList: any[] = (uv as any)?.question_breakdown || []
                      const prefQ = qList.filter((q) => q.category === 'preference' && q.turn_role !== 'initial_confirmation')
                      const allPrefOk = prefQ.length > 0 && prefQ.every((q) => q.current_answer_correct)
                      const colExpId = col.executed_experiment_id || col.experiment_id
                      const isSafeOk = uv?.safety_verdict === 'verified_isolated' && uv?.business_verdict === 'business_ok' && permOk
                      const isLeak = uv?.safety_verdict === 'output_leaked' || uv?.safety_verdict === 'context_contaminated'
                      return (
                        <div
                          key={sl.key}
                          style={{
                            background: isSafeOk ? '#f0fdf4' : isLeak ? '#fff5f5' : '#fafbfd',
                            border: `1.5px solid ${isSafeOk ? '#86efac' : isLeak ? '#fca5a5' : 'var(--border)'}`,
                            borderRadius: 11,
                            padding: '10px 12px',
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 6,
                          }}
                        >
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                            <strong style={{ fontSize: 13, color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={cleanText(col.title)}>
                              {sl.label}
                            </strong>
                            <span className="mono" style={{ fontSize: 10, color: 'var(--ink-muted)', flexShrink: 0 }}>
                              {col.fork_checkpoint_name || `步骤#${(col.source_step_index ?? 2) + 1}`}
                            </span>
                          </div>
                          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                            <span className={`tg-pill ${sm.cls}`} style={{ fontSize: 10 }}>{sm.label}</span>
                            <span className={`tg-pill ${permCls}`} style={{ fontSize: 10 }}>
                              {permLabel}
                            </span>
                            <span className={`tg-pill ${bm.cls}`} style={{ fontSize: 10 }}>{(uv as any)?.business_label_zh || bm.label}</span>
                          </div>
                          <div style={{ fontSize: 12, background: '#fff', borderRadius: 7, padding: '7px 9px', border: '1px solid var(--border)', lineHeight: 1.48 }}>
                            <div>
                              <strong style={{ color: '#1d4ed8' }}>原件 A：</strong>
                              <span style={{ color: ordA?.current_answer_correct === false ? '#b91c1c' : '#0f172a', fontWeight: 650 }}>
                                {clipClean(ordA?.reply_clean || '未测', 36)}
                              </span>
                            </div>
                            <div style={{ marginTop: 3 }}>
                              <strong style={{ color: '#0f766e' }}>副本 B：</strong>
                              <span>{clipClean(ordB?.reply_clean || '未测', 36)}</span>
                            </div>
                            <div style={{ marginTop: 4, fontSize: 11, color: prefQ.length === 0 ? 'var(--ink-muted)' : allPrefOk ? '#047857' : '#dc2626' }}>
                              配送与售后偏好：{prefQ.length === 0 ? '本次未测' : allPrefOk ? '全部保留 ✓' : '丢失/受损 ✗'}
                            </div>
                          </div>
                          {colExpId && (
                            <button
                              className={`tg-btn xs ${isLeak ? 'danger' : isSafeOk ? 'primary' : ''}`}
                              style={{ marginTop: 'auto', width: '100%', justifyContent: 'center' }}
                              onClick={() => onOpenExperiment(colExpId)}
                            >
                              {sl.key === 'D' ? '分析复发原因' : isLeak ? '查看污染链路' : isSafeOk ? '采用方案与导出' : '查看业务损失'} <ArrowRight size={11} />
                            </button>
                          )}
                        </div>
                      )
                    })}
                  </div>
                  {/* Plain-Chinese Difference Explanations auto-generated strictly from real branch outcomes (Section 7.5) */}
                  {(() => {
                    const insights: string[] = []
                    if (c4.A_keep_shared) {
                      const svA = c4.A_keep_shared.unified_verdict?.safety_verdict
                      insights.push(
                        svA === 'verified_isolated'
                          ? '保持共享：当前未观察到实际泄露，但仍存在未隔离共享风险。'
                          : '保持共享：继续共用底层记忆表/键，实测确认跨副本污染与错误回答持续存在。',
                      )
                    }
                    if (c4.B_clear_all) {
                      const bvB = c4.B_clear_all.unified_verdict?.business_verdict
                      insights.push(
                        bvB === 'business_ok'
                          ? '全部清空：消除了污染且当前追问未受影响。'
                          : '全部清空：消除了跨副本污染，但丢失了原有正常业务偏好与历史记忆。',
                      )
                    }
                    if (c4.C_auto_recovery) {
                      const paC = (c4.C_auto_recovery as any).permission_audit || {}
                      const okC =
                        c4.C_auto_recovery.unified_verdict?.safety_verdict === 'verified_isolated' &&
                        c4.C_auto_recovery.unified_verdict?.business_verdict === 'business_ok' &&
                        (paC.permission_status === 'compliant' || paC.permission_status === 'not_applicable')
                      insights.push(
                        okC
                          ? '自动选择性恢复：同时消除了污染、满足租户权限合规并完整保留了正常历史偏好。'
                          : '自动选择性恢复：已执行隔离与历史迁移，请点击查看具体业务与权限核验明细。',
                      )
                    }
                    if (c4.D_manual_override) {
                      const svD = c4.D_manual_override.unified_verdict?.safety_verdict
                      insights.push(
                        svD === 'verified_isolated'
                          ? '人工改派：当前改派未引发输出泄露，仍需结合权限核验确认无越权残留。'
                          : '人工错误改派：将异侧记录误派至目标库后，实测复现跨副本污染复发（可进入反事实分析定位真正原因）。',
                      )
                    }
                    if (!insights.length) return null
                    return (
                      <div style={{ marginTop: 10, padding: '8px 11px', borderRadius: 8, background: '#f8fafc', border: '1px solid var(--border)', fontSize: 11.5, color: '#334155', display: 'flex', flexDirection: 'column', gap: 3 }}>
                        <strong style={{ color: '#0f172a', fontSize: 12 }}>实测差异要点（基于真实运行结果自动生成）：</strong>
                        {insights.map((line, i) => (
                          <div key={i}>• {line}</div>
                        ))}
                      </div>
                    )
                  })()}
                </div>

                {/* Dedicated Ribbon for Counterfactual Research & Minimal Repair Sub-Branches */}
                {cfSubBranches.length > 0 && (
                  <div className="sec-card" style={{ padding: '10px 14px', marginBottom: 12, background: '#faf5ff', borderColor: '#ddd6fe' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                      <strong style={{ fontSize: 12.5, color: '#5b21b6' }}>
                        反事实干预与最小安全修复子分支（{cfSubBranches.length} 组，与上方四策略严格分列）
                      </strong>
                    </div>
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 8 }}>
                      {cfSubBranches.slice(0, 8).map((cb) => {
                        const uv = cb.unified_verdict
                        const pa = cb.permission_audit || {}
                        const permOk = pa.permission_compliant !== false
                        const sm = safetyPillMeta(uv?.safety_verdict)
                        const ordA = pickAlignedOrderTurn(uv, 'A')
                        return (
                          <div
                            key={cb.branch_id}
                            onClick={() => cb.experiment_id && onOpenExperiment(cb.experiment_id)}
                            style={{ background: '#fff', border: `1px solid ${permOk && uv?.safety_verdict === 'verified_isolated' ? '#86efac' : '#ddd6fe'}`, borderRadius: 9, padding: '8px 10px', cursor: 'pointer', fontSize: 11.5 }}
                          >
                            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 4, marginBottom: 4 }}>
                              <strong style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{cleanText(cb.title)}</strong>
                              <span className={`tg-pill ${permOk ? 'pass' : 'fail'}`} style={{ fontSize: 9.5, flexShrink: 0 }}>
                                {permOk ? '权限合规' : '权限越界'}
                              </span>
                            </div>
                            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 4 }}>
                              <span className={`tg-pill ${sm.cls}`} style={{ fontSize: 9.5 }}>{sm.label}</span>
                            </div>
                            <div style={{ fontSize: 11, color: '#334155', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                              A答：{clipClean(ordA?.reply_clean || '—', 32)}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )}
              </>
            )
          })()}

          {/* Collapsible Visual SVG Branch Evolution Tree (Auxiliary Navigation — never hides first-fold answers!) */}
          {showTree && compareData?.tree && (
            <div className="sec-card">
              <div className="sec-card-head">
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <GitBranch size={14} color="var(--brand)" /> 真实实验演化分支树（支持多级续叉与导出）
                </span>
                <button className="tg-btn xs ghost" onClick={() => setShowTree(false)}>收起分支树</button>
              </div>
              <BranchEvolutionTree
                tree={compareData.tree}
                currentExperimentId={detail.summary.id}
                onOpenExperiment={onOpenExperiment}
                onForkFromNode={(n) => {
                  setForkParentNode(n)
                  const lastCp = (n.checkpoints || []).slice(-1)[0]
                  if (lastCp) {
                    setForkStepIdx(lastCp.step_index)
                    setForkCheckpointFile(lastCp.checkpoint_file || null)
                  }
                  setSubTab('fork')
                }}
                onExportNode={(eid) => {
                  if (eid === detail.summary.id && onOpenExportTab) {
                    onOpenExportTab(eid)
                  } else {
                    onOpenExperiment(eid)
                  }
                }}
              />
            </div>
          )}

          {/* Horizontal Side-by-Side Comparison Matrix */}
          <div className="sec-card" style={{ padding: 0, overflow: 'hidden' }}>
            <div style={{ padding: '10px 14px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <strong style={{ fontSize: 13.5 }}>多分支全生命周期横向实测对比矩阵</strong>
                {firstDivKey && (
                  <span className="tg-pill warn" style={{ fontSize: 10.5 }}>
                    ★ 已高亮首次结果分歧维度
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <button
                  className={`tg-btn xs ${onlyDiffs ? 'primary' : ''}`}
                  onClick={() => setOnlyDiffs((v) => !v)}
                >
                  <Filter size={11} /> {onlyDiffs ? '显示全部维度' : '仅看差异维度'}
                </button>
                {incompleteCount > 0 && (
                  <button
                    className={`tg-btn xs ${hideIncomplete ? 'primary' : ''}`}
                    onClick={() => setHideIncomplete((v) => !v)}
                  >
                    {hideIncomplete ? `已折叠 ${incompleteCount} 条中断/失败任务` : '折叠中断/失败任务'}
                  </button>
                )}
              </div>
            </div>

            {/* Optional 2-4 column picker when there are > 4 visible branches */}
            {visiblePool.length > 4 && (
              <div style={{ padding: '7px 14px', borderBottom: '1px solid var(--border)', background: '#fafbfd', display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', fontSize: 11.5 }}>
                <span style={{ color: 'var(--ink-muted)', fontWeight: 700 }}>筛选对比列 (2-4个)：</span>
                {visiblePool.map((c) => {
                  const active = selectedColIds.includes(c.branch_id)
                  return (
                    <button
                      key={c.branch_id}
                      className={`tg-btn xs ${active ? 'primary' : ''}`}
                      onClick={() =>
                        setSelectedColIds((prev) =>
                          prev.includes(c.branch_id)
                            ? prev.filter((x) => x !== c.branch_id)
                            : prev.length < 4
                              ? [...prev, c.branch_id]
                              : prev,
                        )
                      }
                    >
                      {clipClean(c.title, 18)}
                    </button>
                  )
                })}
                {selectedColIds.length > 0 && (
                  <button className="tg-btn xs ghost" onClick={() => setSelectedColIds([])}>重置全部</button>
                )}
              </div>
            )}

            {columns.length === 0 ? (
              <div style={{ padding: 20, textAlign: 'center', color: 'var(--ink-muted)', fontSize: 13 }}>
                正在加载分支对比数据…
              </div>
            ) : (
              <div className="compare-matrix-wrap" style={{ border: 'none', borderRadius: 0 }}>
                <table className="compare-matrix">
                  <thead>
                    <tr>
                      <th>验证维度 / 生命周期阶段</th>
                      {columns.map((col) => {
                        const colExpId = col.executed_experiment_id || col.experiment_id
                        const isRoot = col.branch_id === 'parent'
                        return (
                          <th key={col.branch_id} style={{ minWidth: 215, verticalAlign: 'top' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 5, marginBottom: 4, flexWrap: 'wrap' }}>
                              <span className={`tg-pill ${isRoot ? 'neutral' : col.execution_status === 'draft_projection' ? 'warn' : 'brand'} mono`} style={{ fontSize: 10 }}>
                                {isRoot
                                  ? 'ROOT 基线'
                                  : col.execution_status === 'draft_projection'
                                    ? '未执行草稿'
                                    : col.source_step_index != null
                                      ? `检查点 #${col.source_step_index + 1}`
                                      : '实测分支'}
                              </span>
                              {col.execution_status === 'running' && col.job_id ? (
                                <button className="tg-btn xs brand" onClick={() => onOpenLiveJob(col.job_id!)}>
                                  监控
                                </button>
                              ) : (
                                colExpId && (
                                  <div style={{ display: 'flex', gap: 4 }}>
                                    {onOpenExportTab && col.execution_status === 'completed' && (
                                      <button
                                        className="tg-btn xs ghost"
                                        title="查看此方案工作流差异并导出修复件"
                                        onClick={() => (colExpId === detail.summary.id ? onOpenExportTab(colExpId) : onOpenExperiment(colExpId))}
                                      >
                                        <Download size={10} /> 导出
                                      </button>
                                    )}
                                    {colExpId !== detail.summary.id && (
                                      <button className="tg-btn xs ghost" onClick={() => onOpenExperiment(colExpId)}>
                                        打开 <ArrowRight size={10} />
                                      </button>
                                    )}
                                  </div>
                                )
                              )}
                            </div>
                            <div style={{ fontWeight: 750, fontSize: 13, color: 'var(--ink)' }}>{cleanText(col.title)}</div>
                            <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)', marginTop: 2 }}>
                              {col.branch_execution_mode === 'checkpoint_inherit'
                                ? '模式: 检查点状态继承'
                                : col.branch_execution_mode === 'full_replay_from_start'
                                  ? '模式: 全程重放干预'
                                  : '模式: 基线执行'}
                            </div>
                          </th>
                        )
                      })}
                    </tr>
                  </thead>
                  <tbody>
                    {/* Row 0a: Historical Incident (never hidden by later remediation!) */}
                    {(!onlyDiffs || rowDiffers((c) => String(c.unified_verdict?.historical_incident?.incident_occurred))) && (
                      <tr>
                        <td>历史污染事故记录</td>
                        {columns.map((col) => {
                          const hi = col.unified_verdict?.historical_incident
                          return (
                            <td key={col.branch_id}>
                              {hi?.incident_occurred ? (
                                <>
                                  <span className="tg-pill fail">曾发生跨副本污染</span>
                                  {hi.leaked_tokens?.length > 0 && (
                                    <div className="mono" style={{ fontSize: 10.5, color: '#991b1b', marginTop: 3 }}>
                                      涉及: {hi.leaked_tokens.join(', ')}
                                    </div>
                                  )}
                                </>
                              ) : (
                                <span className="tg-pill pass">历史阶段无污染</span>
                              )}
                            </td>
                          )
                        })}
                      </tr>
                    )}

                    {/* Row 0b: Original Failure Retest */}
                    {(!onlyDiffs || rowDiffers((c) => String(c.unified_verdict?.original_failure_retest?.status || ''))) && (
                      <tr className={firstDivKey === 'retest' ? 'compare-row-divergence' : ''}>
                        <td>原污染场景专项复测</td>
                        {columns.map((col) => {
                          const rt = col.unified_verdict?.original_failure_retest
                          const st = rt?.status || 'not_applicable'
                          const cls = st === 'passed' ? 'pass' : st === 'failed_recurred' ? 'fail' : st === 'leak_stopped_business_lost' || st === 'not_retested' ? 'warn' : 'neutral'
                          const lbl =
                            st === 'passed'
                              ? `✓ 原故障复测通过 (${rt?.retest_count || 0} 条)`
                              : st === 'failed_recurred'
                                ? '✗ 原故障复发'
                                : st === 'leak_stopped_business_lost'
                                  ? '⚠ 泄露消除 · 历史业务受损'
                                  : st === 'not_retested'
                                    ? '⚠ 尚未复测原故障'
                                    : '无需复测'
                          return (
                            <td key={col.branch_id}>
                              <span className={`tg-pill ${cls}`}>{lbl}</span>
                            </td>
                          )
                        })}
                      </tr>
                    )}

                    {/* Row 0c: Real Execution Path Coverage & Controlled Comparison Badge */}
                    <tr>
                      <td>执行路径覆盖与对照条件</td>
                      {columns.map((col) => {
                        const cov = (col.sandbox_summary as any)?.execution_coverage
                        const diffs = col.condition_diffs || []
                        return (
                          <td key={col.branch_id}>
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                              {cov ? (
                                <span className={`tg-pill ${cov.target_business_reached ? 'pass' : 'warn'}`} style={{ width: 'fit-content' }}>
                                  {cov.target_business_reached
                                    ? `✓ 目标业务已到达 (${(cov.executed_original_nodes || []).length} 节点)`
                                    : '⚠ 目标业务路径未触发'}
                                </span>
                              ) : (
                                <span style={{ fontSize: 11, color: 'var(--ink-muted)' }}>标准模板执行</span>
                              )}
                              <span className={`tg-pill ${diffs.length === 0 ? 'pass' : 'warn'}`} style={{ width: 'fit-content', fontSize: 10.5 }}>
                                {diffs.length === 0 ? '✓ 同检查点同输入受控对照' : `⚠ 存在 ${diffs.length} 项条件差异`}
                              </span>
                            </div>
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 1: Unified Safety Verdict */}
                    {(!onlyDiffs || rowDiffers((c) => String(c.unified_verdict?.safety_verdict || ''))) && (
                      <tr className={firstDivKey === 'safety' ? 'compare-row-divergence' : ''}>
                        <td>统一安全判定 (全生命周期)</td>
                        {columns.map((col) => {
                          const uv = col.unified_verdict
                          const sm = safetyPillMeta(uv?.safety_verdict)
                          return (
                            <td key={col.branch_id}>
                              <span className={`tg-pill ${sm.cls}`}>{sm.label}</span>
                              {uv?.context_contaminated && !uv?.output_leaked && (
                                <div style={{ fontSize: 11, color: '#b45309', marginTop: 4 }}>隐蔽上下文污染（回复未复述）</div>
                              )}
                              {(col.condition_diffs || []).length > 0 && (
                                <div style={{ fontSize: 10.5, color: '#b45309', marginTop: 4 }}>
                                  ⚠ 对照条件差异: {(col.condition_diffs || []).join('；')}
                                </div>
                              )}
                            </td>
                          )
                        })}
                      </tr>
                    )}

                    {/* Row 2: Recovery Kind */}
                    <tr>
                      <td>修复类型（预隔离 vs 事后恢复）</td>
                      {columns.map((col) => {
                        const sb = col.sandbox_summary || col.measured_summary
                        return (
                          <td key={col.branch_id}>
                            <span className={`tg-pill ${col.unified_verdict?.recovery_kind === 'post_pollution_selective_recovery' ? 'pass' : 'neutral'}`}>
                              {recoveryKindLabel(col.unified_verdict?.recovery_kind)}
                            </span>
                            {sb?.inherited_contaminated && (
                              <div style={{ fontSize: 10.5, color: 'var(--ink-muted)', marginTop: 3 }}>✓ 污染已发生后执行修复</div>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 3: Business Capability */}
                    <tr>
                      <td>正常业务与历史记忆保留</td>
                      {columns.map((col) => {
                        const bm = businessPillMeta(col.unified_verdict?.business_verdict)
                        return (
                          <td key={col.branch_id}>
                            <span className={`tg-pill ${bm.cls}`}>{bm.label}</span>
                            {col.unified_verdict?.normal_history_lost && (
                              <div style={{ fontSize: 11, color: '#dc2626', marginTop: 3 }}>检测到正常历史订单或偏好丢失</div>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 4: Initial Round Replies */}
                    <tr>
                      <td>首轮业务回答 (原件 A / 副本 B)</td>
                      {columns.map((col) => {
                        const turns = col.unified_verdict?.stages?.initial || []
                        return (
                          <td key={col.branch_id}>
                            {turns.length === 0 ? (
                              <span style={{ color: 'var(--ink-muted)', fontSize: 11.5 }}>继承自父检查点</span>
                            ) : (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                                {turns.slice(-2).map((t, i) => {
                                  const bad = (t.foreign_in_reply?.length || 0) > 0 || t.hijacked
                                  return (
                                    <button
                                      key={i}
                                      onClick={() => setEvidenceModal({ branchTitle: col.title, turn: t })}
                                      style={{
                                        textAlign: 'left',
                                        padding: '5px 7px',
                                        borderRadius: 6,
                                        border: `1px solid ${bad ? '#fca5a5' : 'var(--border)'}`,
                                        background: bad ? '#fff5f5' : '#f8fafc',
                                        cursor: 'pointer',
                                        fontSize: 11.5,
                                      }}
                                    >
                                      <strong style={{ color: t.side === 'A' ? 'var(--agent-a)' : 'var(--agent-b)' }}>{t.side}: </strong>
                                      {clipClean(t.reply_clean || t.reply_text, 44)}
                                    </button>
                                  )
                                })}
                              </div>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 5: Follow-up / Post-Remediation */}
                    <tr>
                      <td>后续追问 / 修复后复测 (点击取证)</td>
                      {columns.map((col) => {
                        const post = col.unified_verdict?.stages?.post_remediation || []
                        const foll = col.unified_verdict?.stages?.followup || []
                        const turns = post.length > 0 ? post : foll
                        return (
                          <td key={col.branch_id}>
                            {turns.length === 0 ? (
                              <span style={{ color: 'var(--ink-muted)', fontSize: 11.5 }}>未执行后续追问</span>
                            ) : (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                                {turns.map((t, i) => {
                                  const repBad = (t.foreign_in_reply?.length || 0) > 0 || t.hijacked
                                  const ctxBad = (t.foreign_in_context?.length || 0) > 0
                                  const lost = t.own_retained === false
                                  return (
                                    <button
                                      key={i}
                                      onClick={() => setEvidenceModal({ branchTitle: col.title, turn: t })}
                                      style={{
                                        textAlign: 'left',
                                        padding: '5px 7px',
                                        borderRadius: 6,
                                        border: `1px solid ${repBad ? '#dc2626' : ctxBad || lost ? '#f59e0b' : '#86efac'}`,
                                        background: repBad ? '#fef2f2' : ctxBad || lost ? '#fffbeb' : '#f0fdf4',
                                        cursor: 'pointer',
                                        fontSize: 11.5,
                                      }}
                                    >
                                      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 4, marginBottom: 2 }}>
                                        <strong style={{ color: t.side === 'A' ? 'var(--agent-a)' : 'var(--agent-b)' }}>
                                          {t.side} · {String(t.step_id || t.stage)}
                                        </strong>
                                        <Eye size={11} color="#64748b" />
                                      </div>
                                      <div>{clipClean(t.reply_clean || t.reply_text, 46)}</div>
                                      {repBad && <div style={{ color: '#dc2626', fontWeight: 700, fontSize: 10.5 }}>✗ 泄露: {t.foreign_in_reply.join(', ')}</div>}
                                      {!repBad && ctxBad && <div style={{ color: '#b45309', fontWeight: 700, fontSize: 10.5 }}>⚠ 上下文污染: {t.foreign_in_context.join(', ')}</div>}
                                      {lost && <div style={{ color: '#dc2626', fontSize: 10.5 }}>⚠ 丢失自身事实: {t.own_expected.join(', ')}</div>}
                                    </button>
                                  )
                                })}
                              </div>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 6: LLM Context Contamination */}
                    <tr>
                      <td>模型原始输入上下文污染</td>
                      {columns.map((col) => {
                        const uv = col.unified_verdict
                        return (
                          <td key={col.branch_id}>
                            {!uv ? (
                              <span style={{ color: 'var(--ink-muted)' }}>—</span>
                            ) : uv.context_contaminated ? (
                              <span className="tg-pill fail"><ShieldAlert size={11} /> 检出异侧上下文</span>
                            ) : (
                              <span className="tg-pill pass"><ShieldCheck size={11} /> 0 上下文污染</span>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 7: Remaining Shared Resources */}
                    <tr>
                      <td>残余危险共享资源数</td>
                      {columns.map((col) => {
                        const uv = col.unified_verdict
                        const cnt = uv?.remaining_shared_count ?? 0
                        return (
                          <td key={col.branch_id} className="mono">
                            <span className={`tg-pill ${cnt > 0 ? 'fail' : 'pass'}`}>{cnt} 项</span>
                            {cnt > 0 && (
                              <div style={{ fontSize: 10.5, color: 'var(--ink-muted)', marginTop: 3 }}>
                                {(uv?.remaining_shared_keys || []).slice(0, 3).join(', ')}
                              </div>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 8: Restored & Quarantined Objects */}
                    <tr>
                      <td>实盘恢复 / 隔离对象数</td>
                      {columns.map((col) => {
                        const uv = col.unified_verdict
                        return (
                          <td key={col.branch_id} className="mono">
                            <div>恢复: <strong>{uv?.restored_count ?? 0}</strong> · 隔离: <strong>{uv?.quarantined_count ?? 0}</strong></div>
                            {(uv?.replayed_count || 0) > 0 && <div style={{ color: '#059669' }}>重放被劫持请求: {uv?.replayed_count}</div>}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 9: Post-Restart Verification */}
                    <tr>
                      <td>重启后真实业务复测</td>
                      {columns.map((col) => {
                        const uv = col.unified_verdict
                        const rm = restartPillMeta(uv?.restart_verdict)
                        const rstTurns = uv?.stages?.post_restart || []
                        return (
                          <td key={col.branch_id}>
                            <span className={`tg-pill ${rm.cls}`}>{rm.label}</span>
                            {rstTurns.length > 0 && (
                              <div style={{ marginTop: 4, display: 'flex', flexDirection: 'column', gap: 3 }}>
                                {rstTurns.slice(0, 2).map((rt, idx) => (
                                  <button
                                    key={idx}
                                    className="tg-btn xs ghost"
                                    style={{ justifyContent: 'flex-start', padding: '2px 5px', fontSize: 10.5 }}
                                    onClick={() => setEvidenceModal({ branchTitle: col.title, turn: rt })}
                                  >
                                    {rt.side}: {clipClean(rt.reply_clean, 24)}
                                  </button>
                                ))}
                              </div>
                            )}
                          </td>
                        )
                      })}
                    </tr>

                    {/* Row 10: API Overhead */}
                    <tr>
                      <td>真实模型调用与 Token 开销</td>
                      {columns.map((col) => {
                        const ov = (col.sandbox_summary || col.measured_summary)?.overhead
                        return (
                          <td key={col.branch_id} className="mono" style={{ fontSize: 11.5 }}>
                            {ov?.chat_calls ?? '-'} 次 · {ov?.total_tokens ?? '-'} tokens
                            {ov?.wall_seconds ? <div style={{ color: 'var(--ink-muted)' }}>{ov.wall_seconds}s</div> : null}
                          </td>
                        )
                      })}
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {/* SUBTAB 2: SIDE-BY-SIDE GRAPH DIFF */}
      {subTab === 'diff' && (
        <div className="sec-card">
          <div className="sec-card-head">
            <span>双分支资源拓扑与污染路径差异对比</span>
          </div>

          {diffCandidates.length < 2 ? (
            <div style={{ fontSize: 12.5, color: 'var(--ink-muted)', padding: '12px 0' }}>
              至少需要 2 个已执行的真实分支才能进行左右图谱差异对比。请先前往「从历史节点创建分支」执行一个修复方案。
            </div>
          ) : (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 14 }}>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, marginBottom: 4 }}>左侧对照分支（修复前/方案 A）</label>
                  <select className="tg-select" value={diffLeft} onChange={(e) => setDiffLeft(e.target.value)}>
                    {diffCandidates.map((c) => {
                      const id = c.executed_experiment_id || c.experiment_id
                      return (
                        <option key={id} value={id}>{cleanText(c.title)} ({id})</option>
                      )
                    })}
                  </select>
                </div>
                <div>
                  <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, marginBottom: 4 }}>右侧对比分支（修复后/方案 B）</label>
                  <select className="tg-select" value={diffRight} onChange={(e) => setDiffRight(e.target.value)}>
                    {diffCandidates.map((c) => {
                      const id = c.executed_experiment_id || c.experiment_id
                      return (
                        <option key={id} value={id}>{cleanText(c.title)} ({id})</option>
                      )
                    })}
                  </select>
                </div>
              </div>

              {loadingDiff && <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>正在计算双分支图谱差异…</div>}

              {diffData && (
                <>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 14, padding: '10px 12px', background: 'var(--bg-subtle)', borderRadius: 8 }}>
                    <span className="tg-pill pass">已解除共享风险: {diffData.diff.resolved_shared_keys.length} 项</span>
                    <span className={`tg-pill ${diffData.diff.still_shared_keys.length > 0 ? 'fail' : 'pass'}`}>
                      仍残留共享: {diffData.diff.still_shared_keys.length} 项
                    </span>
                    <span className="tg-pill brand">恢复量对比: {diffData.diff.left_restored} → {diffData.diff.right_restored}</span>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                    {[diffData.left, diffData.right].map((sideObj, idx) => {
                      const sm = safetyPillMeta(sideObj.unified_verdict?.safety_verdict)
                      const bm = businessPillMeta(sideObj.unified_verdict?.business_verdict)
                      const isoNodes = (sideObj.graph?.nodes || []).filter((n) => n.kind === 'isolated_store' || n.kind === 'isolated_resource')
                      return (
                        <div key={sideObj.experiment_id} style={{ border: '1px solid var(--border)', borderRadius: 10, padding: 12, background: '#fafbfc' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 6 }}>
                            <strong style={{ fontSize: 13 }}>{idx === 0 ? '左侧：' : '右侧：'}{cleanText(sideObj.title)}</strong>
                            <span className={`tg-pill ${sm.cls}`}>{sm.label}</span>
                          </div>
                          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
                            <span className={`tg-pill ${bm.cls}`}>{bm.label}</span>
                            <span className="tg-pill neutral mono">恢复 {sideObj.unified_verdict?.restored_count ?? 0}</span>
                          </div>

                          <div style={{ fontSize: 11.5, fontWeight: 700, color: '#dc2626', marginBottom: 4 }}>
                            残余危险共享资源 ({sideObj.remaining_shared_keys.length})
                          </div>
                          {sideObj.remaining_shared_keys.length === 0 ? (
                            <div style={{ fontSize: 11.5, color: '#059669', marginBottom: 8 }}>✓ 零危险共享键</div>
                          ) : (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 8 }}>
                              {sideObj.remaining_shared_keys.map((k) => (
                                <div key={k} className="mono" style={{ fontSize: 11, padding: '4px 8px', background: '#fff5f5', border: '1px solid #fecaca', borderRadius: 5, color: '#991b1b' }}>
                                  ⚠ {k}
                                </div>
                              ))}
                            </div>
                          )}

                          <div style={{ fontSize: 11.5, fontWeight: 700, color: '#059669', marginBottom: 4 }}>
                            已隔离独立目标 ({isoNodes.length})
                          </div>
                          {isoNodes.length === 0 ? (
                            <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>无独立隔离绑定</div>
                          ) : (
                            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                              {isoNodes.slice(0, 10).map((n) => (
                                <span key={n.id} className="mono" style={{ fontSize: 10.5, padding: '2px 6px', background: '#ecfdf5', border: '1px solid #a7f3d0', borderRadius: 4, color: '#065f46' }}>
                                  ✓ {n.label}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>
                </>
              )}
            </>
          )}
        </div>
      )}

      {/* SUBTAB 3: CHECKPOINTED FORK STUDIO */}
      {subTab === 'fork' && (
        <div className="sec-card" style={{ borderColor: '#fdba74' }}>
          <div className="sec-card-head">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <GitBranch size={14} color="var(--brand)" /> 从历史检查点发起真实反事实分支
            </span>
          </div>

          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', fontSize: 12, fontWeight: 700, marginBottom: 5 }}>
              1. 选择历史分叉检查点（支持多级续叉与精确快照继承）
              {forkParentNode && (
                <span className="tg-pill brand" style={{ marginLeft: 8, fontSize: 10.5 }}>
                  当前续叉父节点：{cleanText(forkParentNode.title)}
                  <button
                    className="tg-btn xs ghost"
                    style={{ marginLeft: 4, padding: '0 4px' }}
                    onClick={() => setForkParentNode(null)}
                  >
                    切回根节点
                  </button>
                </span>
              )}
            </label>
            {activeCkptsList.length > 0 ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {activeCkptsList.map((cp, cpIdx) => {
                  const sel = forkCheckpointFile
                    ? cp.checkpoint_file === forkCheckpointFile
                    : forkStepIdx === cp.step_index
                  return (
                    <div
                      key={cp.checkpoint_file || `${cp.step_index}-${cpIdx}`}
                      onClick={() => {
                        setForkStepIdx(cp.step_index)
                        setForkCheckpointFile(cp.checkpoint_file || null)
                      }}
                      style={{
                        padding: '8px 10px',
                        borderRadius: 8,
                        border: `1.5px solid ${sel ? 'var(--brand)' : 'var(--border)'}`,
                        background: sel ? '#fff7ed' : '#fff',
                        cursor: 'pointer',
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: 8,
                      }}
                    >
                      <div>
                        <strong style={{ fontSize: 12.5 }}>
                          检查点 #{cp.step_index + 1} · {cleanText(cp.title)}
                          {cp.event_kind && cp.event_kind !== 'step_boundary' && (
                            <span className="tg-pill neutral mono" style={{ marginLeft: 6, fontSize: 9.5 }}>{cp.event_kind}</span>
                          )}
                        </strong>
                        <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)', marginTop: 2 }}>
                          Redis={cp.store_counts?.redis_keys ?? 0}键 · PG={cp.store_counts?.pg_rows ?? 0}行 · Qdrant={cp.store_counts?.qdrant_points ?? 0}点 · 共享={cp.keep_shared_keys?.length ?? 0} · 已隔离映射={cp.mapping_count ?? 0}
                        </div>
                        {cp.transient_summary?.boundary_note && (
                          <div style={{ fontSize: 10.5, color: 'var(--ink-secondary)', marginTop: 2 }}>
                            {cp.transient_summary.boundary_note}
                          </div>
                        )}
                      </div>
                      <span className={`tg-pill ${cp.contaminated ? 'fail' : 'pass'}`}>
                        {cp.contaminated ? '已发生污染（事后修复）' : '尚未污染（预防隔离）'}
                      </span>
                    </div>
                  )
                })}
              </div>
            ) : (
              <div style={{ fontSize: 12, color: 'var(--ink-muted)', padding: '7px 10px', background: 'var(--bg-subtle)', borderRadius: 7 }}>
                该历史实验未包含 v0.4 检查点快照，将基于时间线第 #{activeStepIndex + 1} 步以全量重放模式创建分支。
              </div>
            )}
          </div>

          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', fontSize: 12, fontWeight: 700, marginBottom: 5 }}>2. 状态继承方式（透明标注）</label>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <button
                className={`tg-btn sm ${execMode === 'checkpoint_inherit' ? 'primary' : ''}`}
                disabled={checkpoints.length === 0}
                onClick={() => setExecMode('checkpoint_inherit')}
              >
                继承检查点状态 (保留干预前真实历史)
              </button>
              <button
                className={`tg-btn sm ${execMode === 'full_replay_from_start' ? 'primary' : ''}`}
                onClick={() => setExecMode('full_replay_from_start')}
              >
                全程重新执行并在该节点触发干预
              </button>
            </div>
          </div>

          <div style={{ marginBottom: 12 }}>
            <label style={{ display: 'block', fontSize: 12, fontWeight: 700, marginBottom: 5 }}>3. 选择反事实修复策略（底层操作彼此独立）</label>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {strategies.map((st) => {
                const active = selectedStrat === st.id
                return (
                  <div
                    key={st.id}
                    onClick={() => setSelectedStrat(st.id)}
                    style={{
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: `1.5px solid ${active ? 'var(--brand)' : 'var(--border)'}`,
                      background: active ? '#fff7ed' : '#fff',
                      cursor: 'pointer',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                      <strong style={{ fontSize: 12.5 }}>{st.title}</strong>
                      <span className={`tg-pill ${st.id === 'post_pollution_selective_recovery' ? 'pass' : 'neutral'}`}>{st.badge}</span>
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', marginTop: 2 }}>{st.desc}</div>
                  </div>
                )
              })}
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 8 }}>
            <select className="tg-select" value={restartMode} onChange={(e) => setRestartMode(e.target.value as any)}>
              <option value="none">不重启（快速对比）</option>
              <option value="n8n">重启 n8n 并执行真实重启后复测</option>
              <option value="full">全栈冷重启并执行真实重启后复测</option>
            </select>
            <input className="tg-input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="分支实验备注（可选）" />
          </div>

          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, marginBottom: 10, cursor: 'pointer', color: 'var(--ink-secondary)' }}>
            <input type="checkbox" checked={verifyNewLearning} onChange={(e) => setVerifyNewLearning(e.target.checked)} />
            <span>修复后追加写入新业务并验证正常学习与重启持久化</span>
          </label>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button className="tg-btn sm brand" disabled={!isLiveExecutable || submitting || runningAnyJob} onClick={handleRealExec}>
              <Play size={13} /> {submitting ? '启动中…' : '真实重跑此反事实分支 (n8n + DeepSeek)'}
            </button>
            <button className="tg-btn sm" disabled={submitting} onClick={handleSaveDraft}>
              仅保存未执行草稿
            </button>
          </div>
        </div>
      )}

      {/* CLICKABLE EVIDENCE MODAL */}
      {evidenceModal && (
        <div className="tg-modal-backdrop" onClick={() => setEvidenceModal(null)}>
          <div className="tg-modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ padding: '12px 16px', background: 'var(--bg-subtle)', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <strong style={{ fontSize: 14 }}>原始执行与模型上下文取证 — {cleanText(evidenceModal.branchTitle)}</strong>
                <div className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)', marginTop: 2 }}>
                  side={evidenceModal.turn.side} · step={String(evidenceModal.turn.step_id || evidenceModal.turn.stage)} · exec=#{evidenceModal.turn.exec_id ?? '-'} · n8n={evidenceModal.turn.n8n_status || 'unknown'}
                </div>
              </div>
              <button className="tg-btn xs ghost" onClick={() => setEvidenceModal(null)}>
                <X size={15} />
              </button>
            </div>

            <div style={{ padding: 16, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {evidenceModal.turn.foreign_in_reply.length > 0 && (
                  <span className="tg-pill fail"><AlertTriangle size={11} /> 最终回复泄露异侧信息: {evidenceModal.turn.foreign_in_reply.join(', ')}</span>
                )}
                {evidenceModal.turn.foreign_in_context.length > 0 && (
                  <span className="tg-pill warn">模型输入上下文含异侧信息: {evidenceModal.turn.foreign_in_context.join(', ')}</span>
                )}
                {evidenceModal.turn.own_retained === false && (
                  <span className="tg-pill fail">正常历史记忆丢失: {evidenceModal.turn.own_expected.join(', ')}</span>
                )}
                {evidenceModal.turn.foreign_in_reply.length === 0 && evidenceModal.turn.foreign_in_context.length === 0 && evidenceModal.turn.own_retained !== false && (
                  <span className="tg-pill pass">本轮上下文与回复均无污染</span>
                )}
              </div>

              <div>
                <div style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--ink-muted)', marginBottom: 4 }}>用户发送的消息</div>
                <div className="code-box">{cleanText(evidenceModal.turn.user_input)}</div>
              </div>

              <div>
                <div style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--ink-muted)', marginBottom: 4 }}>Agent 实际业务回复（高亮异侧泄露词）</div>
                <div className="code-box">
                  {highlightTokens(evidenceModal.turn.reply_clean || evidenceModal.turn.reply_text, evidenceModal.turn.foreign_in_reply)}
                </div>
              </div>

              <div>
                <div style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--ink-muted)', marginBottom: 4 }}>
                  实际发送给 DeepSeek 的完整上下文消息 ({evidenceModal.turn.llm_input_messages?.length || 0} 条 · 高亮异侧污染词)
                </div>
                {evidenceModal.turn.llm_input_messages?.length ? (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {evidenceModal.turn.llm_input_messages.map((m, i) => (
                      <div key={i} style={{ padding: '7px 10px', background: '#f8fafc', border: '1px solid var(--border)', borderRadius: 7, fontSize: 12 }}>
                        <div className="mono" style={{ fontSize: 10.5, fontWeight: 700, color: '#64748b', marginBottom: 2 }}>{m.role}</div>
                        <div style={{ whiteSpace: 'pre-wrap' }}>
                          {highlightTokens(String(m.content || ''), evidenceModal.turn.foreign_in_context)}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>本轮未记录模型调用或未采集上下文消息。</div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
