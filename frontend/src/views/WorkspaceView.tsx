import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ArrowLeft,
  Columns,
  Download,
  FlaskConical,
  GitBranch,
  Maximize2,
  Radio,
  ShieldCheck,
  Sliders,
} from 'lucide-react'
import { api } from '../api/client'
import { BranchCompareStudio } from '../components/BranchCompareStudio'
import { BrandLogo } from '../components/BrandLogo'
import { CounterfactualStudio } from '../components/CounterfactualStudio'
import { RepairResultView } from '../components/RepairResultView'
import { Step5Verification } from '../components/Step5Verification'
import { TelemetryDrawer, type TelemetryEntry } from '../components/TelemetryDrawer'
import { UnifiedWorkbench, type WorkbenchLayoutMode } from '../components/UnifiedWorkbench'
import { WorkflowExportStudio } from '../components/WorkflowExportStudio'
import type {
  ExperimentDetail,
  ExperienceMode,
  LiveJob,
  VerificationStatus,
} from '../types/forkmanta'
import { businessPillMeta, cleanText, restartPillMeta, safetyPillMeta } from '../utils/format'

type TopSection = 'studio' | 'result' | 'counterfactual' | 'branches' | 'export' | 'verify'

interface WorkspaceViewProps {
  experimentId: string
  experienceMode: ExperienceMode
  onExperienceModeChange: (m: ExperienceMode) => void
  liveAvailable: boolean
  allJobs: LiveJob[]
  onOpenTaskTray: () => void
  onOpenSandbox: (tab: '8238' | '5508' | 'suite') => void
  onOpenImportStudio?: () => void
  onOpenLiveJob: (jobId: string) => void
  onOpenExperiment: (expId: string) => void
  onBranchJobStarted: (job: LiveJob) => void
  onBackHome: () => void
}

function verPillCls(s?: VerificationStatus) {
  if (s === 'PASS') return 'pass'
  if (s === 'FAIL') return 'fail'
  if (s === 'INSUFFICIENT_EVIDENCE') return 'warn'
  return 'neutral'
}

function experimentIdentityBadge(detail: ExperimentDetail): { label: string; cls: string; tip: string } {
  const id = String(detail.summary.id || '')
  const sb = detail.sandbox_summary || {}
  if (id.includes('reimport') || sb.is_reimport_verification || sb.already_repaired_pair) {
    return { label: '导出重导件', cls: 'pass', tip: '在全新隔离沙盘直接导入导出后的 workflow.repaired.json 实测' }
  }
  const parentId = String(sb.parent_experiment_id || '')
  const isRealBranch =
    detail.summary.reality_mode === 'executed_branch' ||
    Boolean(sb.branch_id) ||
    sb.fork_step_index != null ||
    (Boolean(parentId) && !parentId.startsWith('imp-'))
  if (isRealBranch) {
    return { label: '反事实分支', cls: 'brand', tip: '从父实验历史检查点继承状态并应用修复策略的反事实分支' }
  }
  if (detail.summary.reality_mode === 'static_analysis') {
    return { label: '静态分析件', cls: 'neutral', tip: '基于原始工作流 JSON 的静态拓扑与依赖分析' }
  }
  return { label: '原件基线', cls: 'agent-a', tip: '原始工作流与副本在隔离沙盘中的基线实测' }
}

