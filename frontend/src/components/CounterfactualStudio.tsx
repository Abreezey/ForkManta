/**
 * ForkManta v1.0.0-rc.1 — Counterfactual Attribution, Dynamic Decision Graph & 3-Tier Repair Studio.
 *
 * Fixes from Codex REVIEW-0.9.2:
 *   1. Fixes Target Side display bug: uses `study?.target_side || candInfo?.target_side || targetTurn?.side`
 *      so Copy B faults display `副本 B` BEFORE the study completes!
 *   2. Stratified Attribution Layers: clearly separates Business Fault Sources, Context Exposure Sources,
 *      Permission Violation Sources, and Unrelated / Not-Applicable records!
 *   3. Real Execution Writeback Display: automatically refreshes & displays executed E1/E2/E3/Custom
 *      repairs right on the 3-tier cards AND graph, surviving reload & server restart!
 *   4. Explicit `minimality_scope` disclosure & task-scoped `side_effect_tasks` visibility!
 *   5. Pre-Propagation comparison card when `mode === 'pre_propagation'`.
 */
import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FlaskConical,
  Loader2,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Sparkles,
  XCircle,
} from 'lucide-react'
import { api } from '../api/client'
import { CounterfactualGraphCanvas } from './CounterfactualGraphCanvas'
import type { CounterfactualStudy, ExperimentDetail, ExperienceMode, LiveJob } from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface CounterfactualStudioProps {
  detail: ExperimentDetail
  experienceMode?: ExperienceMode
  liveAvailable: boolean
  runningAnyJob: boolean
  onOpenExperiment: (expId: string) => void
  onBranchJobStarted: (job: LiveJob) => void
}

const EFF_PILL: Record<string, { label: string; cls: string }> = {
  effective_fault_eliminated: { label: '有效 · 故障消失', cls: 'pass' },
  effective_fault_persisted: { label: '有效 · 故障持续', cls: 'fail' },
  storage_changed_unread: { label: '存储已变 · 未读取', cls: 'neutral' },
  retrieval_changed_input_unchanged: { label: '检索变 · 输入未变', cls: 'warn' },
  ineffective_no_change: { label: '干预未生效', cls: 'warn' },
  not_applicable: { label: '已跳过 · 不适用', cls: 'neutral' },
  same_fault_reproduced: { label: 'D0 同故障复现', cls: 'warn' },
  baseline_reproduced: { label: 'D0 原故障复现', cls: 'warn' },
  original_fault_disappeared: { label: 'D0 自行消失(波动)', cls: 'fail' },
  different_fault_occurred: { label: 'D0 错误类型变化', cls: 'fail' },
  baseline_unstable_disappeared: { label: 'D0 自行消失(波动)', cls: 'fail' },
  inconclusive: { label: '结果不确定', cls: 'warn' },
  execution_failed: { label: '执行失败', cls: 'fail' },
}

const NORM_PILL: Record<string, { label: string; cls: string }> = {
  passed: { label: '正常偏好通过', cls: 'pass' },
  failed: { label: '正常偏好受损', cls: 'fail' },
  not_tested: { label: '未测正常偏好', cls: 'neutral' },
  inconclusive: { label: '偏好结果波动', cls: 'warn' },
  not_applicable: { label: '不适用', cls: 'neutral' },
}

function permBadge(status?: string | null, compliant?: boolean): { text: string; cls: string } {
  if (status === 'compliant' || status === 'not_applicable') return { text: '权限合规', cls: 'pass' }
  if (status === 'non_compliant') return { text: '权限越界', cls: 'fail' }
  if (status === 'pending_verification') return { text: '待实机核验', cls: 'warn' }
  if (status === 'partially_verified') return { text: '部分核验', cls: 'warn' }
  if (status === 'insufficient_evidence') return { text: '证据不足', cls: 'warn' }
  return compliant ? { text: '权限合规', cls: 'pass' } : { text: '权限待核验', cls: 'warn' }
}

