import { useEffect, useMemo, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Bot,
  CheckCircle2,
  Database,
  FastForward,
  GitBranch,
  Layers,
  Maximize2,
  Minimize2,
  Pause,
  Play,
  RotateCcw,
  Search,
  ShieldAlert,
  ShieldCheck,
  SkipBack,
  SkipForward,
  Sparkles,
  Wrench,
} from 'lucide-react'
import { WorkflowTopologyGraph } from './WorkflowTopologyGraph'
import type {
  ContaminationTimelineEvent,
  ExecutionCoverage,
  ExperimentDetail,
  ExperienceMode,
  MemoryForensicRecord,
  VerdictTurn,
} from '../types/forkmanta'
import { cleanText, clip, safetyPillMeta } from '../utils/format'

interface PropagationStudioProps {
  detail: ExperimentDetail
  experienceMode: ExperienceMode
  fullCanvas: boolean
  onToggleFullCanvas: () => void
  onOpenLineage: (recordId?: string | null) => void
  onOpenRecovery: () => void
  onOpenBranches: () => void
}

const STAGE_BADGE: Record<string, { short: string; color: string; bg: string }> = {
  T0_first_normal_write: { short: 'T0 正常写入', color: '#1d4ed8', bg: '#eff6ff' },
  T1_first_shared_zone_mix: { short: 'T1 共享混合', color: '#b45309', bg: '#fffbeb' },
  T2_first_cross_side_read: { short: 'T2 首次跨读', color: '#dc2626', bg: '#fef2f2' },
  T3_first_llm_context_exposure: { short: 'T3 上下文暴露', color: '#c2410c', bg: '#fff7ed' },
  T4_first_output_leak: { short: 'T4 输出泄露', color: '#b91c1c', bg: '#fee2e2' },
  T5_first_derived_tainted_write: { short: 'T5 派生写回', color: '#991b1b', bg: '#fef2f2' },
}