export function WorkspaceView({
  experimentId,
  experienceMode,
  onExperienceModeChange,
  liveAvailable,
  allJobs,
  onOpenTaskTray,
  onOpenLiveJob,
  onOpenExperiment,
  onBranchJobStarted,
  onBackHome,
}: WorkspaceViewProps) {
  const [detail, setDetail] = useState<ExperimentDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const [section, setSection] = useState<TopSection>('studio')
  const [layoutMode, setLayoutMode] = useState<WorkbenchLayoutMode>('split')
  const [logs, setLogs] = useState<TelemetryEntry[]>([])

  const pushLog = useCallback((level: TelemetryEntry['level'], text: string) => {
    const t = new Date().toTimeString().slice(0, 8)
    setLogs((prev) => [...prev.slice(-80), { time: t, level, text }])
  }, [])

  const loadDetail = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await api.experiment(experimentId)
      setDetail(data)
      const hasRecurrence = Boolean(data.recurrence_attribution?.recurrence_detected)
      const hasPhys = Boolean(data.physical_recovery_verification && (data.physical_recovery_verification.planned_total || 0) > 0)
      const isRecoveryStrat = data.sandbox_summary?.strategy_id === 'post_pollution_selective_recovery' || data.sandbox_summary?.strategy_id === 'isolate_clear_history'
      const isBranch = Boolean(data.sandbox_summary?.branch_id || data.sandbox_summary?.fork_step_index != null)
      const isCleanRepairDone = isBranch && (hasPhys || isRecoveryStrat) && !hasRecurrence && data.unified_verdict?.safety_verdict === 'verified_isolated'
      if (isCleanRepairDone) {
        setSection('result')
        setLayoutMode('split')
      } else {
        setSection('studio')
        setLayoutMode(hasRecurrence ? 'recovery_focus' : 'split')
      }
      setLogs([
        {
          time: new Date().toTimeString().slice(0, 8),
          level: 'ok',
          text: `已加载实验 ${data.summary.id} (${data.summary.reality_mode}, 安全=${data.unified_verdict?.safety_verdict || data.verification.overall_status})`,
        },
      ])
    } catch (e: any) {
      setError(e?.message || '加载实验失败')
    } finally {
      setLoading(false)
    }
  }, [experimentId])

  useEffect(() => {
    loadDetail()
  }, [loadDetail])

  // Refresh detail automatically when child branches finish
  const ownCompletedBranches = useMemo(
    () =>
      allJobs.filter(
        (j) => j.parent_experiment_id === experimentId && (j.status === 'completed' || j.status === 'failed'),
      ).length,
    [allJobs, experimentId],
  )
  useEffect(() => {
    if (ownCompletedBranches > 0 && detail) {
      api.experiment(experimentId).then(setDetail).catch(() => {})
    }
  }, [ownCompletedBranches, experimentId])

  const handleCreateDraft = async (payload: {
    title: string
    strategy_id: string
    source_step_index?: number | null
    note: string
  }) => {
    const res = await api.createBranchDraft(experimentId, payload)
    setDetail((prev) => (prev ? { ...prev, branches: res.branches } : prev))
    pushLog('ok', `已保存静态推演草稿: ${res.branch.title}`)
  }

  const handleExecuteBranch = async (payload: {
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
  }) => {
    const targetExp = payload.target_parent_experiment_id || experimentId
    const res = await api.executeBranch(targetExp, {
      title: payload.title,
      strategy_id: payload.strategy_id,
      source_step_index: payload.source_step_index,
      checkpoint_file: payload.checkpoint_file,
      branch_execution_mode: payload.branch_execution_mode,
      parent_branch_id: payload.parent_branch_id,
      note: payload.note,
      restart_mode: payload.restart_mode,
      human_overrides: payload.human_overrides,
      verify_new_learning: payload.verify_new_learning,
    })
    if (targetExp === experimentId) {
      setDetail((prev) => (prev ? { ...prev, branches: res.branches } : prev))
    }
    pushLog('ok', `已启动真实反事实分支执行: ${res.branch.title} (${res.job.job_id})`)
    onBranchJobStarted(res.job)
    return res.job
  }

  const runningCount = allJobs.filter((j) => j.status === 'running' || j.status === 'paused').length

  if (loading) {
    return (
      <div className="studio-shell" style={{ alignItems: 'center', justifyContent: 'center' }}>
        <div className="mono" style={{ color: 'var(--ink-muted)' }}>
          正在加载 ForkManta v1.0.0 动态传播图谱、反事实决策图与安全修复工作台…
        </div>
      </div>
    )
  }

  if (error || !detail) {
    return (
      <div className="studio-shell" style={{ alignItems: 'center', justifyContent: 'center', gap: 12 }}>
        <div style={{ color: 'var(--danger)', fontWeight: 600 }}>{error || '实验未找到'}</div>
        <button className="tg-btn primary" onClick={onBackHome}>返回首页</button>
      </div>
    )
  }

  const uv = detail.unified_verdict
  const safetyMeta = safetyPillMeta(uv?.safety_verdict)
  const idBadge = experimentIdentityBadge(detail)
  const defaultStepIdx = Math.max(0, (detail.checkpoints?.length || 1) - 1)
  const hasRepairResult = Boolean(
    detail.physical_recovery_verification ||
      detail.sandbox_summary?.strategy_id === 'post_pollution_selective_recovery' ||
      detail.sandbox_summary?.strategy_id === 'isolate_clear_history' ||
      detail.sandbox_summary?.branch_id,
  )

  // Guided 6-Stage Contextual Progress & Recommended Primary Action (RC2: never asks to re-search causes after repair passed!)
  const guidedStage = (() => {
    const sv = uv?.safety_verdict
    const hasRec = Boolean(detail.recurrence_attribution?.recurrence_detected)
    const cfStudy = detail.counterfactual_study
    const hasCf = Boolean(cfStudy)
    const verifiedApplied = (cfStudy?.applied_repairs || []).find(
      (r: any) => r?.verification_status === 'verified_passed' && r?.executed_experiment_id,
    )
    const isVerifiedClean =
      sv === 'verified_isolated' &&
      uv?.business_verdict === 'business_ok' &&
      (detail.permission_audit?.permission_status === 'compliant' || detail.permission_audit?.permission_status === 'not_applicable')
    if (detail.summary.reality_mode === 'static_analysis') {
      return { idx: 0, ctaLabel: '发现共享资源 · 去核验', onCta: () => setSection('studio') }
    }
    if (detail.reimport_verification?.passed) {
      return { idx: 5, ctaLabel: '查看最终交付与重导报告', onCta: () => setSection('export') }
    }
    if (isVerifiedClean) {
      return section === 'result'
        ? { idx: 4, ctaLabel: '导出修复成果', onCta: () => setSection('export') }
        : { idx: 4, ctaLabel: '查看修复结果页', onCta: () => setSection('result') }
    }
    if (verifiedApplied) {
      return {
        idx: 4,
        ctaLabel: '查看已验证修复结果页',
        onCta: () => onOpenExperiment(String(verifiedApplied.executed_experiment_id)),
      }
    }
    if (hasCf) {
      return { idx: 3, ctaLabel: '进入反事实分析', onCta: () => setSection('counterfactual') }
    }
    if (hasRec || (idBadge.label === '反事实分支' && (sv === 'output_leaked' || sv === 'context_contaminated'))) {
      return { idx: 3, ctaLabel: '进入反事实分析', onCta: () => setSection('counterfactual') }
    }
    if (sv === 'output_leaked' || sv === 'context_contaminated' || sv === 'hijacked') {
      return { idx: 2, ctaLabel: '尝试选择性恢复 / 改派实验', onCta: () => { setSection('studio'); setLayoutMode('recovery_focus') } }
    }
    return { idx: 1, ctaLabel: '查看传播与来源', onCta: () => { setSection('studio'); setLayoutMode('split') } }
  })()

  return (
    <div className="studio-shell">
      {/* Crisp Unified 56px Topbar — Strictly 0px overflow across 1366 / 1440 / 1920 */}
      <header className="app-topbar" style={{ padding: '0 10px', gap: 6, overflow: 'hidden' }}>
        <div className="topbar-left" style={{ gap: 6, flexShrink: 0 }}>
          <button className="tg-btn sm" style={{ padding: '4px 7px', fontSize: 11.5 }} onClick={onBackHome}>
            <ArrowLeft size={12} /> 首页
          </button>
          <BrandLogo size={18} onClick={onBackHome} />
          <span className="topbar-wide-only" style={{ color: 'var(--border-strong)' }}>|</span>
          <span className={`tg-pill ${idBadge.cls} topbar-wide-only`} title={idBadge.tip} style={{ fontSize: 10, padding: '2px 6px', flexShrink: 0 }}>
            {idBadge.label}
          </span>
          <strong
            className="topbar-wide-only"
            style={{ fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 140 }}
            title={cleanText(detail.summary.title)}
          >
            {cleanText(detail.summary.title)}
          </strong>
        </div>

        {/* Center: Continuous Layout Switcher */}
        <div className="topbar-center" style={{ gap: 4, flexShrink: 0 }}>
          <div className="seg-control" style={{ padding: 2, background: '#f1f5f9', border: '1px solid var(--border-strong)' }}>
            {hasRepairResult && (
              <button
                className={`seg-btn ${section === 'result' ? 'active' : ''}`}
                style={{ padding: '4px 7px', fontSize: 11, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 3 }}
                onClick={() => setSection('result')}
              >
                <ShieldCheck size={11} color={section === 'result' ? '#059669' : undefined} /> 修复结果
              </button>
            )}
            <button
              className={`seg-btn ${section === 'studio' && layoutMode === 'split' ? 'active' : ''}`}
              style={{ padding: '4px 7px', fontSize: 11, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 3 }}
              onClick={() => { setSection('studio'); setLayoutMode('split') }}
            >
              <Columns size={11} /> 双栏推演
            </button>
            <button
              className={`seg-btn ${section === 'studio' && layoutMode === 'fullscreen' ? 'active' : ''}`}
              style={{ padding: '4px 7px', fontSize: 11, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 3 }}
              onClick={() => { setSection('studio'); setLayoutMode('fullscreen') }}
            >
              <Maximize2 size={11} /> 全屏画布
            </button>
            <button
              className={`seg-btn ${section === 'studio' && layoutMode === 'recovery_focus' ? 'active' : ''}`}
              style={{ padding: '4px 7px', fontSize: 11, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 3 }}
              onClick={() => { setSection('studio'); setLayoutMode('recovery_focus') }}
            >
              <Sliders size={11} /> 交互修复板
            </button>
            <button
              className={`seg-btn ${section === 'counterfactual' ? 'active' : ''}`}
              style={{ padding: '4px 7px', fontSize: 11, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 3 }}
              onClick={() => setSection('counterfactual')}
            >
              <FlaskConical size={11} /> 反事实分析
            </button>
          </div>
        </div>

        {/* Right: Secondary Views + Mode Toggle + Global Status (compact for 1366/1440 zero-overflow!) */}
        <div className="topbar-right" style={{ gap: 4, flexShrink: 0 }}>
          <button className={`tg-btn xs ${section === 'branches' ? 'primary' : ''}`} style={{ padding: '4px 6px', fontSize: 11 }} onClick={() => setSection('branches')}>
            <GitBranch size={11} /> 四分支对比{detail.branches.length > 0 ? `(${detail.branches.length})` : ''}
          </button>
          <button className={`tg-btn xs ${section === 'export' ? 'primary' : ''}`} style={{ padding: '4px 6px', fontSize: 11 }} onClick={() => setSection('export')}>
            <Download size={11} /> 导出{detail.reimport_verification?.passed ? ' ✓' : ''}
          </button>
          <button className={`tg-btn xs ${section === 'verify' ? 'primary' : ''}`} style={{ padding: '4px 6px', fontSize: 11 }} onClick={() => setSection('verify')} title="查看四维独立核验详情">
            <ShieldCheck size={11} /> 核验
            <span className={`tg-pill ${verPillCls(detail.verification.overall_status)} mono topbar-mid-hide`} style={{ padding: '0 4px', fontSize: 9.5 }}>
              {detail.verification.overall_status === 'INSUFFICIENT_EVIDENCE' ? '待补证' : detail.verification.overall_status}
            </span>
          </button>

          <div className="seg-control topbar-mid-hide" style={{ padding: 2 }}>
            <button className={`seg-btn ${experienceMode === 'demo' ? 'active' : ''}`} style={{ padding: '2px 5px', fontSize: 10.5 }} onClick={() => onExperienceModeChange('demo')}>演示</button>
            <button className={`seg-btn ${experienceMode === 'pro' ? 'active' : ''}`} style={{ padding: '2px 5px', fontSize: 10.5 }} onClick={() => onExperienceModeChange('pro')}>专业</button>
          </div>

          <button className="tg-btn xs" style={{ padding: '4px 6px', fontSize: 11 }} onClick={onOpenTaskTray}>
            <Radio size={11} color={runningCount > 0 ? '#e04f16' : '#64748b'} />
            {runningCount > 0 ? `活跃(${runningCount})` : `任务(${allJobs.length})`}
          </button>

          {uv && <span className={`tg-pill ${safetyMeta.cls} topbar-mid-hide`} style={{ fontSize: 10, padding: '2px 6px' }}>{safetyMeta.label}</span>}
          {uv?.business_verdict && (
            <span className={`tg-pill ${businessPillMeta(uv.business_verdict).cls} topbar-wide-only`} style={{ fontSize: 10, padding: '2px 6px' }}>
              {(uv as any).business_label_zh || businessPillMeta(uv.business_verdict).label}
            </span>
          )}
          {uv?.restart_verdict && uv.restart_verdict !== 'not_requested' && (
            <span className={`tg-pill ${restartPillMeta(uv.restart_verdict).cls} topbar-wide-only`} style={{ fontSize: 10, padding: '2px 6px' }}>
              {restartPillMeta(uv.restart_verdict).label}
            </span>
          )}
        </div>
      </header>

      {/* Compact 6-Stage Contextual Guidance Bar (34px) */}
      <div
        style={{
          height: 34,
          padding: '0 14px',
          background: '#fafbfd',
          borderBottom: '1px solid var(--border)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          flexShrink: 0,
          overflow: 'hidden',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--ink-muted)', overflow: 'hidden' }}>
          {['01 导入工作流', '02 验证干扰', '03 追踪来源', '04 反事实分析', '05 执行修复', '06 验证与导出'].map((lbl, i) => (
            <span
              key={lbl}
              style={{
                padding: '2px 7px',
                borderRadius: 99,
                fontWeight: i === guidedStage.idx ? 750 : 500,
                background: i === guidedStage.idx ? '#eff6ff' : 'transparent',
                color: i === guidedStage.idx ? '#1d4ed8' : i < guidedStage.idx ? '#059669' : '#64748b',
                whiteSpace: 'nowrap',
              }}
            >
              {lbl}
            </span>
          ))}
        </div>
        <button className="tg-btn xs primary" style={{ padding: '2px 10px', fontSize: 11 }} onClick={guidedStage.onCta}>
          下一步：{guidedStage.ctaLabel}
        </button>
      </div>

      {/* Main Content Body */}
      <div className="studio-body" style={{ overflow: 'hidden', display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        {section === 'result' && (
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '18px 22px', background: '#f8fafc' }}>
            <RepairResultView
              detail={detail}
              onViewPropagation={() => { setSection('studio'); setLayoutMode('split') }}
              onOpenCompare={() => setSection('branches')}
              onOpenExport={() => setSection('export')}
              onContinueBranching={() => { setSection('studio'); setLayoutMode('recovery_focus') }}
              onOpenCounterfactual={() => setSection('counterfactual')}
              onOpenExperiment={onOpenExperiment}
            />
          </div>
        )}

        {section === 'studio' && (
          <UnifiedWorkbench
            detail={detail}
            experienceMode={experienceMode}
            layoutMode={layoutMode}
            onLayoutModeChange={setLayoutMode}
            liveAvailable={liveAvailable}
            runningAnyJob={runningCount > 0}
            onExecuteBranch={handleExecuteBranch}
            onOpenExperiment={onOpenExperiment}
            onOpenBranches={() => setSection('branches')}
            onOpenExport={() => setSection('export')}
            onOpenCounterfactual={() => setSection('counterfactual')}
          />
        )}

        {section === 'counterfactual' && (
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: '#f8fafc' }}>
            <div style={{ maxWidth: 1420, margin: '0 auto' }}>
              <CounterfactualStudio
                detail={detail}
                experienceMode={experienceMode}
                liveAvailable={liveAvailable}
                runningAnyJob={runningCount > 0}
                onOpenExperiment={onOpenExperiment}
                onBranchJobStarted={onBranchJobStarted}
              />
            </div>
          </div>
        )}

        {section === 'branches' && (
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: '#f8fafc' }}>
            <div style={{ maxWidth: 1480, margin: '0 auto' }}>
              <BranchCompareStudio
                detail={detail}
                activeStepIndex={defaultStepIdx}
                preselectedStrategy={null}
                liveAvailable={liveAvailable}
                runningAnyJob={runningCount > 0}
                onCreateDraft={handleCreateDraft}
                onExecuteBranch={handleExecuteBranch}
                onOpenExperiment={onOpenExperiment}
                onOpenLiveJob={onOpenLiveJob}
                onOpenExportTab={() => setSection('export')}
              />
            </div>
          </div>
        )}

        {section === 'export' && (
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: '#f8fafc' }}>
            <div style={{ maxWidth: 1280, margin: '0 auto' }}>
              <WorkflowExportStudio
                detail={detail}
                liveAvailable={liveAvailable}
                runningAnyJob={runningCount > 0}
                onJobStarted={onBranchJobStarted}
                onOpenExperiment={onOpenExperiment}
              />
            </div>
          </div>
        )}

        {section === 'verify' && (
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: '#f8fafc' }}>
            <div style={{ maxWidth: 1180, margin: '0 auto' }}>
              <Step5Verification detail={detail} />
            </div>
          </div>
        )}
      </div>

      <TelemetryDrawer logs={logs} defaultOpen={false} />
    </div>
  )
}