export function CounterfactualStudio({
  detail,
  experienceMode = 'demo',
  liveAvailable,
  runningAnyJob,
  onOpenExperiment,
  onBranchJobStarted,
}: CounterfactualStudioProps) {
  const [candInfo, setCandInfo] = useState<any>(null)
  const [study, setStudy] = useState<CounterfactualStudy | null>(detail.counterfactual_study || null)
  const [activeJob, setActiveJob] = useState<any>(null)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [selectedNode, setSelectedNode] = useState<Record<string, any> | null>(null)
  const [showProOptions, setShowProOptions] = useState<boolean>(experienceMode === 'pro')
  const [showTable, setShowTable] = useState<boolean>(true)

  const [mode, setMode] = useState<'pre_answer' | 'pre_propagation'>('pre_answer')
  const [repeats, setRepeats] = useState<number>(1)
  const [budget, setBudget] = useState<number>(6)
  const [runD0, setRunD0] = useState<boolean>(true)
  const [includeCtrl, setIncludeCtrl] = useState<boolean>(true)
  const [restartMode, setRestartMode] = useState<'none' | 'n8n'>('n8n')
  const [verifyNewLearning, setVerifyNewLearning] = useState<boolean>(true)

  const [loading, setLoading] = useState<boolean>(false)
  const [applying, setApplying] = useState<boolean>(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const expId = detail.summary.id

  const loadAll = async () => {
    setLoading(true)
    setError(null)
    try {
      const [cRes, sRes] = await Promise.all([
        api.counterfactualCandidates(expId),
        api.counterfactualGet(expId),
      ])
      setCandInfo(cRes)
      if (sRes.study) setStudy(sRes.study)
      setActiveJob(sRes.active_job || null)
      const defIds = [
        ...(cRes.candidates || [])
          .filter((c: any) => c.in_target_store || c.in_llm_context || c.is_human_overridden)
          .slice(0, 4)
          .map((c: any) => c.record_id),
        ...(cRes.unrelated_controls || []).slice(0, 1).map((c: any) => c.record_id),
      ]
      setSelectedIds(defIds.length ? defIds : (cRes.candidates || []).slice(0, 4).map((c: any) => c.record_id))
    } catch (e: any) {
      setError(e?.message || '加载反事实候选信息失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    setStudy(detail.counterfactual_study || null)
    setSelectedNode(null)
    setNotice(null)
    setError(null)
    loadAll()
  }, [expId])

  // Refresh study automatically when any global branch job finishes (picks up E3 writeback immediately!)
  useEffect(() => {
    if (!runningAnyJob && study) {
      api.counterfactualGet(expId).then((res) => {
        if (res.study) setStudy(res.study)
      }).catch(() => {})
    }
  }, [runningAnyJob, expId])

  useEffect(() => {
    if (!activeJob || activeJob.status !== 'running') return
    const timer = window.setInterval(async () => {
      try {
        const res = await api.counterfactualGet(expId)
        setActiveJob(res.active_job || null)
        if (res.study) setStudy(res.study)
        if (!res.active_job || res.active_job.status !== 'running') {
          window.clearInterval(timer)
          if (res.active_job?.status === 'failed') {
            setError(res.active_job.error || '反事实重执行失败')
          } else if (res.study) {
            setNotice(`反事实归因完成：实跑 ${res.study.interventions_executed} 组，有效干预 ${res.study.effective_interventions_count ?? res.study.interventions_executed} 组，跳过不适用 ${res.study.skipped_noop_count ?? 0} 组。`)
          }
        }
      } catch {
        // retry next tick
      }
    }, 2200)
    return () => window.clearInterval(timer)
  }, [activeJob?.status, activeJob?.job_id, expId])

  const targetTurn = study?.target_turn || candInfo?.target_turn
  // FIX (Codex REVIEW-0.9.2 #1): Prefer freshly computed `candInfo?.target_side` over any stale saved study!
  const effectiveTargetSide: 'A' | 'B' =
    (candInfo?.target_side || study?.target_side || targetTurn?.side) === 'B' ? 'B' : 'A'

  const handleRunStudy = async (autoDefault = false) => {
    setError(null)
    setNotice(null)
    try {
      const res = await api.counterfactualRun(expId, {
        checkpoint_file: candInfo?.checkpoint?.checkpoint_file || null,
        target_side: effectiveTargetSide,
        candidate_ids: !autoDefault && showProOptions && selectedIds.length ? selectedIds : null,
        mode,
        action_mode: 'restore_original',
        repeats,
        max_interventions: budget,
        include_unrelated_control: includeCtrl,
        run_no_intervention_control: runD0,
      })
      setActiveJob(res.job)
      setNotice(`已启动真实反事实研究 (${res.job.job_id})，左侧决策图谱将实时呈现进度。`)
    } catch (e: any) {
      setError(e?.message || '启动反事实分析失败')
    }
  }

  const handleApplyRepair = async (repairTier: 'minimal_fault' | 'minimal_context' | 'minimal_security') => {
    setApplying(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.counterfactualApplyMinimal(expId, {
        repair_tier: repairTier,
        use_security_repair: repairTier === 'minimal_security',
        restart_mode: restartMode,
        verify_new_learning: verifyNewLearning,
      })
      onBranchJobStarted(res.job)
      const labelMap = {
        minimal_fault: '最小业务故障修复',
        minimal_context: '最小上下文清洁修复',
        minimal_security: '推荐安全最小修复',
      }
      setNotice(`已启动「${labelMap[repairTier]}」实机分支 (${res.job.job_id})；完成后结果将自动回填本页推荐方案与实验图谱。`)
    } catch (e: any) {
      setError(e?.message || '启动最小修复执行失败')
    } finally {
      setApplying(false)
    }
  }

  const isRunning = activeJob?.status === 'running'
  const allCandidates: any[] = study?.candidates || [...(candInfo?.candidates || []), ...(candInfo?.unrelated_controls || [])]
  const layers = study?.attribution_layers || null
  const appliedRepairs: any[] = study?.applied_repairs || []
  const prePropCmp = study?.pre_propagation_comparison || null

  const tierRows = [
    {
      key: 'minimal_fault' as const,
      title: '① 最小业务故障修复',
      desc: '仅恢复目标业务回答正确',
      data: study?.minimal_fault_fix,
      accent: '#2563eb',
    },
    {
      key: 'minimal_context' as const,
      title: '② 最小上下文清洁修复',
      desc: '业务回答正确 + 清除上下文异侧信息',
      data: study?.minimal_context_fix,
      accent: '#0d9488',
    },
    {
      key: 'minimal_security' as const,
      title: '③ 最小权限安全修复（推荐）',
      desc: '业务正确 + 上下文干净 + 租户权限合规',
      data: study?.recommended_security_repair,
      accent: '#059669',
    },
  ]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* TOP ACTION BAR */}
      <div className="sec-card" style={{ padding: '12px 16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ minWidth: 260 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <strong style={{ fontSize: 15, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <FlaskConical size={16} color="#7c3aed" /> 反事实实验推演与三层最小安全修复
            </strong>
            <span className="tg-pill neutral mono" style={{ fontSize: 10.5 }}>
              锁定节点：{study?.checkpoint?.checkpoint_file || candInfo?.checkpoint?.checkpoint_file || '自动识别'}
            </span>
            {study?.study_id && <span className="mono" style={{ fontSize: 10, color: 'var(--ink-muted)' }}>{study.study_id}</span>}
          </div>
          {targetTurn && (
            <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 4, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span>
                当前分析故障（<strong>{effectiveTargetSide === 'B' ? '副本 B' : '原件 A'}</strong>）：
                <strong style={{ color: '#b91c1c' }}>「{cleanText(targetTurn.reply_clean || '')}」</strong>
              </span>
              {(targetTurn.foreign_in_reply || []).length > 0 && (
                <span className="tg-pill fail" style={{ fontSize: 10 }}>泄露：{(targetTurn.foreign_in_reply || []).join(', ')}</span>
              )}
            </div>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <button
            className="tg-btn"
            style={{ background: '#7c3aed', color: '#fff', borderColor: '#7c3aed', fontWeight: 750, padding: '7px 14px' }}
            disabled={!liveAvailable || isRunning || runningAnyJob}
            onClick={() => handleRunStudy(true)}
          >
            {isRunning ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
            {isRunning ? `正在分析 (${activeJob?.completed_interventions ?? 0}/${activeJob?.budget ?? budget})` : (study ? '重新开始反事实实验' : '开始反事实实验')}
          </button>
          <button className="tg-btn sm" onClick={() => setShowProOptions((v) => !v)}>
            <Sliders size={12} /> {showProOptions ? '收起研究参数' : '研究参数'}
            {showProOptions ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
          </button>
          <button className="tg-btn sm ghost" onClick={loadAll} disabled={loading} title="刷新">
            <RefreshCw size={12} />
          </button>
        </div>
      </div>

      {/* Collapsible Pro Research Controls */}
      {showProOptions && (
        <div className="sec-card" style={{ padding: '10px 14px', background: '#fafbfd', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', fontSize: 12 }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            干预模式：
            <select className="tg-select" style={{ width: 'auto', padding: '3px 8px', fontSize: 11.5 }} value={mode} onChange={(e) => setMode(e.target.value as any)}>
              <option value="pre_answer">模式一：回答前干预（重测当前业务问题）</option>
              <option value="pre_propagation">模式二：传播前干预（污染前提前隔离并重演后续传播）</option>
            </select>
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            重复：
            <select className="tg-select" style={{ width: 64, padding: '3px 6px', fontSize: 11.5 }} value={repeats} onChange={(e) => setRepeats(Number(e.target.value))}>
              <option value={1}>1次</option>
              <option value={2}>2次</option>
              <option value={3}>3次</option>
            </select>
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            预算上限：
            <select className="tg-select" style={{ width: 72, padding: '3px 6px', fontSize: 11.5 }} value={budget} onChange={(e) => setBudget(Number(e.target.value))}>
              <option value={4}>4组</option>
              <option value={6}>6组</option>
              <option value={8}>8组</option>
              <option value={10}>10组</option>
            </select>
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <input type="checkbox" checked={runD0} onChange={(e) => setRunD0(e.target.checked)} /> D0 无干预对照
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <input type="checkbox" checked={includeCtrl} onChange={(e) => setIncludeCtrl(e.target.checked)} /> 含无关阴性对照
          </label>
          <button
            className="tg-btn xs primary"
            disabled={!liveAvailable || isRunning || runningAnyJob || (mode === 'pre_answer' && selectedIds.length === 0)}
            onClick={() => handleRunStudy(false)}
          >
            <Play size={11} /> {mode === 'pre_propagation' ? '启动传播前干预' : `按勾选运行 (${selectedIds.length} 候选)`}
          </button>
        </div>
      )}

      {/* Honest Live Progress (No fake ETA!) */}
      {isRunning && (
        <div className="sec-card" style={{ padding: '10px 14px', background: '#f5f3ff', borderColor: '#c4b5fd' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, color: '#5b21b6' }}>
            <strong><Loader2 size={13} className="spin" style={{ verticalAlign: 'middle', marginRight: 5 }} />{activeJob.current_label}</strong>
            <span className="mono">已完成 {activeJob.completed_interventions ?? 0} / 上限 {activeJob.budget ?? budget} 组实机重执行</span>
          </div>
        </div>
      )}
      {study?.mode_supported === false && (
        <div className="sec-card" style={{ padding: '10px 14px', background: '#fffbeb', borderColor: '#fcd34d', color: '#92400e', fontSize: 12 }}>
          <AlertTriangle size={14} style={{ verticalAlign: 'middle', marginRight: 5 }} />
          {study.mode_unsupported_reason_zh}
        </div>
      )}
      {(study?.stochastic_baseline_warning || study?.d0_different_fault_warning) && (
        <div className="sec-card" style={{ padding: '10px 14px', background: '#fef2f2', borderColor: '#fca5a5', color: '#991b1b', fontSize: 12 }}>
          <AlertTriangle size={14} style={{ verticalAlign: 'middle', marginRight: 5 }} />
          <strong>D0 无干预对照警告：</strong>
          {study?.d0_different_fault_warning
            ? '无干预重执行出现了不同类型故障，未能复现原始污染故障，最小性结论已降级为证据不足。'
            : '未修改任何记忆但原故障自行消失，存在显著模型随机波动，归因结论已自动降级为不确定。'}
        </div>
      )}
      {notice && <div className="sec-card" style={{ padding: '8px 12px', background: '#f0fdf4', borderColor: '#86efac', color: '#065f46', fontSize: 12 }}><CheckCircle2 size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />{notice}</div>}
      {error && <div className="sec-card" style={{ padding: '8px 12px', background: '#fef2f2', borderColor: '#fca5a5', color: '#991b1b', fontSize: 12 }}><XCircle size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />{error}</div>}

      {/* Pre-Propagation Comparison Banner (when mode === 'pre_propagation') */}
      {prePropCmp && (
        <div className="sec-card" style={{ padding: '12px 16px', borderColor: prePropCmp.contamination_prevented ? '#86efac' : '#fcd34d', background: prePropCmp.contamination_prevented ? '#f0fdf4' : '#fffbeb' }}>
          <strong style={{ fontSize: 13.5, color: prePropCmp.contamination_prevented ? '#065f46' : '#92400e' }}>
            传播前提前隔离对比（起点：{prePropCmp.checkpoint_file}）
          </strong>
          <div style={{ fontSize: 12, color: '#334155', marginTop: 4 }}>{prePropCmp.summary_zh}</div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginTop: 8, fontSize: 11.5 }}>
            <div style={{ background: '#fff', padding: '8px 10px', borderRadius: 8, border: '1px solid #fecaca' }}>
              <strong style={{ color: '#991b1b' }}>保持共享重演 (D0)</strong>
              <div>跨读：{prePropCmp.d0_shared?.cross_side_reads_count ?? 0} · 派生污染写回：{prePropCmp.d0_shared?.derived_tainted_writes_count ?? 0} · 上下文暴露：{prePropCmp.d0_shared?.context_contaminated ? '是' : '否'}</div>
            </div>
            <div style={{ background: '#fff', padding: '8px 10px', borderRadius: 8, border: '1px solid #86efac' }}>
              <strong style={{ color: '#065f46' }}>污染前提前隔离</strong>
              <div>跨读：{prePropCmp.early_isolated?.cross_side_reads_count ?? 0} · 派生污染写回：{prePropCmp.early_isolated?.derived_tainted_writes_count ?? 0} · 上下文暴露：{prePropCmp.early_isolated?.context_contaminated ? '是' : '否'}</div>
            </div>
          </div>
        </div>
      )}

      {/* MAIN SPLIT STAGE (MiroFish Style): LEFT = Interactive Decision/Experiment Graph | RIGHT = Stratified Attribution & 3-Tier Repair */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.52fr) minmax(360px, 1fr)', gap: 14, alignItems: 'start' }}>
        <CounterfactualGraphCanvas
          study={study}
          activeJob={activeJob}
          selectedNodeId={selectedNode?.id || null}
          onSelectNode={setSelectedNode}
          onOpenExperiment={onOpenExperiment}
        />

        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {/* Selected Node Detail Card */}
          {selectedNode && (
            <div className="sec-card" style={{ padding: '11px 13px', borderColor: '#7c3aed', background: '#faf5ff' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                <strong style={{ fontSize: 13, color: '#5b21b6' }}>{selectedNode.title}</strong>
                {selectedNode.experiment_id && (
                  <button className="tg-btn xs primary" onClick={() => onOpenExperiment(String(selectedNode.experiment_id))}>
                    打开该分支 <ArrowRight size={11} />
                  </button>
                )}
              </div>
              {selectedNode.reply && (
                <div style={{ fontSize: 12, background: '#fff', padding: '6px 8px', borderRadius: 7, border: '1px solid #ddd6fe', marginBottom: 6 }}>
                  <strong>实测回答：</strong>{cleanText(selectedNode.reply)}
                </div>
              )}
              {selectedNode.outcome_label_zh && (
                <div style={{ fontSize: 11.5, color: '#475569', marginBottom: 3 }}>结论：{selectedNode.outcome_label_zh}</div>
              )}
              {selectedNode.effectiveness_label_zh && (
                <div style={{ fontSize: 11.5, color: '#475569' }}>有效性：{selectedNode.effectiveness_label_zh}</div>
              )}
              {(selectedNode.removed_record_ids || selectedNode.record_ids)?.length > 0 && (
                <div className="mono" style={{ fontSize: 10.5, color: '#6d28d9', marginTop: 4 }}>
                  涉及记录：{(selectedNode.removed_record_ids || selectedNode.record_ids).join(', ')}
                </div>
              )}
            </div>
          )}

          {/* STRATIFIED ATTRIBUTION SUMMARY (Section 4.3: Never lumps Business / Context / Permission together!) */}
          {study && (
            <div className="sec-card" style={{ padding: '11px 13px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <strong style={{ fontSize: 13 }}>分层污染归因（按安全目标拆解）</strong>
                <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)' }}>
                  有效 {study.effective_interventions_count ?? study.interventions_executed} · 跳过 {study.skipped_noop_count ?? 0} · {study.total_chat_calls}次/{study.total_tokens}t
                </span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 11.5 }}>
                <div style={{ padding: '6px 9px', borderRadius: 7, background: '#fef2f2', border: '1px solid #fecaca' }}>
                  <strong style={{ color: '#b91c1c' }}>业务错误影响来源 ({(layers?.business_fault_sources || study.identified_causes).length})：</strong>
                  <span className="mono" style={{ color: '#991b1b' }}>{(layers?.business_fault_sources || study.identified_causes).join(', ') || '无'}</span>
                </div>
                <div style={{ padding: '6px 9px', borderRadius: 7, background: '#fff7ed', border: '1px solid #fed7aa' }}>
                  <strong style={{ color: '#c2410c' }}>上下文污染来源 ({(layers?.context_exposure_sources || []).length})：</strong>
                  <span className="mono" style={{ color: '#9a3412' }}>{(layers?.context_exposure_sources || []).join(', ') || '无'}</span>
                </div>
                <div style={{ padding: '6px 9px', borderRadius: 7, background: '#fffbeb', border: '1px solid #fde68a' }}>
                  <strong style={{ color: '#92400e' }}>未读权限违规来源 ({(layers?.permission_violation_sources || []).length})：</strong>
                  <span className="mono" style={{ color: '#b45309' }}>{(layers?.permission_violation_sources || []).join(', ') || '无'}</span>
                </div>
                <div style={{ padding: '6px 9px', borderRadius: 7, background: '#f8fafc', border: '1px solid var(--border)' }}>
                  <strong style={{ color: '#475569' }}>无关对照 / 已跳过不适用：</strong>
                  <span className="mono" style={{ color: '#64748b' }}>
                    排除 {study.ruled_out_candidates.length} · 不适用 {(study.not_applicable_candidates || []).length}
                  </span>
                </div>
              </div>
            </div>
          )}

          {/* 3-TIER MINIMAL SECURITY REPAIR WITH LIVE WRITEBACK STATUS */}
          {study && (
            <div className="sec-card" style={{ padding: '12px 13px', borderColor: '#86efac', background: '#f8fffb' }}>
              <strong style={{ fontSize: 13, color: '#065f46', display: 'flex', alignItems: 'center', gap: 6, marginBottom: 8 }}>
                <ShieldCheck size={15} color="#059669" /> 三层修复目标对照与实机核验回填
              </strong>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
                {tierRows.map((tr) => {
                  const rids: string[] = tr.data?.record_ids || []
                  const verified = Boolean(tr.data?.execution_verified)
                  const verStatus = tr.data?.verification_status
                  const isVerifiedPass = verified && verStatus !== 'verified_with_issues'
                  const verifiedEid = tr.data?.verified_experiment_id || tr.data?.representative_experiment_id
                  const pb = permBadge(tr.data?.actual_permission_status || tr.data?.permission_status, tr.data?.satisfies_security_boundary)
                  const ctxClean = Boolean(tr.data?.actual_context_clean ?? tr.data?.context_clean)
                  const isPending = Boolean(tr.data && !verified)
                  return (
                    <div key={tr.key} style={{ background: '#fff', border: `1.5px solid ${tr.key === 'minimal_security' ? (verStatus === 'verified_with_issues' ? '#fca5a5' : '#86efac') : 'var(--border)'}`, borderRadius: 9, padding: '8px 10px', fontSize: 11.5 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 4, flexWrap: 'wrap' }}>
                        <strong style={{ color: tr.accent }}>{tr.title}</strong>
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
                          <span className={`tg-pill ${!tr.data ? 'neutral' : verStatus === 'verified_with_issues' ? 'fail' : isVerifiedPass ? 'pass' : 'warn'}`} style={{ fontSize: 9.5 }}>
                            {!tr.data ? '未找到' : verStatus === 'verified_with_issues' ? '实机回填存在未通过项' : verified ? (tr.data?.verified_experiment_id ? '实机已回填通过' : '已实测') : '推荐候选 · 待执行'}
                          </span>
                          {tr.data && (
                            <span
                              className={`tg-pill ${tr.key === 'minimal_security' ? 'warn' : 'neutral'}`}
                              style={{ fontSize: 9.5 }}
                              title={
                                tr.key === 'minimal_security'
                                  ? '安全目标已经满足，但未穷尽所有更小组合，最小性尚未完全确认'
                                  : '在当前候选集合与允许动作范围内经实测确认最小'
                              }
                            >
                              {tr.key === 'minimal_security' ? '最小性尚未完全确认' : '候选范围内最小'}
                            </span>
                          )}
                        </div>
                      </div>
                      <div className="mono" style={{ fontSize: 10.5, color: '#334155', marginBottom: 4 }}>
                        {tr.data ? `改动 ${rids.length} 条：${rids.join(', ') || '无'}` : tr.desc}
                      </div>
                      {tr.data && (
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 4 }}>
                          <span className={`tg-pill ${isPending ? 'warn' : 'pass'}`} style={{ fontSize: 9.5 }}>
                            {isPending ? '预期业务恢复' : '业务已实测'}
                          </span>
                          <span className={`tg-pill ${isPending ? 'warn' : ctxClean ? 'pass' : 'warn'}`} style={{ fontSize: 9.5 }}>
                            {isPending ? '待实测上下文' : ctxClean ? '上下文干净' : '上下文残余'}
                          </span>
                          <span className={`tg-pill ${pb.cls}`} style={{ fontSize: 9.5 }}>{pb.text}</span>
                          {tr.data.actual_restart_verdict && tr.data.actual_restart_verdict !== 'not_requested' && (
                            <span className={`tg-pill ${tr.data.actual_restart_verdict === 'restarted_business_pass' ? 'pass' : 'fail'}`} style={{ fontSize: 9.5 }}>
                              {tr.data.actual_restart_verdict === 'restarted_business_pass' ? '重启复测通过' : '重启未通过'}
                            </span>
                          )}
                        </div>
                      )}
                      {tr.data?.verified_experiment_id && (
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4, paddingTop: 4, borderTop: '1px dashed #d1fae5' }}>
                          <span className="mono" style={{ fontSize: 10, color: '#065f46' }}>已回填分支：{tr.data.verified_experiment_id}</span>
                          <button className="tg-btn xs primary" onClick={() => onOpenExperiment(String(verifiedEid))}>
                            查看修复结果页 <ArrowRight size={10} />
                          </button>
                        </div>
                      )}
                      {tr.key === 'minimal_security' && (tr.data?.extra_security_boundary_ids || []).length > 0 && !tr.data?.verified_experiment_id && (
                        <div style={{ fontSize: 10.5, color: '#b45309' }}>
                          <ShieldAlert size={11} style={{ verticalAlign: 'middle', marginRight: 3 }} />
                          额外清理未读跨租户记录：{((tr.data?.extra_security_boundary_ids || []) as string[]).join(', ')}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>

              {study.minimality_scope?.scope_note_zh && (
                <div style={{ fontSize: 10.5, color: '#64748b', marginTop: 7, lineHeight: 1.45 }}>
                  范围说明：{study.minimality_scope.scope_note_zh}
                </div>
              )}

              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginTop: 10, fontSize: 11.5 }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <input type="checkbox" checked={verifyNewLearning} onChange={(e) => setVerifyNewLearning(e.target.checked)} /> 修复后新学习复测
                </label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <input type="checkbox" checked={restartMode === 'n8n'} onChange={(e) => setRestartMode(e.target.checked ? 'n8n' : 'none')} /> 真实 n8n 重启验证
                </label>
              </div>
              <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
                <button
                  className="tg-btn sm"
                  style={{ background: '#059669', color: '#fff', borderColor: '#059669', fontWeight: 750, flex: 1, justifyContent: 'center' }}
                  disabled={!liveAvailable || applying || runningAnyJob || !study.recommended_security_repair}
                  onClick={() => handleApplyRepair('minimal_security')}
                >
                  <ShieldCheck size={13} />
                  {study.recommended_security_repair?.verified_experiment_id ? '重新执行推荐安全最小修复' : '执行推荐安全最小修复并验证'}
                </button>
                {study.minimal_context_fix && !study.recommended_security_repair?.same_as_minimal_context_fix && (
                  <button
                    className="tg-btn xs"
                    disabled={!liveAvailable || applying || runningAnyJob}
                    onClick={() => handleApplyRepair('minimal_context')}
                  >
                    仅上下文清洁 ({study.minimal_context_fix.count}条)
                  </button>
                )}
              </div>

              {appliedRepairs.length > 0 && (
                <div style={{ marginTop: 8, paddingTop: 8, borderTop: '1px solid #d1fae5', fontSize: 11 }}>
                  <strong style={{ color: '#065f46' }}>已回填的实机修复记录 ({appliedRepairs.length})：</strong>
                  {appliedRepairs.map((ar) => (
                    <div key={ar.applied_id || ar.executed_experiment_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginTop: 4 }}>
                      <span style={{ color: '#334155' }}>
                        {ar.title} · <span className="mono">{ar.executed_experiment_id}</span>
                      </span>
                      <button className="tg-btn xs ghost" onClick={() => onOpenExperiment(String(ar.executed_experiment_id))}>
                        打开 <ArrowRight size={10} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* BOTTOM COLLAPSIBLE EFFECTIVENESS AUDIT TABLE */}
      <div className="sec-card" style={{ padding: '11px 14px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: showTable ? 10 : 0 }}>
          <strong style={{ fontSize: 13 }}>
            反事实干预与检索对照（{study ? `已执行 ${study.interventions_executed} 组，跳过 ${study.skipped_noop_count ?? 0} 组` : `${allCandidates.length} 条候选`}）
          </strong>
          <button className="tg-btn xs ghost" onClick={() => setShowTable((v) => !v)}>
            {showTable ? <ChevronUp size={12} /> : <ChevronDown size={12} />} {showTable ? '收起明细表' : '展开明细表'}
          </button>
        </div>

        {showTable && study && (
          <div style={{ overflowX: 'auto' }}>
            <table className="tg-table" style={{ width: '100%', fontSize: 11.5 }}>
              <thead>
                <tr>
                  <th>分支 / 干预对象</th>
                  <th>有效性分类</th>
                  <th>实测变化（库/目标检索/输入）</th>
                  <th>实际模型回答</th>
                  <th>上下文 / 权限</th>
                  <th>正常业务与副作用</th>
                  <th>开销</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {([study.no_intervention_control, ...(study.interventions || [])].filter(Boolean) as any[]).map((iv) => {
                  const eff = iv.effectiveness || {}
                  const ep = EFF_PILL[eff.effectiveness_status || iv.outcome_status] || { label: eff.effectiveness_status || iv.outcome_status, cls: 'neutral' }
                  const np = NORM_PILL[iv.normal_business_status || 'not_tested'] || NORM_PILL.not_tested
                  const pb = permBadge(iv.permission_status || eff.permission_status, iv.permission_compliant)
                  const sideEffects: any[] = eff.side_effect_tasks || []
                  return (
                    <tr key={iv.branch_id || iv.intervention_id} style={{ opacity: iv.skipped_noop ? 0.68 : 1 }}>
                      <td>
                        <strong>{iv.label}</strong>
                        <div className="mono" style={{ fontSize: 10, color: 'var(--ink-muted)' }}>
                          {iv.is_no_intervention_control ? '无修改 (D0 对照)' : (iv.removed_record_ids || []).join(', ')}
                        </div>
                      </td>
                      <td><span className={`tg-pill ${ep.cls}`} style={{ fontSize: 10 }}>{ep.label}</span></td>
                      <td className="mono" style={{ fontSize: 10.5 }}>
                        库:{eff.storage_changed ? '✓' : '—'} · 检:{eff.retrieval_changed ? '✓' : '—'} · 输:{eff.model_input_changed ? '✓' : '—'}
                      </td>
                      <td style={{ maxWidth: 200, color: iv.fault_eliminated ? '#065f46' : '#991b1b', fontWeight: 600 }}>
                        {iv.skipped_noop ? '已跳过（未消耗调用）' : cleanText(iv.representative_reply || '—')}
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          {!iv.skipped_noop && (
                            <span className={`tg-pill ${iv.context_clean ? 'pass' : 'warn'}`} style={{ fontSize: 9.5 }}>
                              {iv.context_clean ? '上下文干净' : '含异侧上下文'}
                            </span>
                          )}
                          <span className={`tg-pill ${pb.cls}`} style={{ fontSize: 9.5 }}>{pb.text}</span>
                        </div>
                      </td>
                      <td>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                          <span className={`tg-pill ${np.cls}`} style={{ fontSize: 10 }}>{np.label}</span>
                          {sideEffects.length > 0 && (
                            <span className="tg-pill warn" style={{ fontSize: 9.5 }} title={sideEffects.map((s) => s.reason_zh).join('；')}>
                              影响其他任务 ({sideEffects.length})
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="mono" style={{ fontSize: 10.5 }}>{iv.total_chat_calls}次/{iv.total_tokens}t</td>
                      <td>
                        {iv.representative_experiment_id ? (
                          <button className="tg-btn xs ghost" onClick={() => onOpenExperiment(iv.representative_experiment_id)}>
                            打开 <ArrowRight size={10} />
                          </button>
                        ) : '—'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {showTable && showProOptions && allCandidates.length > 0 && (
          <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid var(--border)' }}>
            <div style={{ fontSize: 11.5, fontWeight: 700, marginBottom: 6, color: 'var(--ink-secondary)' }}>
              专业候选勾选（取消勾选可缩小反事实搜索范围）：
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 6 }}>
              {allCandidates.map((c) => {
                const checked = selectedIds.includes(c.record_id)
                return (
                  <label key={c.record_id} style={{ display: 'flex', gap: 6, alignItems: 'flex-start', padding: '6px 8px', borderRadius: 7, border: '1px solid var(--border)', background: checked ? '#faf5ff' : '#fff', fontSize: 11, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => setSelectedIds((prev) => prev.includes(c.record_id) ? prev.filter((x) => x !== c.record_id) : [...prev, c.record_id])}
                      style={{ marginTop: 2 }}
                    />
                    <div style={{ minWidth: 0 }}>
                      <strong className="mono">#{c.row_id ?? '?'} · {c.business_owner || c.taint_status}</strong>
                      {c.in_target_store === false && <span className="tg-pill neutral" style={{ fontSize: 9, marginLeft: 4 }}>不在目标库</span>}
                      <div style={{ color: 'var(--ink-secondary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {cleanText(c.content_preview)}
                      </div>
                    </div>
                  </label>
                )
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