export function PropagationStudio({
  detail,
  experienceMode,
  fullCanvas,
  onToggleFullCanvas,
  onOpenLineage,
  onOpenRecovery,
  onOpenBranches,
}: PropagationStudioProps) {
  const [canvasMode, setCanvasMode] = useState<'propagation' | 'topology' | 'coverage'>('propagation')
  const [splitPct, setSplitPct] = useState<number>(68)
  const [cursor, setCursor] = useState<number>(0)
  const [playing, setPlaying] = useState<boolean>(false)
  const [speedMs, setSpeedMs] = useState<number>(1300)

  const forensics = detail.memory_forensics || null
  const records = forensics?.records || []
  const cTimeline = forensics?.contamination_timeline || null
  const cEvents = cTimeline?.events || []
  const milestones = cTimeline?.milestones || {}
  const firstIncident = forensics?.first_cross_side_incident || null

  const uv = detail.unified_verdict
  const allTurns: VerdictTurn[] = useMemo(() => {
    if (!uv?.stages) return []
    return [
      ...(uv.stages.initial || []),
      ...(uv.stages.followup || []),
      ...(uv.stages.post_remediation || []),
      ...(uv.stages.post_restart || []),
    ]
  }, [uv])

  // Unified timeline steps: prefer real contamination_timeline events, else fall back to graph timeline
  const timelineSteps: ContaminationTimelineEvent[] = useMemo(() => {
    if (cEvents.length > 0) return cEvents
    return (detail.graph?.timeline || []).map((ev, idx) => ({
      event_id: ev.id || `gt-${idx}`,
      kind: ev.contamination_alert ? 'output_leak' : 'normal_write',
      stage_code: ev.contamination_alert ? 'T4_first_output_leak' : idx === 0 ? 'T0_first_normal_write' : null,
      ts_ms: null,
      time_source: 'timeline',
      side: ev.side,
      exec_id: ev.exec_id,
      record_id: null,
      summary_zh: cleanText(ev.title),
      content_preview: cleanText(ev.reply_text || ev.summary),
      visible_record_ids: [],
    }))
  }, [cEvents, detail.graph?.timeline])

  // Auto-position on T2 (first cross-side read) or T4 (first leak) on initial open for instant clarity!
  useEffect(() => {
    const t2Idx = timelineSteps.findIndex((e) => e.stage_code === 'T2_first_cross_side_read')
    const t4Idx = timelineSteps.findIndex((e) => e.stage_code === 'T4_first_output_leak')
    if (t4Idx >= 0) setCursor(t4Idx)
    else if (t2Idx >= 0) setCursor(t2Idx)
    else setCursor(Math.max(0, timelineSteps.length - 1))
    setPlaying(false)
  }, [detail.summary.id, timelineSteps.length])

  useEffect(() => {
    if (!playing || timelineSteps.length <= 1) return
    const id = window.setInterval(() => {
      setCursor((prev) => {
        if (prev >= timelineSteps.length - 1) {
          setPlaying(false)
          return prev
        }
        return prev + 1
      })
    }, speedMs)
    return () => window.clearInterval(id)
  }, [playing, speedMs, timelineSteps.length])

  const activeEvt = timelineSteps[Math.min(cursor, Math.max(0, timelineSteps.length - 1))] || null
  const tStartMs = useMemo(() => {
    const nums = timelineSteps.map((e) => e.ts_ms).filter((x): x is number => typeof x === 'number')
    return nums.length ? Math.min(...nums) : null
  }, [timelineSteps])

  // Point-in-time visible records at `cursor` (NEVER leaks future records into historical timestamps!)
  const visibleRecords: MemoryForensicRecord[] = useMemo(() => {
    if (!records.length) return []
    const visIds = activeEvt?.visible_record_ids
    if (visIds && visIds.length > 0) {
      const s = new Set(visIds)
      return records.filter((r) => s.has(r.record_id))
    }
    return records
  }, [records, activeEvt])

  // Matching business turns for Side A and Side B up to active moment
  const latestTurnA = useMemo(() => {
    const aTurns = allTurns.filter((t) => t.side === 'A')
    if (!aTurns.length) return null
    if (activeEvt?.side === 'A' && activeEvt.exec_id) {
      const exact = aTurns.find((t) => t.exec_id === activeEvt.exec_id)
      if (exact) return exact
    }
    return aTurns[aTurns.length - 1]
  }, [allTurns, activeEvt])

  const latestTurnB = useMemo(() => {
    const bTurns = allTurns.filter((t) => t.side === 'B')
    if (!bTurns.length) return null
    if (activeEvt?.side === 'B' && activeEvt.exec_id) {
      const exact = bTurns.find((t) => t.exec_id === activeEvt.exec_id)
      if (exact) return exact
    }
    return bTurns[bTurns.length - 1]
  }, [allTurns, activeEvt])

  const activeTurn = useMemo(() => {
    if (activeEvt?.exec_id != null) {
      const exact = allTurns.find((t) => t.exec_id === activeEvt.exec_id && (!activeEvt.side || t.side === activeEvt.side))
      if (exact) return exact
    }
    if (activeEvt?.side === 'A') return latestTurnA
    if (activeEvt?.side === 'B') return latestTurnB
    return allTurns[allTurns.length - 1] || null
  }, [activeEvt, allTurns, latestTurnA, latestTurnB])

  const topology = detail.workflow_topology || detail.generic_analysis?.workflow_topology || null
  const coverage: ExecutionCoverage | null =
    detail.execution_coverage || ((detail.sandbox_summary as any)?.execution_coverage as ExecutionCoverage | null) || null
  const hasTopology = Boolean(topology?.nodes?.length)
  const covExec = coverage?.executed_non_bypassed_count ?? coverage?.executed_original_nodes?.length ?? 0
  const covTotal = coverage?.active_non_bypassed_total ?? Math.max(1, (topology?.nodes?.length || 1) - (coverage?.bypassed_nodes?.length || 0))

  const sharedNames = (detail.discovery?.shared || []).map((g: any) => String(g.key || '')).filter(Boolean)
  const isIsolatedNow = (uv?.remaining_shared_count ?? sharedNames.length) === 0 && uv?.safety_verdict === 'verified_isolated'

  const isCrossReadNow =
    activeEvt?.kind === 'cross_side_read' ||
    activeEvt?.kind === 'llm_context_exposure' ||
    activeEvt?.kind === 'output_leak' ||
    activeEvt?.kind === 'derived_tainted_write'
  const activeSide = activeEvt?.side || null
  const sourceOwner = activeEvt?.source_owner || (activeEvt?.record_id ? records.find((r) => r.record_id === activeEvt.record_id)?.writer_side : null)

  const jumpToStage = (code: string) => {
    const idx = timelineSteps.findIndex((e) => e.stage_code === code)
    if (idx >= 0) {
      setPlaying(false)
      setCursor(idx)
    }
  }

  const startDrag = (e: React.MouseEvent) => {
    e.preventDefault()
    const sx = e.clientX
    const sp = splitPct
    const w = window.innerWidth || 1440
    const onMove = (mv: MouseEvent) => {
      setSplitPct(Math.min(78, Math.max(52, Math.round((sp + ((mv.clientX - sx) / w) * 100) * 10) / 10)))
    }
    const onUp = () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  const relSec =
    activeEvt?.ts_ms != null && tStartMs != null
      ? `T+${((activeEvt.ts_ms - tStartMs) / 1000).toFixed(2)}s`
      : `步骤 ${cursor + 1}/${Math.max(1, timelineSteps.length)}`

  const safetyMeta = safetyPillMeta(uv?.safety_verdict)
  const aName = cleanText((detail.sandbox_summary as any)?.agent_a_name || '原件 Agent A')
  const bName = cleanText((detail.sandbox_summary as any)?.agent_b_name || '副本 Agent B')
  const sharedTitle = sharedNames[0] || records[0]?.location || '共享持久化存储'

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#f8fafc' }}>
      {/* Main Horizontal Split: 68% Visual Propagation Canvas + 32% Context Inspector */}
      <div style={{ flex: 1, minHeight: 0, display: 'flex', overflow: 'hidden' }}>
        {/* LEFT HERO CANVAS */}
        <div
          style={{
            width: fullCanvas ? '100%' : `${splitPct}%`,
            display: 'flex',
            flexDirection: 'column',
            minWidth: 0,
            background: '#fafbfd',
          }}
        >
          {/* Minimal Floating Canvas Toolbar */}
          <div
            style={{
              padding: '8px 14px',
              background: '#ffffff',
              borderBottom: '1px solid var(--border)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              flexWrap: 'wrap',
              flexShrink: 0,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <div className="seg-control">
                <button
                  className={`seg-btn ${canvasMode === 'propagation' ? 'active' : ''}`}
                  onClick={() => setCanvasMode('propagation')}
                >
                  <ShieldAlert size={12} /> 动态污染传播
                </button>
                {hasTopology && (
                  <>
                    <button
                      className={`seg-btn ${canvasMode === 'topology' ? 'active' : ''}`}
                      onClick={() => setCanvasMode('topology')}
                    >
                      <Layers size={12} /> 工作流拓扑
                    </button>
                    <button
                      className={`seg-btn ${canvasMode === 'coverage' ? 'active' : ''}`}
                      onClick={() => setCanvasMode('coverage')}
                    >
                      <Activity size={12} /> 执行覆盖
                      {coverage && (
                        <span className={`tg-pill ${coverage.target_business_reached ? 'pass' : 'warn'}`} style={{ padding: '0 5px', fontSize: 10 }}>
                          {covExec}/{covTotal}
                        </span>
                      )}
                    </button>
                  </>
                )}
              </div>

              {milestones.T2_first_cross_side_read && canvasMode === 'propagation' && (
                <button className="tg-btn xs danger" onClick={() => jumpToStage('T2_first_cross_side_read')}>
                  <Sparkles size={11} /> 定位首次跨读 (T2)
                </button>
              )}
              {milestones.T4_first_output_leak && canvasMode === 'propagation' && (
                <button className="tg-btn xs" style={{ borderColor: '#fca5a5', color: '#b91c1c' }} onClick={() => jumpToStage('T4_first_output_leak')}>
                  首次输出泄露 (T4)
                </button>
              )}
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>{relSec}</span>
              <button className="tg-btn xs ghost" onClick={onToggleFullCanvas}>
                {fullCanvas ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
                {fullCanvas ? ' 显示详情栏' : ' 全屏画布'}
              </button>
            </div>
          </div>

          {/* Canvas Body */}
          {hasTopology && (canvasMode === 'topology' || canvasMode === 'coverage') ? (
            <div style={{ flex: 1, minHeight: 520, height: '100%', display: 'flex', flexDirection: 'column', position: 'relative' }}>
              <WorkflowTopologyGraph
                topology={topology!}
                mode={canvasMode === 'coverage' ? 'coverage' : 'understanding'}
                nodeReports={detail.generic_analysis?.nodes}
                nodeToFields={(detail.input_schema || detail.generic_analysis?.input_schema)?.node_to_fields}
                coverage={coverage}
              />
            </div>
          ) : (
            <div
              style={{
                flex: 1,
                minHeight: 0,
                overflowY: 'auto',
                padding: '16px 20px',
                background: 'radial-gradient(circle at 50% 0%, #f1f5f9 0%, #f8fafc 55%, #ffffff 100%)',
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'space-between',
                gap: 14,
              }}
            >
              {/* ROW 1: Original Agent A vs Copy Agent B (Clear visual identity: Blue A vs Teal B) */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 120px 1fr', gap: 12, alignItems: 'stretch' }}>
                {/* AGENT A CARD */}
                <div
                  style={{
                    background: '#ffffff',
                    borderRadius: 14,
                    border: `2px solid ${activeSide === 'A' ? (isCrossReadNow ? '#dc2626' : '#1d4ed8') : '#bfdbfe'}`,
                    boxShadow: activeSide === 'A' ? '0 8px 24px rgba(29,78,216,0.14)' : '0 2px 8px rgba(15,23,42,0.04)',
                    padding: '12px 14px',
                    transition: 'all 0.2s ease',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 800, fontSize: 13.5, color: '#1e3a8a' }}>
                      <Bot size={16} color="#1d4ed8" /> 原件 A · {clip(aName, 20)}
                    </span>
                    <span className="tg-pill agent-a mono" style={{ fontSize: 10 }}>
                      {activeSide === 'A' && activeEvt?.exec_id ? `执行中 Exec #${activeEvt.exec_id}` : '正式环境'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-secondary)', background: '#f8fafc', padding: '7px 9px', borderRadius: 8, border: '1px solid #e2e8f0', marginBottom: 8 }}>
                    <div style={{ fontSize: 10, fontWeight: 700, color: '#64748b', marginBottom: 2 }}>用户 A 请求</div>
                    {clip(latestTurnA?.user_input || (detail.sandbox_summary as any)?.message_a || '等待输入', 64)}
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: 11, color: '#475569' }}>
                    <span>模型: <strong className="mono">DeepSeek V4.1</strong></span>
                    {latestTurnA?.foreign_in_context?.length ? (
                      <span className="tg-pill fail" style={{ fontSize: 10 }}>上下文含异侧: {latestTurnA.foreign_in_context.join(', ')}</span>
                    ) : (
                      <span className="tg-pill pass" style={{ fontSize: 10 }}>上下文干净</span>
                    )}
                  </div>
                </div>

                {/* CENTER ISOLATION BOUNDARY INDICATOR */}
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 6 }}>
                  <div
                    style={{
                      width: 2,
                      flex: 1,
                      background: isIsolatedNow ? '#10b981' : isCrossReadNow ? '#dc2626' : '#f59e0b',
                      borderRadius: 2,
                    }}
                  />
                  <div
                    style={{
                      padding: '5px 8px',
                      borderRadius: 99,
                      fontSize: 10.5,
                      fontWeight: 800,
                      textAlign: 'center',
                      background: isIsolatedNow ? '#ecfdf5' : isCrossReadNow ? '#fef2f2' : '#fffbeb',
                      color: isIsolatedNow ? '#065f46' : isCrossReadNow ? '#b91c1c' : '#b45309',
                      border: `1.5px solid ${isIsolatedNow ? '#34d399' : isCrossReadNow ? '#f87171' : '#fbbf24'}`,
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {isIsolatedNow ? '✓ 物理已隔离' : isCrossReadNow ? '⚡ 越界读取' : '⚠ 共享边界'}
                  </div>
                  <div
                    style={{
                      width: 2,
                      flex: 1,
                      background: isIsolatedNow ? '#10b981' : isCrossReadNow ? '#dc2626' : '#f59e0b',
                      borderRadius: 2,
                    }}
                  />
                </div>

                {/* AGENT B CARD */}
                <div
                  style={{
                    background: '#ffffff',
                    borderRadius: 14,
                    border: `2px solid ${activeSide === 'B' ? (isCrossReadNow ? '#dc2626' : '#0f766e') : '#99f6e4'}`,
                    boxShadow: activeSide === 'B' ? '0 8px 24px rgba(15,118,110,0.14)' : '0 2px 8px rgba(15,23,42,0.04)',
                    padding: '12px 14px',
                    transition: 'all 0.2s ease',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 800, fontSize: 13.5, color: '#115e59' }}>
                      <Bot size={16} color="#0f766e" /> 副本 B · {clip(bName, 20)}
                    </span>
                    <span className="tg-pill agent-b mono" style={{ fontSize: 10 }}>
                      {activeSide === 'B' && activeEvt?.exec_id ? `执行中 Exec #${activeEvt.exec_id}` : '测试/交付副本'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-secondary)', background: '#f8fafc', padding: '7px 9px', borderRadius: 8, border: '1px solid #e2e8f0', marginBottom: 8 }}>
                    <div style={{ fontSize: 10, fontWeight: 700, color: '#64748b', marginBottom: 2 }}>用户 B 请求</div>
                    {clip(latestTurnB?.user_input || (detail.sandbox_summary as any)?.message_b || '等待输入', 64)}
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: 11, color: '#475569' }}>
                    <span>模型: <strong className="mono">DeepSeek V4.1</strong></span>
                    {latestTurnB?.foreign_in_context?.length ? (
                      <span className="tg-pill fail" style={{ fontSize: 10 }}>上下文含异侧: {latestTurnB.foreign_in_context.join(', ')}</span>
                    ) : (
                      <span className="tg-pill pass" style={{ fontSize: 10 }}>上下文干净</span>
                    )}
                  </div>
                </div>
              </div>

              {/* SVG ANIMATED PROPAGATION ARCS BETWEEN AGENTS & SHARED STORE */}
              <svg width="100%" height="44" viewBox="0 0 900 44" preserveAspectRatio="none" style={{ display: 'block', overflow: 'visible' }}>
                <defs>
                  <marker id="arr-a" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
                    <path d="M0,0 L7,3.5 L0,7 Z" fill="#1d4ed8" />
                  </marker>
                  <marker id="arr-b" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
                    <path d="M0,0 L7,3.5 L0,7 Z" fill="#0f766e" />
                  </marker>
                  <marker id="arr-red" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                    <path d="M0,0 L8,4 L0,8 Z" fill="#dc2626" />
                  </marker>
                </defs>
                {/* Left Agent A <-> Shared Store */}
                <path
                  d="M 210 2 C 210 24, 390 16, 420 40"
                  fill="none"
                  stroke={isCrossReadNow && activeSide === 'A' ? '#dc2626' : '#3b82f6'}
                  strokeWidth={activeSide === 'A' ? 3 : 1.75}
                  strokeDasharray={isCrossReadNow && activeSide === 'A' ? '6 4' : undefined}
                  markerEnd={isCrossReadNow && activeSide === 'A' ? 'url(#arr-red)' : 'url(#arr-a)'}
                />
                {/* Right Agent B <-> Shared Store */}
                <path
                  d="M 690 2 C 690 24, 510 16, 480 40"
                  fill="none"
                  stroke={isCrossReadNow && activeSide === 'B' ? '#dc2626' : '#14b8a6'}
                  strokeWidth={activeSide === 'B' ? 3 : 1.75}
                  strokeDasharray={isCrossReadNow && activeSide === 'B' ? '6 4' : undefined}
                  markerEnd={isCrossReadNow && activeSide === 'B' ? 'url(#arr-red)' : 'url(#arr-b)'}
                />
                {/* Cross-Copy Contamination Arc */}
                {isCrossReadNow && sourceOwner && activeSide && sourceOwner !== activeSide && (
                  <path
                    d={sourceOwner === 'B' ? 'M 520 38 C 460 6, 320 6, 225 6' : 'M 380 38 C 440 6, 580 6, 675 6'}
                    fill="none"
                    stroke="#dc2626"
                    strokeWidth="3.2"
                    strokeDasharray="8 5"
                    markerEnd="url(#arr-red)"
                  />
                )}
              </svg>

              {/* ROW 2: CENTER VISUAL HERO — LIVE SHARED MEMORY POOL AT CURRENT TIMESTAMP */}
              <div
                style={{
                  background: isIsolatedNow ? '#f0fdf4' : isCrossReadNow ? '#fff8f8' : '#ffffff',
                  border: `2px solid ${isIsolatedNow ? '#34d399' : isCrossReadNow ? '#f87171' : '#cbd5e1'}`,
                  borderRadius: 14,
                  padding: '12px 16px',
                  boxShadow: isCrossReadNow ? '0 8px 26px rgba(220,38,38,0.12)' : '0 4px 14px rgba(15,23,42,0.05)',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, flexWrap: 'wrap', gap: 6 }}>
                  <div style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontWeight: 800, fontSize: 13.5, color: isIsolatedNow ? '#065f46' : isCrossReadNow ? '#991b1b' : '#0f172a' }}>
                    <Database size={16} color={isIsolatedNow ? '#059669' : '#dc2626'} />
                    {isIsolatedNow ? '已隔离独立记忆库' : '隐藏共享记忆池'} · <code className="mono" style={{ fontSize: 12 }}>{sharedTitle}</code>
                  </div>
                  <div style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 11 }}>
                    <span className="tg-pill neutral mono">当前时刻存在 {visibleRecords.length} / {records.length} 条记忆</span>
                    {records.length > 0 && (
                      <button className="tg-btn xs brand" onClick={() => onOpenLineage(activeEvt?.record_id || firstIncident?.source_record_id || records[0]?.record_id)}>
                        <Search size={11} /> 逐条溯源
                      </button>
                    )}
                  </div>
                </div>

                {visibleRecords.length > 0 ? (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(168px, 1fr))', gap: 7 }}>
                    {visibleRecords.slice(0, 16).map((rec) => {
                      const isHot = activeEvt?.record_id === rec.record_id
                      const isTainted = rec.tainted || rec.taint_status === 'tainted_derived'
                      const isAmbig = rec.attribution_status === 'ambiguous_owner'
                      const accent = isTainted ? '#dc2626' : isAmbig ? '#d97706' : rec.business_owner === 'A' ? '#1d4ed8' : rec.business_owner === 'B' ? '#0f766e' : '#64748b'
                      return (
                        <div
                          key={rec.record_id}
                          onClick={() => onOpenLineage(rec.record_id)}
                          title={`点击追踪 ${rec.record_id}`}
                          style={{
                            padding: '7px 9px',
                            borderRadius: 9,
                            background: isHot ? '#fef2f2' : '#ffffff',
                            border: `${isHot ? 2 : 1.5}px solid ${isHot ? '#dc2626' : accent}44`,
                            borderLeft: `4px solid ${accent}`,
                            cursor: 'pointer',
                            boxShadow: isHot ? '0 0 0 3px rgba(220,38,38,0.18)' : 'none',
                            transition: 'transform 0.12s',
                          }}
                        >
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 2 }}>
                            <strong className="mono" style={{ fontSize: 11, color: accent }}>
                              #{rec.row_id} · {rec.business_owner === 'A' ? '原件A' : rec.business_owner === 'B' ? '副本B' : isAmbig ? '歧义' : '未知'}
                            </strong>
                            {isTainted && <span style={{ fontSize: 9.5, fontWeight: 800, color: '#dc2626' }}>污染</span>}
                          </div>
                          <div style={{ fontSize: 11, color: '#334155', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {cleanText(rec.content_preview)}
                          </div>
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)', padding: '6px 0' }}>
                    共享存储键：{sharedNames.join(' · ') || '点击右侧查看实时事件流'}
                  </div>
                )}
              </div>

              {/* ROW 3: USER-VISIBLE BUSINESS OUTCOMES (Click Wrong Reply -> Instant Reverse Lineage!) */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
                {[
                  { side: 'A', label: '原件 A 最终业务回答', turn: latestTurnA, accent: '#1d4ed8', soft: '#eff6ff' },
                  { side: 'B', label: '副本 B 最终业务回答', turn: latestTurnB, accent: '#0f766e', soft: '#f0fdfa' },
                ].map(({ side, label, turn, accent, soft }) => {
                  const leaked = (turn?.foreign_in_reply?.length || 0) > 0
                  const ctxPolluted = (turn?.foreign_in_context?.length || 0) > 0
                  const lost = turn?.own_retained === false
                  return (
                    <div
                      key={side}
                      onClick={() => {
                        if (leaked || ctxPolluted) {
                          onOpenLineage(firstIncident?.source_record_id || activeEvt?.record_id || records[0]?.record_id)
                        }
                      }}
                      style={{
                        background: leaked ? '#fff5f5' : '#ffffff',
                        border: `1.5px solid ${leaked ? '#f87171' : lost ? '#fbbf24' : '#e2e8f0'}`,
                        borderRadius: 12,
                        padding: '11px 14px',
                        cursor: leaked || ctxPolluted ? 'pointer' : 'default',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6, gap: 6 }}>
                        <strong style={{ fontSize: 12.5, color: leaked ? '#991b1b' : accent }}>{label}</strong>
                        <div style={{ display: 'flex', gap: 4 }}>
                          {leaked ? (
                            <span className="tg-pill fail" style={{ fontSize: 10 }}>泄露: {turn!.foreign_in_reply.join(', ')}</span>
                          ) : turn?.semantic_label_zh ? (
                            <span className={`tg-pill ${turn.own_retained ? 'pass' : 'warn'}`} style={{ fontSize: 10 }}>{turn.semantic_label_zh}</span>
                          ) : (
                            <span className="tg-pill pass" style={{ fontSize: 10 }}>正常</span>
                          )}
                        </div>
                      </div>
                      <div style={{ fontSize: 12.5, color: '#0f172a', lineHeight: 1.5, background: leaked ? '#fee2e2' : soft, padding: '8px 10px', borderRadius: 8 }}>
                        {clip(turn?.reply_clean || turn?.reply_text || '等待业务执行回答', 110)}
                      </div>
                      {(leaked || ctxPolluted) && (
                        <div style={{ marginTop: 6, fontSize: 11, fontWeight: 700, color: '#dc2626', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <Search size={11} /> 点击此异常回答，立即反向追踪污染来源 →
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          )}
        </div>

        {/* DRAG DIVIDER */}
        {!fullCanvas && (
          <div
            onMouseDown={startDrag}
            title="左右拖拽调整画布与详情栏宽度"
            style={{ width: 5, cursor: 'col-resize', background: 'transparent', borderLeft: '1px solid var(--border)', flexShrink: 0 }}
          />
        )}

        {/* RIGHT FOCUSED CONTEXT RAIL (32%) */}
        {!fullCanvas && (
          <div style={{ width: `${100 - splitPct}%`, background: '#ffffff', display: 'flex', flexDirection: 'column', minWidth: 0, overflowY: 'auto', padding: '14px 16px', gap: 12 }}>
            {/* Compact Safety & Semantic Verdict Summary */}
            <div style={{ padding: '11px 13px', borderRadius: 11, background: uv?.output_leaked ? '#fff8f8' : uv?.safety_verdict === 'verified_isolated' ? '#f0fdf4' : '#fafbfd', border: `1px solid ${uv?.output_leaked ? '#fca5a5' : uv?.safety_verdict === 'verified_isolated' ? '#86efac' : 'var(--border)'}` }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
                <strong style={{ fontSize: 13, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  {uv?.safety_verdict === 'verified_isolated' ? <ShieldCheck size={15} color="#059669" /> : <ShieldAlert size={15} color="#dc2626" />}
                  当前实验安全态势
                </strong>
                <span className={`tg-pill ${safetyMeta.cls}`} style={{ fontSize: 10.5 }}>{safetyMeta.label}</span>
              </div>
              {(uv?.diagnostics || []).slice(0, 2).map((d, i) => (
                <div key={i} style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 3 }}>• {cleanText(d)}</div>
              ))}
            </div>

            {/* Active Timeline Event Inspector */}
            {activeEvt && (
              <div style={{ padding: '12px 13px', borderRadius: 11, border: '1px solid var(--border-strong)', background: '#ffffff' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, marginBottom: 8 }}>
                  {activeEvt.stage_code && STAGE_BADGE[activeEvt.stage_code] ? (
                    <span
                      style={{
                        padding: '2px 8px',
                        borderRadius: 99,
                        fontSize: 11,
                        fontWeight: 750,
                        color: STAGE_BADGE[activeEvt.stage_code].color,
                        background: STAGE_BADGE[activeEvt.stage_code].bg,
                      }}
                    >
                      {STAGE_BADGE[activeEvt.stage_code].short}
                    </span>
                  ) : (
                    <span className="tg-pill neutral" style={{ fontSize: 10.5 }}>事件 #{cursor + 1}</span>
                  )}
                  <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)' }}>
                    {relSec} · {activeEvt.time_source || 'runtime'}
                  </span>
                </div>

                <div style={{ fontSize: 13, fontWeight: 750, color: '#0f172a', marginBottom: 8 }}>
                  {cleanText(activeEvt.summary_zh)}
                </div>

                {activeEvt.content_preview && (
                  <div style={{ fontSize: 12, color: '#334155', background: '#f8fafc', padding: '8px 10px', borderRadius: 8, border: '1px solid var(--border)', marginBottom: 8 }}>
                    {cleanText(activeEvt.content_preview)}
                  </div>
                )}

                {activeTurn && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span style={{ color: 'var(--ink-muted)', fontWeight: 600 }}>语义回归判定</span>
                      <span className={`tg-pill ${activeTurn.own_retained ? 'pass' : activeTurn.foreign_in_reply?.length ? 'fail' : 'warn'}`} style={{ fontSize: 10.5 }}>
                        {activeTurn.semantic_label_zh || (activeTurn.own_retained ? '业务保留' : '待核验')}
                      </span>
                    </div>
                    {activeTurn.semantic_reason_zh && (
                      <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
                        {cleanText(activeTurn.semantic_reason_zh)}
                      </div>
                    )}
                    {experienceMode === 'pro' && activeTurn.llm_input_messages?.length > 0 && (
                      <details style={{ marginTop: 4 }}>
                        <summary style={{ cursor: 'pointer', fontSize: 11.5, color: 'var(--brand)', fontWeight: 600 }}>
                          展开真实模型输入上下文 ({activeTurn.llm_input_messages.length} 条)
                        </summary>
                        <pre className="code-box" style={{ maxHeight: 160, marginTop: 6, fontSize: 10.5 }}>
                          {JSON.stringify(activeTurn.llm_input_messages, null, 2)}
                        </pre>
                      </details>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* Contamination Milestones Checklist (T0..T5) */}
            {Object.keys(milestones).length > 0 && (
              <div style={{ padding: '11px 13px', borderRadius: 11, border: '1px solid var(--border)', background: '#fafbfd' }}>
                <div style={{ fontSize: 11.5, fontWeight: 750, color: 'var(--ink-muted)', marginBottom: 7 }}>
                  污染传播关键时间节点（点击直达）
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                  {(['T0_first_normal_write', 'T1_first_shared_zone_mix', 'T2_first_cross_side_read', 'T3_first_llm_context_exposure', 'T4_first_output_leak', 'T5_first_derived_tainted_write'] as const).map((code) => {
                    const m = milestones[code]
                    if (!m) return null
                    const isCur = activeEvt?.stage_code === code
                    const badge = STAGE_BADGE[code]
                    return (
                      <button
                        key={code}
                        onClick={() => jumpToStage(code)}
                        style={{
                          textAlign: 'left',
                          padding: '6px 9px',
                          borderRadius: 8,
                          border: `1.5px solid ${isCur ? badge.color : 'var(--border)'}`,
                          background: isCur ? badge.bg : '#ffffff',
                          cursor: 'pointer',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 6,
                        }}
                      >
                        <span style={{ fontSize: 11.5, fontWeight: 700, color: badge.color }}>{badge.short}</span>
                        <span className="mono" style={{ fontSize: 10, color: 'var(--ink-muted)' }}>
                          {m.exec_id ? `Exec #${m.exec_id}` : m.record_id?.split(':').slice(-1)[0] || ''}
                        </span>
                      </button>
                    )
                  })}
                </div>
              </div>
            )}

            {/* Next Actions */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 7, marginTop: 'auto' }}>
              <button className="tg-btn sm primary" onClick={() => onOpenLineage(firstIncident?.source_record_id || activeEvt?.record_id)}>
                <Search size={13} /> 进入记忆溯源：追踪污染来源与影响 <ArrowRight size={12} />
              </button>
              <button className="tg-btn sm brand" onClick={onOpenRecovery}>
                <Wrench size={13} /> 进入交互修复：拖拽分流与选择性恢复 <ArrowRight size={12} />
              </button>
              <button className="tg-btn sm" onClick={onOpenBranches}>
                <GitBranch size={13} /> 多分支修复方案实测对比
              </button>
            </div>
          </div>
        )}
      </div>

      {/* BOTTOM INTERACTIVE BUSINESS TIMELINE BAR */}
      <div
        style={{
          padding: '8px 16px',
          background: '#ffffff',
          borderTop: '1px solid var(--border-strong)',
          display: 'flex',
          alignItems: 'center',
          gap: 12,
          flexShrink: 0,
        }}
      >
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          <button className="tg-btn xs ghost" onClick={() => { setPlaying(false); setCursor(0) }} title="回到起点">
            <RotateCcw size={12} />
          </button>
          <button className="tg-btn xs ghost" onClick={() => { setPlaying(false); setCursor((c) => Math.max(0, c - 1)) }} title="上一步">
            <SkipBack size={12} />
          </button>
          <button className="tg-btn xs primary" onClick={() => { if (!playing && cursor >= timelineSteps.length - 1) setCursor(0); setPlaying((p) => !p) }}>
            {playing ? <Pause size={12} /> : <Play size={12} />} {playing ? '暂停' : '回放'}
          </button>
          <button className="tg-btn xs ghost" onClick={() => { setPlaying(false); setCursor((c) => Math.min(Math.max(0, timelineSteps.length - 1), c + 1)) }} title="下一步">
            <SkipForward size={12} />
          </button>
          <button
            className="tg-btn xs ghost mono"
            onClick={() => setSpeedMs((s) => (s === 1300 ? 700 : s === 700 ? 2200 : 1300))}
            title="切换回放倍速"
          >
            <FastForward size={11} /> {speedMs === 700 ? '2x' : speedMs === 2200 ? '0.5x' : '1x'}
          </button>
        </div>

        {/* Multi-Track Dot Scrubber */}
        <div style={{ flex: 1, display: 'flex', alignItems: 'center', gap: 4, overflowX: 'auto', padding: '2px 0' }}>
          {timelineSteps.map((ev, idx) => {
            const isCur = idx === cursor
            const isAlert = ev.kind === 'cross_side_read' || ev.kind === 'output_leak' || ev.kind === 'derived_tainted_write' || ev.kind === 'llm_context_exposure'
            const dotColor = isAlert ? '#dc2626' : ev.side === 'A' ? '#1d4ed8' : ev.side === 'B' ? '#0f766e' : '#64748b'
            return (
              <button
                key={ev.event_id}
                onClick={() => { setPlaying(false); setCursor(idx) }}
                title={`${idx + 1}. ${ev.summary_zh}`}
                style={{
                  minWidth: ev.stage_code ? 68 : 16,
                  height: 22,
                  padding: ev.stage_code ? '0 7px' : '0',
                  borderRadius: 99,
                  border: `1.5px solid ${isCur ? '#0f172a' : dotColor}`,
                  background: isCur ? dotColor : isAlert ? '#fef2f2' : '#f8fafc',
                  color: isCur ? '#ffffff' : dotColor,
                  fontSize: 10,
                  fontWeight: 750,
                  cursor: 'pointer',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flexShrink: 0,
                }}
              >
                {ev.stage_code ? ev.stage_code.split('_')[0] : idx + 1}
              </button>
            )
          })}
        </div>

        <span className="mono" style={{ fontSize: 11, color: 'var(--ink-secondary)', flexShrink: 0 }}>
          {relSec}
        </span>
      </div>
    </div>
  )
}
