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
import { businessPillMeta, cleanText, experimentTitle, restartPillMeta, safetyPillMeta } from '../utils/format'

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

  const latestBranch = allJobs.find(job => job.parent_experiment_id === experimentId)
  const runningCount = allJobs.filter((j) => j.status === 'running' || j.status === 'paused').length

  if (loading) {
    return (
      <div className="studio-shell" style={{ alignItems: 'center', justifyContent: 'center' }}>
        <div className="mono" style={{ color: 'var(--ink-muted)' }}>
          正在读取实验记录…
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
      return { idx: 0, ctaLabel: '核验共享资源', onCta: () => setSection('studio') }
    }
    if (detail.reimport_verification?.passed) {
      return { idx: 5, ctaLabel: '查看重导报告', onCta: () => setSection('export') }
    }
    if (isVerifiedClean && hasRepairResult) {
      return section === 'result'
        ? { idx: 4, ctaLabel: '导出修复成果', onCta: () => setSection('export') }
        : { idx: 4, ctaLabel: '查看修复结果', onCta: () => setSection('result') }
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
      return { idx: 2, ctaLabel: '选择性修复', onCta: () => { setSection('studio'); setLayoutMode('recovery_focus') } }
    }
    return { idx: 1, ctaLabel: '查看传播与来源', onCta: () => { setSection('studio'); setLayoutMode('split') } }
  })()

  const showNextAction =
    guidedStage.idx !== 0 &&
    !(guidedStage.idx === 2 && section === 'studio' && layoutMode === 'recovery_focus') &&
    !(guidedStage.idx === 3 && section === 'counterfactual') &&
    !(guidedStage.idx === 5 && section === 'export')
  return (
    <div className="studio-shell">
      <header className="experiment-nav">
        <button className="link-action" onClick={onBackHome} aria-label="返回首页"><ArrowLeft size={16}/><BrandLogo size={18}/></button>
        <nav className="seg-control" aria-label="实验视图">
          {([
            ['split','传播溯源'],['recovery_focus','选择性修复'],['counterfactual','反事实分析'],
            ['branches','分支对比'],['result','修复结果'],['verify','回归核验'],['export','导出与重导'],
          ] as const).map(([key,name]) => {
            if (key === 'result' && !hasRepairResult) return null
            const active = section === 'studio' ? (layoutMode === 'fullscreen' ? 'split' : layoutMode) === key : section === key
            return <button key={key} aria-pressed={active} className={'seg-btn ' + (active ? 'active' : '')} onClick={() => {
              if (key === 'split' || key === 'recovery_focus') { setLayoutMode(key); setSection('studio') }
              else setSection(key)
            }}>{name}</button>
          })}
        </nav>
        <div className="button-row">
          <button className="link-action" aria-pressed={experienceMode === 'pro'} title="切换简明和专业视图"
            onClick={() => onExperienceModeChange(experienceMode === 'demo' ? 'pro' : 'demo')}>
            <Sliders size={15}/>{experienceMode === 'pro' ? '专业' : '简明'}</button>
          <button className="link-action" onClick={onOpenTaskTray}>任务{runningCount ? ' ('+runningCount+')' : ''}</button>
        </div>
      </header>
      <div className="context-line">
        <span title={idBadge.tip}>{idBadge.label}</span>
        <strong title={detail.summary.id}>{experimentTitle(detail.summary.title)}</strong>
        {uv && <span className={'tg-pill ' + safetyMeta.cls}>{safetyMeta.label}</span>}
        {uv?.business_verdict && (experienceMode === 'pro' || uv.business_verdict !== 'business_ok') && <span className={'tg-pill ' + businessPillMeta(uv.business_verdict).cls}>{businessPillMeta(uv.business_verdict).label}</span>}
        {uv?.restart_verdict && uv.restart_verdict !== 'not_requested' && (experienceMode === 'pro' || uv.restart_verdict !== 'restarted_business_pass') && <span className={'tg-pill ' + restartPillMeta(uv.restart_verdict).cls}>{restartPillMeta(uv.restart_verdict).label}</span>}
        {latestBranch && !(latestBranch.status === 'completed' && (latestBranch.mode?.includes('reimport') || latestBranch.experiment_id?.includes('reimport')) && (section === 'export' || guidedStage.idx === 5)) && (latestBranch.status === 'completed' && latestBranch.experiment_id
          ? <button className="link-action" onClick={() => onOpenExperiment(latestBranch.experiment_id!)}>{latestBranch.mode?.includes('reimport') || latestBranch.experiment_id.includes('reimport') ? '打开重导实验' : '打开最新分支'} ›</button>
          : <button className="link-action" onClick={() => onOpenLiveJob(latestBranch.job_id)}>
              {latestBranch.status === 'failed' ? '查看失败原因' : '查看任务 ' + latestBranch.progress + '%'}
            </button>)}
        {showNextAction && <button className="link-action" onClick={guidedStage.onCta}>{guidedStage.ctaLabel} ›</button>}
      </div>

      {/* Main Content Body */}
      <div key={section} className="studio-body" style={{ overflow: 'hidden', display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        {section === 'result' && (
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '18px 22px', background: 'var(--bg-subtle)' }}>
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
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: 'var(--bg-subtle)' }}>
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
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: 'var(--bg-subtle)' }}>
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
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: 'var(--bg-subtle)' }}>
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
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px', background: 'var(--bg-subtle)' }}>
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
