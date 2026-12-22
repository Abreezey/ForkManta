/**
 * ForkManta v1.0.0-rc.1 — Interactive Counterfactual Decision & Experiment Graph (@xyflow/react).
 *
 * Inspired by MiroFish's spacious graph-first layout and instant mode switching:
 *   - Mode 1 (`decision` — 默认「修复决策图」): focuses cleanly on the decision-critical path
 *     (Fault -> D0 Baseline -> Key Effective Interventions -> 3-Tier Repair -> Applied Verified E3),
 *     hiding skipped no-ops and collapsing repetitive failed controls so nodes are LARGE, legible,
 *     never clipped horizontally, and immediately explain WHY the recommended repair was chosen!
 *   - Mode 2 (`parallel` — 「实验关系图」): preserves the exact parallel sibling inheritance from the
 *     same historical checkpoint (`cf_checkpoint`), with filters (`all | hide_noop | effective | success`).
 *   - Supports Fullscreen Canvas toggle, smooth auto-fit on mode/study change (never fighting manual
 *     pan/zoom!), live running progress nodes, and 1-click jump to any executed branch!
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
  type ReactFlowInstance,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  FlaskConical,
  GitFork,
  Layers,
  Loader2,
  Maximize2,
  Minimize2,
  ShieldCheck,
  SkipForward,
  Sparkles,
  XCircle,
} from 'lucide-react'
import type { CounterfactualStudy } from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface CounterfactualGraphCanvasProps {
  study: CounterfactualStudy | null
  activeJob?: Record<string, any> | null
  selectedNodeId: string | null
  onSelectNode: (nodeData: Record<string, any>) => void
  onOpenExperiment: (expId: string) => void
}

type GraphViewMode = 'decision' | 'parallel'
type FilterMode = 'all' | 'hide_noop' | 'effective' | 'success'

const IMPACT_ROLE_BADGE: Record<string, { text: string; bg: string; color: string }> = {
  business_fault_source: { text: '业务致错来源', bg: '#fef2f2', color: '#b91c1c' },
  context_exposure_source: { text: '上下文污染来源', bg: '#fff7ed', color: '#c2410c' },
  permission_violation_source: { text: '权限违规来源', bg: '#fef3c7', color: '#92400e' },
  joint_combo: { text: '联合组合干预', bg: '#eff6ff', color: '#1d4ed8' },
  unrelated_or_other: { text: '无关对照', bg: '#f1f5f9', color: '#475569' },
  pre_propagation_isolation: { text: '传播前提前隔离', bg: '#ecfdf5', color: '#065f46' },
}

function clip(s: string | null | undefined, n = 44): string {
  const t = cleanText(s || '')
  return t.length > n ? `${t.slice(0, n)}…` : t
}

function CfCardNode({ data, selected }: NodeProps) {
  const d = data as Record<string, any>
  const kind = String(d.kind || 'single_intervention')
  const isSelected = Boolean(selected || d.isSelected)

  let border = '#cbd5e1'
  let bg = '#ffffff'
  let badgeBg = '#f1f5f9'
  let badgeColor = '#475569'
  let badgeText = '待执行'

  if (kind === 'fault') {
    border = '#dc2626'
    bg = '#fef2f2'
    badgeBg = '#fee2e2'
    badgeColor = '#b91c1c'
    badgeText = '观察到污染故障'
  } else if (kind === 'checkpoint') {
    border = '#7c3aed'
    bg = '#f5f3ff'
    badgeBg = '#ede9fe'
    badgeColor = '#6d28d9'
    badgeText = '锁定历史节点'
  } else if (kind === 'running') {
    border = '#7c3aed'
    bg = '#faf5ff'
    badgeBg = '#ede9fe'
    badgeColor = '#6d28d9'
    badgeText = '正在实机重执行'
  } else if (kind === 'no_intervention') {
    const repro = d.outcome_status === 'same_fault_reproduced' || d.outcome_status === 'baseline_reproduced'
    border = repro ? '#d97706' : '#dc2626'
    bg = '#fffbeb'
    badgeBg = repro ? '#fef3c7' : '#fee2e2'
    badgeColor = repro ? '#92400e' : '#b91c1c'
    badgeText = repro ? 'D0 同故障复现' : 'D0 异常/漂移'
  } else if (kind === 'applied_repair') {
    const ok = d.outcome_status === 'applied_verified_pass'
    border = ok ? '#059669' : '#d97706'
    bg = ok ? '#ecfdf5' : '#fffbeb'
    badgeBg = ok ? '#bbf7d0' : '#fef3c7'
    badgeColor = ok ? '#065f46' : '#92400e'
    badgeText = ok ? '实机修复与重启通过' : '已实机执行(待核查)'
  } else if (d.skipped_noop || d.effectiveness_status === 'not_applicable') {
    border = '#94a3b8'
    bg = '#f8fafc'
    badgeBg = '#f1f5f9'
    badgeColor = '#64748b'
    badgeText = '已跳过 · 不适用'
  } else if (kind === 'repair_tier') {
    const isSec = d.repair_tier === 'minimal_security'
    border = isSec ? '#059669' : d.repair_tier === 'minimal_context' ? '#0d9488' : '#2563eb'
    bg = isSec ? '#f0fdf4' : '#ffffff'
    badgeBg = d.execution_verified ? '#dcfce7' : '#fef3c7'
    badgeColor = d.execution_verified ? '#065f46' : '#92400e'
    badgeText = d.execution_verified ? '已实机核验' : '推荐候选 · 待执行'
  } else if (d.fault_eliminated && d.context_clean && d.permission_compliant) {
    border = '#059669'
    bg = '#f0fdf4'
    badgeBg = '#dcfce7'
    badgeColor = '#065f46'
    badgeText = '安全且干净'
  } else if (d.fault_eliminated && d.context_clean) {
    border = '#0d9488'
    bg = '#f0fdfa'
    badgeBg = '#ccfbf1'
    badgeColor = '#0f766e'
    badgeText = '上下文干净'
  } else if (d.fault_eliminated) {
    border = '#2563eb'
    bg = '#eff6ff'
    badgeBg = '#dbeafe'
    badgeColor = '#1d4ed8'
    badgeText = '回答恢复正确'
  } else {
    border = '#dc2626'
    bg = '#fff5f5'
    badgeBg = '#fee2e2'
    badgeColor = '#b91c1c'
    badgeText = d.effectiveness_status === 'storage_changed_unread' ? '存储已变 · 未读取' : '故障持续'
  }

  const roleBadge = d.impact_role ? IMPACT_ROLE_BADGE[d.impact_role] : null
  const showMinimalityHint =
    (kind === 'repair_tier' || kind === 'applied_repair') &&
    (d.repair_tier === 'minimal_security' || d.minimality_unconfirmed)

  return (
    <div
      style={{
        width: d.wideCard ? 336 : (kind === 'checkpoint' || kind === 'fault' || kind === 'applied_repair' ? 316 : 302),
        background: bg,
        border: `${isSelected ? 2.5 : 2}px solid ${border}`,
        borderRadius: 13,
        padding: d.wideCard ? '14px 16px' : '12px 14px',
        boxShadow: isSelected ? `0 0 0 4px ${border}28, 0 10px 24px rgba(15,23,42,0.11)` : '0 3px 10px rgba(15,23,42,0.06)',
        cursor: 'pointer',
        opacity: d.skipped_noop ? 0.72 : 1,
        fontFamily: 'var(--font-sans)',
      }}
    >
      <Handle type="target" position={Position.Top} style={{ background: border, width: 8, height: 8 }} />

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 6 }}>
        <strong style={{ fontSize: d.wideCard ? 15 : 13.8, color: '#0f172a', display: 'inline-flex', alignItems: 'center', gap: 5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {kind === 'fault' && <AlertTriangle size={15} color="#dc2626" />}
          {kind === 'checkpoint' && <GitFork size={15} color="#7c3aed" />}
          {kind === 'running' && <Loader2 size={15} color="#7c3aed" className="spin" />}
          {(kind === 'repair_tier' || kind === 'applied_repair') && <ShieldCheck size={15} color={border} />}
          {kind !== 'fault' && kind !== 'checkpoint' && kind !== 'running' && kind !== 'repair_tier' && kind !== 'applied_repair' && (
            d.skipped_noop ? <SkipForward size={15} color="#64748b" /> : d.fault_eliminated ? <CheckCircle2 size={15} color={border} /> : <XCircle size={15} color="#dc2626" />
          )}
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{d.title}</span>
        </strong>
        <span style={{ fontSize: 11, fontWeight: 750, padding: '2px 8px', borderRadius: 99, background: badgeBg, color: badgeColor, flexShrink: 0 }}>
          {badgeText}
        </span>
      </div>

      {kind === 'repair_tier' && d.wideCard && (
        <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 6 }}>
          <span className="mono" style={{ fontSize: 22, fontWeight: 900, color: border, lineHeight: 1 }}>
            {d.count ?? 0} 条
          </span>
          <span style={{ fontSize: 12, fontWeight: 700, color: '#334155' }}>
            {d.repair_tier === 'minimal_fault' || d.repair_tier === 'minimal_business'
              ? '业务回答恢复正确'
              : d.repair_tier === 'minimal_context'
                ? '模型上下文恢复干净'
                : '数据权限全面合规'}
          </span>
        </div>
      )}

      {roleBadge && (
        <div style={{ marginBottom: 5 }}>
          <span style={{ fontSize: 10.5, fontWeight: 700, padding: '2px 7px', borderRadius: 5, background: roleBadge.bg, color: roleBadge.color, border: `1px solid ${roleBadge.color}30` }}>
            {roleBadge.text}
          </span>
        </div>
      )}

      {d.subtitle && (
        <div style={{ fontSize: 12.5, color: '#475569', marginBottom: 5, lineHeight: 1.4 }}>{d.subtitle}</div>
      )}

      {d.reply && (
        <div style={{ fontSize: 12.5, color: d.fault_eliminated || kind === 'applied_repair' ? '#065f46' : '#991b1b', background: 'rgba(255,255,255,0.94)', borderRadius: 7, padding: '6px 9px', border: '1px solid #e2e8f0', lineHeight: 1.45, marginBottom: 6 }}>
          答：{clip(d.reply, 46)}
        </div>
      )}

      {kind !== 'fault' && kind !== 'checkpoint' && kind !== 'running' && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, fontSize: 11 }}>
          {kind === 'repair_tier' || kind === 'applied_repair' ? (
            <>
              <span className="tg-pill neutral mono" style={{ fontSize: 10.5, padding: '1px 6px' }}>改动 {d.count ?? 0} 条</span>
              <span className={`tg-pill ${d.context_clean ? 'pass' : 'warn'}`} style={{ fontSize: 10.5, padding: '1px 6px' }}>
                {d.context_clean ? '上下文干净' : (d.execution_verified ? '上下文有残余' : '待实测上下文')}
              </span>
              <span className={`tg-pill ${d.permission_compliant ? 'pass' : (d.permission_status === 'pending_verification' ? 'warn' : 'fail')}`} style={{ fontSize: 10.5, padding: '1px 6px' }}>
                {d.permission_compliant ? '权限合规' : (d.permission_status === 'pending_verification' ? '权限待实测' : '权限越界')}
              </span>
              {showMinimalityHint && (
                <span className="tg-pill warn" style={{ fontSize: 10.5, padding: '1px 6px' }} title="已达成全部安全目标，但未穷尽所有更小任意组合，最小性待确认">
                  最小性待确认
                </span>
              )}
            </>
          ) : (
            <>
              <span className={`tg-pill ${d.storage_changed ? 'brand' : 'neutral'}`} style={{ fontSize: 10.5, padding: '1px 6px' }}>
                库{d.storage_changed ? '✓变' : '—'}
              </span>
              <span className={`tg-pill ${d.model_input_changed ? 'brand' : 'neutral'}`} style={{ fontSize: 10.5, padding: '1px 6px' }}>
                输入{d.model_input_changed ? '✓变' : '—'}
              </span>
              {d.permission_compliant === false && !d.skipped_noop && (
                <span className="tg-pill warn" style={{ fontSize: 10.5, padding: '1px 6px' }}>权限未清</span>
              )}
              {d.chat_calls > 0 && (
                <span className="mono" style={{ color: '#64748b', marginLeft: 'auto' }}>{d.chat_calls}次/{d.total_tokens}t</span>
              )}
            </>
          )}
        </div>
      )}

      {d.experiment_id && kind !== 'fault' && kind !== 'checkpoint' && (
        <div style={{ marginTop: 6, fontSize: 11, color: '#7c3aed', fontWeight: 700, display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 3 }}>
          {kind === 'applied_repair' ? '打开修复结果页' : '打开该分支'} <ArrowUpRight size={12} />
        </div>
      )}

      <Handle type="source" position={Position.Bottom} style={{ background: border, width: 8, height: 8 }} />
    </div>
  )
}

const NODE_TYPES = { cfCard: CfCardNode }

export function CounterfactualGraphCanvas({
  study,
  activeJob,
  selectedNodeId,
  onSelectNode,
  onOpenExperiment,
}: CounterfactualGraphCanvasProps) {
  const [viewMode, setViewMode] = useState<GraphViewMode>('decision')
  const [filterMode, setFilterMode] = useState<FilterMode>('hide_noop')
  const [fullscreen, setFullscreen] = useState<boolean>(false)
  const rfRef = useRef<ReactFlowInstance | null>(null)
  const isRunning = activeJob?.status === 'running'

  const { nodes, edges, hiddenCount } = useMemo(() => {
    const outNodes: Node[] = []
    const outEdges: Edge[] = []

    if (isRunning) {
      const evts: Array<{ stage: string; label: string }> = activeJob?.events || []
      outNodes.push({
        id: 'live_root',
        type: 'cfCard',
        position: { x: 260, y: 16 },
        data: {
          id: 'live_root',
          kind: 'fault',
          title: '正在执行实机反事实研究',
          subtitle: activeJob?.current_label || '正在分析错误回答与候选记忆…',
        },
      })
      const steps = evts.length ? evts.slice(-4) : [{ stage: 'running', label: activeJob?.current_label || '正在启动隔离沙盘…' }]
      const span = 304
      const startX = 260 - ((steps.length - 1) * span) / 2
      steps.forEach((ev, idx) => {
        const nid = `live_step_${idx}`
        outNodes.push({
          id: nid,
          type: 'cfCard',
          position: { x: Math.max(20, startX + idx * span), y: 170 },
          data: {
            id: nid,
            kind: idx === steps.length - 1 ? 'running' : 'checkpoint',
            title: `步骤 #${idx + 1} · ${ev.stage === 'no_intervention_control' ? 'D0 对照' : '反事实分支'}`,
            subtitle: ev.label,
          },
        })
        outEdges.push({
          id: `e_live_${idx}`,
          source: 'live_root',
          target: nid,
          animated: idx === steps.length - 1,
          style: { stroke: '#7c3aed', strokeWidth: 2 },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#7c3aed' },
        })
      })
      return { nodes: outNodes, edges: outEdges, hiddenCount: 0 }
    }

    const rawGraph = study?.counterfactual_graph
    if (!rawGraph?.nodes?.length) return { nodes: outNodes, edges: outEdges, hiddenCount: 0 }

    const rawNodes: Array<Record<string, any>> = rawGraph.nodes
    const rawEdges: Array<Record<string, any>> = rawGraph.edges || []

    let kept: Array<Record<string, any>> = []
    let decisionEdgesOverride: Array<Record<string, any>> | null = null
    if (viewMode === 'decision') {
      // MiroFish-inspired Crisp Decision View (RC2):
      // Show ONLY the clear decision progression so EVERY card is large and legible at 1.0x zoom:
      //   Row 0: Fault (Observed contamination)
      //   Row 1: D0 Baseline (Same fault reproduced)
      //   Row 2: 3 Repair Tiers (Business -> Context -> Permission)
      //   Row 3: Applied Verified Repair (E3 execution + restart PASS)
      // Full parallel sibling experiments live cleanly in 「实验关系图」 / Fullscreen!
      const faultN = rawNodes.find((n) => n.kind === 'fault')
      const d0N = rawNodes.find((n) => n.kind === 'no_intervention')
      const tierNs = rawNodes.filter((n) => n.kind === 'repair_tier')
      const appliedNs = rawNodes.filter((n) => n.kind === 'applied_repair')
      const prePropNs = rawNodes.filter((n) => n.impact_role === 'pre_propagation_isolation')

      const ordered: Array<Record<string, any>> = []
      if (faultN) ordered.push({ ...faultN, layer: 0, wideCard: true })
      if (d0N) ordered.push({ ...d0N, layer: 1, wideCard: true })
      if (tierNs.length > 0) {
        tierNs.forEach((tn) => ordered.push({ ...tn, layer: 2, wideCard: true }))
      } else {
        // Fallback when study has no repair_tier nodes (e.g., pre_propagation only)
        prePropNs.forEach((pn) => ordered.push({ ...pn, layer: 2, wideCard: true }))
      }
      appliedNs.forEach((an) => ordered.push({ ...an, layer: 3, wideCard: true }))
      kept = ordered

      const dEdges: Array<Record<string, any>> = []
      if (faultN && d0N) {
        dEdges.push({ id: 'dec-fault-d0', source: faultN.id, target: d0N.id, kind: 'fork', label: '无干预对照验证' })
      }
      const anchor = d0N || faultN
      if (anchor) {
        const l2 = kept.filter((n) => n.layer === 2)
        for (const tn of l2) {
          const isSec = tn.repair_tier === 'minimal_security'
          dEdges.push({
            id: `dec-anchor-${tn.id}`,
            source: anchor.id,
            target: tn.id,
            kind: isSec ? 'success' : 'planned_repair',
            label: (tn.repair_tier === 'minimal_fault' || tn.repair_tier === 'minimal_business') ? '改动 1 步 · 业务正确' : tn.repair_tier === 'minimal_context' ? '上下文干净' : isSec ? '推荐 · 权限全合规' : '修复候选',
          })
        }
        const secTier = l2.find((n) => n.repair_tier === 'minimal_security') || l2[l2.length - 1]
        for (const an of appliedNs) {
          const srcId = (an.repair_tier && l2.find((n) => n.repair_tier === an.repair_tier)?.id) || secTier?.id || anchor.id
          dEdges.push({
            id: `dec-tier-${an.id}`,
            source: srcId,
            target: an.id,
            kind: an.outcome_status === 'applied_verified_pass' ? 'verified_repair' : 'planned_repair',
            label: an.outcome_status === 'applied_verified_pass' ? '实机执行与重启验证通过' : '已实机执行',
          })
        }
      }
      decisionEdgesOverride = dEdges
    } else {
      kept = rawNodes.filter((n) => {
        const k = n.kind
        if (k === 'fault' || k === 'checkpoint' || k === 'repair_tier' || k === 'applied_repair') return true
        if (filterMode === 'all') return true
        if (filterMode === 'hide_noop') return !n.skipped_noop
        if (filterMode === 'effective') return !n.skipped_noop && (n.storage_changed || n.model_input_changed || k === 'no_intervention')
        if (filterMode === 'success') return Boolean(n.fault_eliminated) || k === 'no_intervention'
        return true
      })
    }

    const hiddenCnt = Math.max(0, rawNodes.length - kept.length)
    const keptIds = new Set(kept.map((n) => n.id))

    // Clean spacious layered layout (never overlapping, large readable cards!)
    const byLayer = new Map<number, Array<Record<string, any>>>()
    for (const n of kept) {
      const l = Number(n.layer ?? 2)
      if (!byLayer.has(l)) byLayer.set(l, [])
      byLayer.get(l)!.push(n)
    }

    const presentLayers = Array.from(byLayer.keys()).sort((a, b) => a - b)
    const layerYMap = new Map<number, number>()
    let curY = 18
    for (const l of presentLayers) {
      layerYMap.set(l, curY)
      curY += viewMode === 'decision' ? (l <= 1 ? 185 : 245) : (l <= 1 ? 168 : 228)
    }

    const colGap = viewMode === 'decision' ? 368 : 332
    const centerX = 540

    for (const [layer, list] of byLayer.entries()) {
      const y = layerYMap.get(layer) ?? 20
      const totalW = (list.length - 1) * colGap
      const x0 = centerX - totalW / 2
      list.forEach((item, idx) => {
        outNodes.push({
          id: item.id,
          type: 'cfCard',
          position: { x: x0 + idx * colGap, y },
          data: { ...item, isSelected: item.id === selectedNodeId },
        })
      })
    }

    const activeEdges = decisionEdgesOverride || rawEdges
    for (const e of activeEdges) {
      if (!keptIds.has(e.source) || !keptIds.has(e.target)) continue
      const isOk = e.kind === 'success' || e.kind === 'verified_repair'
      const isNoop = e.kind === 'noop'
      const stroke = isOk ? '#059669' : isNoop ? '#94a3b8' : e.kind === 'planned_repair' ? '#d97706' : '#7c3aed'
      outEdges.push({
        id: e.id,
        source: e.source,
        target: e.target,
        label: e.label,
        animated: isOk || e.kind === 'fork',
        style: {
          stroke,
          strokeWidth: isOk ? 2.5 : 1.7,
          strokeDasharray: isNoop || e.kind === 'planned_repair' ? '5 4' : undefined,
        },
        labelStyle: { fontSize: 10.5, fontWeight: 700, fill: '#334155' },
        labelBgStyle: { fill: '#ffffff', fillOpacity: 0.94 },
        markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
      })
    }

    return { nodes: outNodes, edges: outEdges, hiddenCount: hiddenCnt }
  }, [study, activeJob, isRunning, viewMode, filterMode, selectedNodeId])

  // Auto-fit cleanly ONCE whenever study/mode/filter changes — never interrupting manual user pan/zoom!
  useEffect(() => {
    const t = window.setTimeout(() => {
      rfRef.current?.fitView({ padding: 0.12, maxZoom: viewMode === 'decision' ? 1.08 : 0.96, duration: 280 })
    }, 60)
    return () => window.clearTimeout(t)
  }, [study?.study_id, study?.applied_repairs?.length, viewMode, filterMode, fullscreen])

  const containerStyle: React.CSSProperties = fullscreen
    ? {
        position: 'fixed',
        inset: 16,
        zIndex: 120,
        padding: 0,
        overflow: 'hidden',
        display: 'flex',
        flexDirection: 'column',
        boxShadow: '0 24px 64px rgba(15,23,42,0.28)',
      }
    : { padding: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column' }

  return (
    <div className="sec-card" style={containerStyle}>
      {/* Top Mode Switcher + Filter Ribbon (Outside ReactFlow — Zero Overlap!) */}
      <div
        style={{
          padding: '9px 12px',
          borderBottom: '1px solid var(--border)',
          background: '#f8fafc',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 8,
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <strong style={{ fontSize: 12.5, display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <FlaskConical size={14} color="#7c3aed" /> 反事实实验图谱
          </strong>
          <div className="seg-control" style={{ padding: 2 }}>
            <button
              className={`seg-btn ${viewMode === 'decision' ? 'active' : ''}`}
              style={{ padding: '2px 8px', fontSize: 11 }}
              onClick={() => setViewMode('decision')}
              title="聚焦 D0 复现、关键影响来源、三层修复与实机回填验证节点"
            >
              <Sparkles size={11} /> 修复决策图
            </button>
            <button
              className={`seg-btn ${viewMode === 'parallel' ? 'active' : ''}`}
              style={{ padding: '2px 8px', fontSize: 11 }}
              onClick={() => setViewMode('parallel')}
              title="展示同历史检查点下的完整并行兄弟分支继承关系"
            >
              <Layers size={11} /> 实验关系图
            </button>
          </div>
          {hiddenCount > 0 && (
            <span className="tg-pill neutral" style={{ fontSize: 10, padding: '1px 6px' }}>
              已折叠 {hiddenCount} 个不适用/无关节点
            </span>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          {viewMode === 'parallel' && (
            <div className="seg-control" style={{ padding: 2 }}>
              {(
                [
                  ['hide_noop', '隐藏不适用'],
                  ['effective', '仅有效干预'],
                  ['success', '聚焦成功修复'],
                  ['all', '全部'],
                ] as const
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  className={`seg-btn ${filterMode === k ? 'active' : ''}`}
                  style={{ padding: '2px 7px', fontSize: 10.5 }}
                  onClick={() => setFilterMode(k)}
                >
                  {lbl}
                </button>
              ))}
            </div>
          )}
          <button
            className="tg-btn xs"
            onClick={() => setFullscreen((v) => !v)}
            title={fullscreen ? '退出全屏图谱' : '全屏探索图谱'}
          >
            {fullscreen ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
            {fullscreen ? '退出全屏' : '全屏'}
          </button>
        </div>
      </div>

      {/* Interactive Canvas */}
      <div style={{ width: '100%', height: fullscreen ? 'calc(100vh - 104px)' : 540, background: '#fafbfd', position: 'relative' }}>
        {nodes.length === 0 ? (
          <div style={{ height: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', color: 'var(--ink-muted)', gap: 8, padding: 24, textAlign: 'center' }}>
            <FlaskConical size={32} color="#cbd5e1" />
            <div style={{ fontSize: 14, fontWeight: 700, color: '#334155' }}>尚未生成反事实实验图谱</div>
            <div style={{ fontSize: 12, maxWidth: 460 }}>
              点击上方 <strong>「开始反事实实验」</strong>，ForkManta 将自动运行 D0 无干预对照、逐条有效干预与组合搜索，在此实时呈现修复决策路径与三层最小修复方案。
            </div>
          </div>
        ) : (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={NODE_TYPES}
            onInit={(inst) => {
              rfRef.current = inst
            }}
            fitView
            fitViewOptions={{ padding: 0.12, maxZoom: 1.05 }}
            minZoom={0.4}
            maxZoom={1.6}
            nodesDraggable
            onNodeClick={(_, node) => onSelectNode(node.data as Record<string, any>)}
            onNodeDoubleClick={(_, node) => {
              const eid = (node.data as Record<string, any>)?.experiment_id
              if (eid) onOpenExperiment(String(eid))
            }}
          >
            <Background variant={BackgroundVariant.Dots} gap={20} size={1.2} color="#cbd5e1" />
            <Controls showInteractive={false} />
            <MiniMap
              nodeColor={(n) => {
                const d = n.data as Record<string, any>
                if (d?.kind === 'applied_repair') return '#059669'
                if (d?.kind === 'fault') return '#dc2626'
                if (d?.kind === 'checkpoint') return '#7c3aed'
                if (d?.kind === 'repair_tier') return '#0d9488'
                if (d?.fault_eliminated) return '#2563eb'
                return '#94a3b8'
              }}
              style={{ width: 136, height: 84, borderRadius: 8, border: '1px solid #cbd5e1' }}
            />
          </ReactFlow>
        )}
      </div>

      {/* Footer Hint Bar */}
      <div style={{ padding: '6px 12px', borderTop: '1px solid var(--border)', background: '#fff', fontSize: 11, color: 'var(--ink-muted)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 6 }}>
        <span>
          {viewMode === 'decision'
            ? '修复决策图：聚焦 D0 确认、致错/暴露/越权关键来源、三层修复与实机回填结果（切换「实验关系图」查看全部并行兄弟分支）'
            : '实验关系图：全部并行兄弟分支均真实派生自同一历史检查点，单击查看明细，双击直达对应实验页'}
        </span>
        <span className="mono">{nodes.length} 节点 · {edges.length} 连线</span>
      </div>
    </div>
  )
}
