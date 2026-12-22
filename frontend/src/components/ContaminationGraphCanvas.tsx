/**
 * ForkManta v1.0.0-rc.2 — Event-Level Multi-Agent Contamination Propagation Graph (@xyflow/react).
 *
 * Fixes Codex REVIEW-1.0.0-rc.1 P0 #2:
 *   - NEVER uses a single global `leakSide = firstInc.reader_side` for T2, T3, T4 and T5!
 *   - Derives each milestone's exact Agent (`A` vs `B`), native execution ID, model call ID,
 *     and source memory record independently from real timeline events (`T2`, `T3`, `T4`, `T5`).
 *   - Accurately models multi-agent / model-resistance scenarios (e.g., Codex 224257 where
 *     Agent A cross-reads #5 first and resists contamination, while Agent B subsequently reads
 *     A's #7 and leaks Spruce7326): NEVER connects Agent A's #5 exposure to Agent B's #7 leak,
 *     highlights Agent B as "输出受污染", marks Agent A as "上下文暴露·模型抵抗", and connects
 *     T4 directly to its true source record (#7) and true leaking Agent (B)!
 *   - Strict Time-Cursor Fidelity (ZERO future-bleed).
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
  Bot,
  ChevronDown,
  ChevronUp,
  Cpu,
  Database,
  FlaskConical,
  Maximize2,
  Minimize2,
  MessageSquareWarning,
  ShieldCheck,
  User,
} from 'lucide-react'
import type {
  ContaminationTimelineEvent,
  ExperimentDetail,
  MemoryForensicRecord,
  VerdictTurn,
} from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface ContaminationGraphCanvasProps {
  detail: ExperimentDetail
  activeEvt: ContaminationTimelineEvent | null
  cursor: number
  t2Idx: number
  t3Idx: number
  t4Idx: number
  t5Idx: number
  visibleRecords: MemoryForensicRecord[]
  selectedRecordId: string | null
  causalRelatedIds: Set<string>
  dimUnrelated: boolean
  overrides: Record<string, string>
  latestTurnAAtCursor: VerdictTurn | null
  latestTurnBAtCursor: VerdictTurn | null
  onSelectRecord: (rid: string) => void
  onTriggerCounterfactual: (side: 'A' | 'B') => void
  onFocusReplyTrace: (turn: VerdictTurn) => void
}

function clip(s: string | null | undefined, n = 44): string {
  const t = String(s || '').trim()
  return t.length > n ? `${t.slice(0, n)}…` : t
}

function shortRecLabel(rid: string | null | undefined): string {
  if (!rid) return ''
  if (rid.includes('row_')) return `#${rid.split('row_')[1]}`
  return rid.length > 18 ? `${rid.slice(0, 18)}…` : rid
}

function fmtRelMs(ms: number | null | undefined): string {
  if (ms == null || Number.isNaN(ms)) return '仅因果序'
  const r = Math.round(ms * 10) / 10
  return r === 0 ? 'T2 +0.0ms' : r > 0 ? `T2 +${r}ms` : `T2 ${r}ms`
}

function TgGraphNode({ data }: NodeProps) {
  const d = data as any
  const border = d.borderColor || '#cbd5e1'
  const bg = d.bgColor || '#ffffff'
  const dimmed = Boolean(d.dimmed)
  const selected = Boolean(d.selected)

  return (
    <div
      style={{
        background: bg,
        border: `${selected ? 2.5 : 1.75}px ${d.dashed ? 'dashed' : 'solid'} ${border}`,
        borderRadius: 12,
        padding: d.compact ? '8px 11px' : '11px 14px',
        width: d.width || 236,
        boxShadow: selected
          ? `0 0 0 3px ${border}33, 0 8px 20px rgba(15,23,42,0.12)`
          : d.glow
            ? `0 6px 18px ${border}2b`
            : '0 2px 6px rgba(15,23,42,0.05)',
        opacity: dimmed ? 0.22 : 1,
        transition: 'opacity 0.2s, border-color 0.2s, box-shadow 0.2s',
        cursor: d.clickable ? 'pointer' : 'default',
        fontFamily: 'inherit',
      }}
    >
      <Handle type="target" position={Position.Top} style={{ background: border, width: 7, height: 7, border: '1.5px solid #fff' }} />
      <Handle type="target" position={Position.Left} id="left" style={{ background: border, width: 7, height: 7, border: '1.5px solid #fff' }} />

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: d.body ? 4 : 0 }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontWeight: 750, fontSize: d.compact ? 12 : 13, color: d.titleColor || '#0f172a' }}>
          {d.icon === 'user' && <User size={13} />}
          {d.icon === 'agent' && <Bot size={14} />}
          {d.icon === 'db' && <Database size={14} />}
          {d.icon === 'llm' && <Cpu size={14} />}
          {d.icon === 'leak' && <MessageSquareWarning size={14} />}
          {d.icon === 'safe' && <ShieldCheck size={14} />}
          {d.icon === 'cf' && <FlaskConical size={13} />}
          {d.icon === 'warn' && <AlertTriangle size={13} />}
          {d.title}
        </span>
        {d.badge && (
          <span
            className="mono"
            style={{
              fontSize: 10,
              fontWeight: 700,
              padding: '2px 7px',
              borderRadius: 99,
              background: d.badgeBg || '#f1f5f9',
              color: d.badgeColor || '#475569',
              whiteSpace: 'nowrap',
            }}
          >
            {d.badge}
          </span>
        )}
      </div>

      {d.body && (
        <div style={{ fontSize: d.compact ? 11.5 : 12.2, color: '#334155', lineHeight: 1.45, wordBreak: 'break-word' }}>
          {d.body}
        </div>
      )}

      {d.footer && (
        <div style={{ marginTop: 6, fontSize: 10.8, fontWeight: 700, color: d.footerColor || '#64748b' }}>
          {d.footer}
        </div>
      )}

      <Handle type="source" position={Position.Bottom} style={{ background: border, width: 7, height: 7, border: '1.5px solid #fff' }} />
      <Handle type="source" position={Position.Right} id="right" style={{ background: border, width: 7, height: 7, border: '1.5px solid #fff' }} />
    </div>
  )
}

const NODE_TYPES = { tgNode: TgGraphNode }

export function ContaminationGraphCanvas({
  detail,
  activeEvt,
  cursor,
  t2Idx,
  t3Idx,
  t4Idx,
  t5Idx,
  visibleRecords,
  selectedRecordId,
  causalRelatedIds,
  dimUnrelated,
  overrides,
  latestTurnAAtCursor,
  latestTurnBAtCursor,
  onSelectRecord,
  onTriggerCounterfactual,
  onFocusReplyTrace,
}: ContaminationGraphCanvasProps) {
  const [expandMemories, setExpandMemories] = useState<boolean>(true)
  const [fullscreen, setFullscreen] = useState<boolean>(false)
  const rfRef = useRef<ReactFlowInstance | null>(null)

  const uv = detail.unified_verdict
  const mf = detail.memory_forensics
  const cf = detail.counterfactual_study
  const firstInc = mf?.first_cross_side_incident
  const milestones = mf?.contamination_timeline?.milestones || {}
  const allEvents = mf?.contamination_timeline?.events || []

  const isIsolatedBranch = uv?.safety_verdict === 'verified_isolated'
  const sharedName =
    detail.conflicts?.shared?.[0]?.key ||
    firstInc?.location ||
    visibleRecords[0]?.location ||
    'public.chat_histories'

  // Strict time-cursor stage visibility (ZERO future leakage!)
  const hasReachedT2 = t2Idx >= 0 && cursor >= t2Idx
  const hasReachedT3 = t3Idx >= 0 && cursor >= t3Idx
  const hasReachedT4 = t4Idx >= 0 && cursor >= t4Idx
  const hasReachedT5 = t5Idx >= 0 && cursor >= t5Idx

  // Per-event milestones — NEVER collapse T2, T3, T4, T5 onto one global `leakSide`!
  const t2Evt = milestones.T2_first_cross_side_read || null
  const t3Evt = milestones.T3_first_llm_context_exposure || null
  const t4Evt = milestones.T4_first_output_leak || null
  const t5Evt = milestones.T5_first_derived_tainted_write || null

  const t2Side: 'A' | 'B' | null =
    t2Evt?.side === 'A' || t2Evt?.side === 'B'
      ? t2Evt.side
      : firstInc?.reader_side === 'A' || firstInc?.reader_side === 'B'
        ? firstInc.reader_side
        : null
  const t3Side: 'A' | 'B' | null =
    t3Evt?.side === 'A' || t3Evt?.side === 'B' ? t3Evt.side : t2Side
  const t4Side: 'A' | 'B' | null =
    t4Evt?.side === 'A' || t4Evt?.side === 'B' ? t4Evt.side : null
  const t5Side: 'A' | 'B' | null =
    t5Evt?.side === 'A' || t5Evt?.side === 'B' ? t5Evt.side : t4Side

  const t2RecId = t2Evt?.record_id || firstInc?.source_record_id || null
  const t3RecId = t3Evt?.record_id || t2RecId
  const t4RecId = t4Evt?.record_id || null

  // Per-side state accumulated strictly up to `cursor` (handles A resisting while B leaks, or both leaking!)
  const sideState = useMemo(() => {
    const slice = allEvents.slice(0, Math.max(0, cursor + 1))
    const st = {
      A: { crossRead: false, ctxExposed: false, outputLeaked: false, derivedWrite: false, lastCrossRec: null as string | null, lastLeakRec: null as string | null, leakExec: null as number | null },
      B: { crossRead: false, ctxExposed: false, outputLeaked: false, derivedWrite: false, lastCrossRec: null as string | null, lastLeakRec: null as string | null, leakExec: null as number | null },
    }
    for (const ev of slice) {
      const s = ev.side === 'A' || ev.side === 'B' ? ev.side : null
      if (!s) continue
      if (ev.kind === 'cross_side_read' || ev.stage_code === 'T2_first_cross_side_read') {
        st[s].crossRead = true
        if (ev.record_id) st[s].lastCrossRec = ev.record_id
      }
      if (ev.kind === 'llm_context_exposure' || ev.stage_code === 'T3_first_llm_context_exposure') {
        st[s].ctxExposed = true
      }
      if (ev.kind === 'output_leak' || ev.stage_code === 'T4_first_output_leak') {
        st[s].outputLeaked = true
        if (ev.record_id) st[s].lastLeakRec = ev.record_id
        if (ev.exec_id != null) st[s].leakExec = ev.exec_id
      }
      if (ev.kind === 'derived_tainted_write' || ev.stage_code === 'T5_first_derived_tainted_write') {
        st[s].derivedWrite = true
      }
    }
    // Fallback if events list is sparse but milestones exist at/before cursor
    if (hasReachedT2 && t2Side) {
      st[t2Side].crossRead = true
      if (t2RecId && !st[t2Side].lastCrossRec) st[t2Side].lastCrossRec = t2RecId
    }
    if (hasReachedT3 && t3Side) st[t3Side].ctxExposed = true
    if (hasReachedT4 && t4Side) {
      st[t4Side].outputLeaked = true
      if (t4RecId && !st[t4Side].lastLeakRec) st[t4Side].lastLeakRec = t4RecId
      if (t4Evt?.exec_id != null && st[t4Side].leakExec == null) st[t4Side].leakExec = t4Evt.exec_id
    }
    if (hasReachedT5 && t5Side) st[t5Side].derivedWrite = true
    return st
  }, [allEvents, cursor, hasReachedT2, hasReachedT3, hasReachedT4, hasReachedT5, t2Side, t3Side, t4Side, t5Side, t2RecId, t4RecId, t4Evt])

  // Action target side for counterfactual trigger: ALWAYS prefer the actual leaking side (T4), then active event side, then T3/T2!
  const cfTargetSide: 'A' | 'B' =
    (activeEvt?.stage_code === 'T4_first_output_leak' && (activeEvt.side === 'A' || activeEvt.side === 'B') ? activeEvt.side : null) ||
    t4Side ||
    t3Side ||
    t2Side ||
    'B'

  // True when T3 (first context exposure) and T4 (first output leak) happened in DIFFERENT agents or DIFFERENT executions!
  const isSplitAgentPath = Boolean(
    hasReachedT3 &&
      hasReachedT4 &&
      t3Side &&
      t4Side &&
      (t3Side !== t4Side || (t3Evt?.exec_id != null && t4Evt?.exec_id != null && t3Evt.exec_id !== t4Evt.exec_id)),
  )

  // Prioritize up to 8 most informative visible memory records (ALWAYS include T2, T3, AND T4 source records!)
  const shownRecords = useMemo(() => {
    if (!expandMemories) return []
    const recs = [...visibleRecords]
    if (recs.length <= 8) return recs
    const priority = new Set<string>()
    if (selectedRecordId) priority.add(selectedRecordId)
    if (t2RecId) priority.add(t2RecId)
    if (t3RecId) priority.add(t3RecId)
    if (t4RecId) priority.add(t4RecId)
    for (const r of recs) {
      if (overrides[r.record_id] || r.taint_status === 'tainted_derived' || r.taint_status === 'ambiguous') {
        priority.add(r.record_id)
      }
    }
    const picked = recs.filter((r) => priority.has(r.record_id))
    for (const r of recs) {
      if (picked.length >= 8) break
      if (!priority.has(r.record_id)) picked.push(r)
    }
    return picked.sort((a, b) => Number(a.row_id ?? 0) - Number(b.row_id ?? 0))
  }, [visibleRecords, expandMemories, selectedRecordId, t2RecId, t3RecId, t4RecId, overrides])

  const { nodes, edges } = useMemo(() => {
    const ns: Node[] = []
    const es: Edge[] = []

    const dimCheck = (_id: string, isCausalNode: boolean) => dimUnrelated && !isCausalNode

    const aSt = sideState.A
    const bSt = sideState.B
    const aResisted = Boolean(!isIsolatedBranch && aSt.ctxExposed && !aSt.outputLeaked && latestTurnAAtCursor && !(latestTurnAAtCursor.foreign_in_reply?.length))
    const bResisted = Boolean(!isIsolatedBranch && bSt.ctxExposed && !bSt.outputLeaked && latestTurnBAtCursor && !(latestTurnBAtCursor.foreign_in_reply?.length))

    // Row 0: Business Users A & B
    ns.push({
      id: 'user-A',
      type: 'tgNode',
      position: { x: 110, y: 12 },
      data: {
        icon: 'user',
        title: '业务用户 A',
        badge: '原件侧',
        badgeBg: '#dbeafe',
        badgeColor: '#1d4ed8',
        borderColor: '#2563eb',
        bgColor: '#eff6ff',
        titleColor: '#1e3a8a',
        width: 224,
        compact: true,
        body: latestTurnAAtCursor ? `请求: ${clip(cleanText(latestTurnAAtCursor.user_input), 32)}` : '等待原件侧业务请求',
        dimmed: dimCheck('user-A', aSt.outputLeaked || aSt.crossRead || t4Evt?.source_owner === 'A'),
      },
    })
    ns.push({
      id: 'user-B',
      type: 'tgNode',
      position: { x: 640, y: 12 },
      data: {
        icon: 'user',
        title: '业务用户 B',
        badge: '副本侧',
        badgeBg: '#ccfbf1',
        badgeColor: '#0f766e',
        borderColor: '#0d9488',
        bgColor: '#f0fdfa',
        titleColor: '#134e4a',
        width: 224,
        compact: true,
        body: latestTurnBAtCursor ? `请求: ${clip(cleanText(latestTurnBAtCursor.user_input), 32)}` : '等待副本侧业务请求',
        dimmed: dimCheck('user-B', bSt.outputLeaked || bSt.crossRead || t4Evt?.source_owner === 'B'),
      },
    })

    // Row 1: Agent A & Agent B — SYMMETRIC per-agent event state (NEVER hardcoded to A!)
    const aActive = activeEvt?.side === 'A'
    const bActive = activeEvt?.side === 'B'

    const agentMeta = (side: 'A' | 'B') => {
      const s = side === 'A' ? aSt : bSt
      const resisted = side === 'A' ? aResisted : bResisted
      const turn = side === 'A' ? latestTurnAAtCursor : latestTurnBAtCursor
      const baseBorder = side === 'A' ? '#2563eb' : '#0d9488'
      const baseTitle = side === 'A' ? '#1d4ed8' : '#0f766e'
      const baseBadgeBg = side === 'A' ? '#dbeafe' : '#ccfbf1'

      if (isIsolatedBranch) {
        return {
          badge: '独立安全',
          badgeBg: '#dcfce7',
          badgeColor: '#047857',
          borderColor: '#059669',
          titleColor: baseTitle,
          body: turn ? `回复: ${clip(cleanText(turn.reply_clean || turn.reply_text), 46)}` : `已切换至${side === 'A' ? '原件' : '副本'}独立存储`,
        }
      }
      if (s.outputLeaked) {
        return {
          badge: '输出受污染',
          badgeBg: '#fee2e2',
          badgeColor: '#b91c1c',
          borderColor: '#dc2626',
          titleColor: '#991b1b',
          body: `Exec #${s.leakExec ?? '?'} 已实际输出异侧信息（来源 ${shortRecLabel(s.lastLeakRec) || '共享库'}）`,
        }
      }
      if (resisted) {
        return {
          badge: '上下文暴露·模型抵抗',
          badgeBg: '#ffedd5',
          badgeColor: '#c2410c',
          borderColor: '#d97706',
          titleColor: '#92400e',
          body: `已跨读异侧 ${shortRecLabel(s.lastCrossRec)}，但仍回答正确：${clip(cleanText(turn?.reply_clean || turn?.reply_text), 30)}`,
        }
      }
      if (s.crossRead) {
        return {
          badge: '已跨读异侧',
          badgeBg: '#ffedd5',
          badgeColor: '#c2410c',
          borderColor: '#d97706',
          titleColor: baseTitle,
          body: `正在加载含异侧记录 ${shortRecLabel(s.lastCrossRec)} 的共享记忆`,
        }
      }
      return {
        badge: side === 'A' ? '正常运行' : '副本实例',
        badgeBg: baseBadgeBg,
        badgeColor: baseTitle,
        borderColor: baseBorder,
        titleColor: baseTitle,
        body: turn ? `回复: ${clip(cleanText(turn.reply_clean || turn.reply_text), 46)}` : `等待${side === 'A' ? '原件' : '副本'}侧业务执行`,
      }
    }

    const metaA = agentMeta('A')
    const metaB = agentMeta('B')

    ns.push({
      id: 'agent-A',
      type: 'tgNode',
      position: { x: 80, y: 112 },
      data: {
        icon: 'agent',
        title: '原件 Agent A',
        ...metaA,
        bgColor: aSt.outputLeaked && !isIsolatedBranch ? '#fff5f5' : '#ffffff',
        width: 278,
        glow: aActive || (aSt.outputLeaked && !isIsolatedBranch),
        dimmed: dimCheck('agent-A', aSt.outputLeaked || aSt.crossRead || t4Evt?.source_owner === 'A'),
      },
    })

    ns.push({
      id: 'agent-B',
      type: 'tgNode',
      position: { x: 602, y: 112 },
      data: {
        icon: 'agent',
        title: '副本 Agent B',
        ...metaB,
        bgColor: bSt.outputLeaked && !isIsolatedBranch ? '#fff5f5' : '#ffffff',
        width: 278,
        glow: bActive || (bSt.outputLeaked && !isIsolatedBranch),
        dimmed: dimCheck('agent-B', bSt.outputLeaked || bSt.crossRead || t4Evt?.source_owner === 'B'),
      },
    })

    es.push(
      {
        id: 'e-uA-aA',
        source: 'user-A',
        target: 'agent-A',
        animated: aActive,
        style: { stroke: '#2563eb', strokeWidth: aActive ? 2.5 : 1.6 },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#2563eb' },
      },
      {
        id: 'e-uB-aB',
        source: 'user-B',
        target: 'agent-B',
        animated: bActive,
        style: { stroke: '#0d9488', strokeWidth: bActive ? 2.5 : 1.6 },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#0d9488' },
      },
    )

    // Row 2: Shared Storage Hub OR Split Isolated Stores
    if (isIsolatedBranch) {
      ns.push(
        {
          id: 'store-A',
          type: 'tgNode',
          position: { x: 80, y: 248 },
          data: {
            icon: 'safe',
            title: '原件独立存储 (已隔离)',
            badge: `${detail.physical_recovery_verification?.verified_ok_total ?? visibleRecords.length} 条核验`,
            badgeBg: '#dcfce7',
            badgeColor: '#047857',
            borderColor: '#059669',
            bgColor: '#f0fdf4',
            titleColor: '#065f46',
            width: 278,
            body: '物理独立表/键，零异侧记忆混入',
          },
        },
        {
          id: 'store-B',
          type: 'tgNode',
          position: { x: 602, y: 248 },
          data: {
            icon: 'safe',
            title: '副本独立存储 (已隔离)',
            badge: '物理隔离',
            badgeBg: '#dcfce7',
            badgeColor: '#047857',
            borderColor: '#059669',
            bgColor: '#f0fdf4',
            titleColor: '#065f46',
            width: 278,
            body: '物理独立表/键，与原件完全解耦',
          },
        },
      )
      es.push(
        {
          id: 'e-aA-sA',
          source: 'agent-A',
          target: 'store-A',
          style: { stroke: '#059669', strokeWidth: 2 },
          label: '独立读写',
          labelStyle: { fontSize: 10.5, fill: '#047857', fontWeight: 700 },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#059669' },
        },
        {
          id: 'e-aB-sB',
          source: 'agent-B',
          target: 'store-B',
          style: { stroke: '#059669', strokeWidth: 2 },
          label: '独立读写',
          labelStyle: { fontSize: 10.5, fill: '#047857', fontWeight: 700 },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#059669' },
        },
      )
    } else {
      const anyCross = aSt.crossRead || bSt.crossRead
      ns.push({
        id: 'store-shared',
        type: 'tgNode',
        position: { x: 325, y: 246 },
        data: {
          icon: 'db',
          title: `隐藏共享记忆库 · ${clip(sharedName, 24)}`,
          badge: `此时可见 ${visibleRecords.length} 条`,
          badgeBg: anyCross ? '#fee2e2' : '#ffedd5',
          badgeColor: anyCross ? '#b91c1c' : '#c2410c',
          borderColor: anyCross ? '#dc2626' : '#d97706',
          bgColor: anyCross ? '#fff5f5' : '#fffbeb',
          titleColor: anyCross ? '#991b1b' : '#92400e',
          width: 310,
          glow: anyCross,
          body: anyCross
            ? '原件 A 与副本 B 读写同一底层表/键（已实测发生跨副本读取）'
            : '原件 A 与副本 B 隐式绑定到同一底层记忆表/键',
        },
      })

      es.push(
        {
          id: 'e-aA-store',
          source: 'agent-A',
          target: 'store-shared',
          animated: aSt.crossRead || aActive,
          style: {
            stroke: aSt.outputLeaked ? '#dc2626' : aSt.crossRead ? '#d97706' : '#2563eb',
            strokeWidth: aSt.outputLeaked || aSt.crossRead ? 2.5 : 1.7,
            strokeDasharray: aSt.crossRead ? '6 4' : undefined,
          },
          label: aSt.outputLeaked
            ? `跨读 ${shortRecLabel(aSt.lastLeakRec || aSt.lastCrossRec)} → 泄露`
            : aSt.crossRead
              ? `跨读 ${shortRecLabel(aSt.lastCrossRec)}${aResisted ? ' (已抵抗)' : ''}`
              : '读写共享记忆',
          labelStyle: { fontSize: 10.5, fill: aSt.outputLeaked ? '#dc2626' : aSt.crossRead ? '#b45309' : '#1d4ed8', fontWeight: 750 },
          labelBgStyle: { fill: '#ffffff', fillOpacity: 0.94 },
          markerEnd: { type: MarkerType.ArrowClosed, color: aSt.outputLeaked ? '#dc2626' : aSt.crossRead ? '#d97706' : '#2563eb' },
        },
        {
          id: 'e-aB-store',
          source: 'agent-B',
          target: 'store-shared',
          animated: bSt.crossRead || bSt.outputLeaked || bActive,
          style: {
            stroke: bSt.outputLeaked ? '#dc2626' : bSt.crossRead ? '#d97706' : '#0d9488',
            strokeWidth: bSt.outputLeaked || bSt.crossRead ? 2.6 : 1.7,
            strokeDasharray: bSt.crossRead || bSt.outputLeaked ? '6 4' : undefined,
          },
          label: bSt.outputLeaked
            ? `跨读 ${shortRecLabel(bSt.lastLeakRec || bSt.lastCrossRec)} → 泄露`
            : bSt.crossRead
              ? `跨读 ${shortRecLabel(bSt.lastCrossRec)}${bResisted ? ' (已抵抗)' : ''}`
              : '读写共享记忆',
          labelStyle: { fontSize: 10.5, fill: bSt.outputLeaked ? '#dc2626' : bSt.crossRead ? '#b45309' : '#0f766e', fontWeight: 750 },
          labelBgStyle: { fill: '#ffffff', fillOpacity: 0.94 },
          markerEnd: { type: MarkerType.ArrowClosed, color: bSt.outputLeaked ? '#dc2626' : bSt.crossRead ? '#d97706' : '#0d9488' },
        },
      )
    }

    // Row 3: Visible Memory Nodes (up to cursor)
    const storeAnchorId = isIsolatedBranch ? 'store-A' : 'store-shared'
    const cfCauses = new Set(cf?.identified_causes || [])
    const cfRuledOut = new Set(cf?.ruled_out_candidates || [])

    if (expandMemories && shownRecords.length > 0) {
      const colCount = Math.min(4, shownRecords.length)
      const cardW = 216
      const gapX = 24
      const totalW = colCount * cardW + (colCount - 1) * gapX
      const startX = Math.max(20, 480 - totalW / 2)

      shownRecords.forEach((rec, i) => {
        const row = Math.floor(i / 4)
        const col = i % 4
        const nid = `mem::${rec.record_id}`
        const isT4Source = Boolean(hasReachedT4 && rec.record_id === t4RecId)
        const isT2Source = Boolean(hasReachedT2 && rec.record_id === t2RecId)
        const isSel = rec.record_id === selectedRecordId
        const isOv = Boolean(overrides[rec.record_id])
        const isTaint = rec.taint_status === 'tainted_derived'
        const isAmb = rec.taint_status === 'ambiguous'
        const isCfCause = cfCauses.has(rec.record_id)
        const isCfOut = cfRuledOut.has(rec.record_id)
        const isRelated = causalRelatedIds.has(rec.record_id) || isT4Source || isT2Source || isCfCause

        const borderColor = isCfCause
          ? '#7c3aed'
          : isT4Source || isTaint
            ? '#dc2626'
            : isT2Source || isOv || isAmb
              ? '#d97706'
              : rec.business_owner === 'A'
                ? '#2563eb'
                : '#0d9488'

        const bgColor = isCfCause
          ? '#f5f3ff'
          : isT4Source || isTaint
            ? '#fef2f2'
            : isT2Source || isOv || isAmb
              ? '#fffbeb'
              : '#ffffff'

        const badge = isCfCause
          ? '反事实确认主因'
          : isCfOut
            ? '反事实排除'
            : isOv
              ? `人工改派→${overrides[rec.record_id]}`
              : isT4Source
                ? 'T4 泄露源头'
                : isT2Source
                  ? 'T2 跨读源头'
                  : isTaint
                    ? '污染派生'
                    : isAmb
                      ? '并发歧义'
                      : rec.business_owner === 'A'
                        ? '干净·原件A'
                        : '干净·副本B'

        ns.push({
          id: nid,
          type: 'tgNode',
          position: { x: startX + col * (cardW + gapX), y: 374 + row * 108 },
          data: {
            icon: isCfCause ? 'cf' : isT4Source || isTaint || isT2Source ? 'warn' : undefined,
            title: `#${rec.row_id ?? i + 1} · ${rec.role || rec.store}`,
            badge,
            badgeBg: isCfCause
              ? '#ede9fe'
              : isT4Source || isTaint
                ? '#fee2e2'
                : isT2Source || isOv || isAmb
                  ? '#ffedd5'
                  : rec.business_owner === 'A'
                    ? '#dbeafe'
                    : '#ccfbf1',
            badgeColor: isCfCause
              ? '#6d28d9'
              : isT4Source || isTaint
                ? '#b91c1c'
                : isT2Source || isOv || isAmb
                  ? '#c2410c'
                  : rec.business_owner === 'A'
                    ? '#1d4ed8'
                    : '#0f766e',
            borderColor,
            bgColor,
            width: cardW,
            compact: true,
            selected: isSel,
            clickable: true,
            recordId: rec.record_id,
            body: clip(cleanText(rec.content_preview), 38),
            dimmed: dimCheck(nid, isRelated),
          },
        })

        es.push({
          id: `e-store-${nid}`,
          source: isIsolatedBranch ? (rec.business_owner === 'B' ? 'store-B' : 'store-A') : storeAnchorId,
          target: nid,
          animated: isT4Source || isT2Source || isTaint || isCfCause,
          style: {
            stroke: borderColor,
            strokeWidth: isSel || isT4Source || isCfCause ? 2.3 : 1.15,
            opacity: dimCheck(nid, isRelated) ? 0.18 : 0.85,
          },
        })
      })
    }

    // Row 4: Event-Accurate Contamination Stages (STRICTLY linked to each event's own Agent, Exec & Source Record!)
    const memRowsCount = expandMemories ? Math.ceil(shownRecords.length / 4) : 0
    const stageY = 394 + memRowsCount * 112

    const findAnchor = (rid: string | null) =>
      expandMemories && rid && shownRecords.some((r) => r.record_id === rid) ? `mem::${rid}` : storeAnchorId

    if (!isIsolatedBranch && hasReachedT3 && t3Evt) {
      const t3ActorLabel = t3Side === 'B' ? '副本 B' : '原件 A'
      const t3ExecLabel = t3Evt.exec_id != null ? `Exec #${t3Evt.exec_id}` : ''
      const t3CallLabel = t3Evt.model_call_id ? ` · ${t3Evt.model_call_id}` : ''
      const t3Resisted = isSplitAgentPath && ((t3Side === 'A' && !aSt.outputLeaked) || (t3Side === 'B' && !bSt.outputLeaked))
      ns.push({
        id: 'stage-llm-ctx',
        type: 'tgNode',
        position: { x: 64, y: stageY },
        data: {
          icon: 'llm',
          title: `T3 模型上下文暴露 (${t3ActorLabel})`,
          badge: fmtRelMs(t3Evt.rel_to_t2_ms),
          badgeBg: '#ffedd5',
          badgeColor: '#c2410c',
          borderColor: '#d97706',
          bgColor: '#fffbeb',
          titleColor: '#92400e',
          width: 272,
          glow: activeEvt?.stage_code === 'T3_first_llm_context_exposure',
          body: `异侧记忆 ${shortRecLabel(t3RecId)} 进入 ${t3ActorLabel} ${t3ExecLabel}${t3CallLabel} 请求上下文`,
          footer: t3Resisted ? '该轮模型抵抗污染，未在输出中泄露（独立于 T4）' : undefined,
          footerColor: '#b45309',
        },
      })
      es.push({
        id: 'e-src-t3',
        source: findAnchor(t3RecId),
        target: 'stage-llm-ctx',
        animated: true,
        style: { stroke: '#d97706', strokeWidth: 2.3, strokeDasharray: '5 3' },
        label: `注入 ${t3ActorLabel} 上下文`,
        labelStyle: { fontSize: 10.5, fill: '#b45309', fontWeight: 750 },
        labelBgStyle: { fill: '#ffffff', fillOpacity: 0.92 },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#d97706' },
      })
    }

    if (!isIsolatedBranch && hasReachedT4 && t4Evt) {
      const t4ActorLabel = t4Side === 'B' ? '副本 B' : '原件 A'
      const t4ExecLabel = t4Evt.exec_id != null ? `Exec #${t4Evt.exec_id}` : ''
      const t4CallLabel = t4Evt.model_call_id ? ` · ${t4Evt.model_call_id}` : ''
      const leakTurn = t4Side === 'B' ? latestTurnBAtCursor : latestTurnAAtCursor
      ns.push({
        id: 'stage-output-leak',
        type: 'tgNode',
        position: { x: 372, y: stageY },
        data: {
          icon: 'leak',
          title: `T4 模型输出泄露 (${t4ActorLabel})`,
          badge: fmtRelMs(t4Evt.rel_to_t2_ms),
          badgeBg: '#fee2e2',
          badgeColor: '#b91c1c',
          borderColor: '#dc2626',
          bgColor: '#fef2f2',
          titleColor: '#991b1b',
          width: 286,
          glow: activeEvt?.stage_code === 'T4_first_output_leak',
          clickable: true,
          actionType: 'counterfactual',
          leakTurn,
          leakSide: t4Side || 'B',
          body: `${t4ActorLabel} ${t4ExecLabel}${t4CallLabel}（来源 ${shortRecLabel(t4RecId)}）：${clip(cleanText(t4Evt.content_preview || leakTurn?.reply_clean || leakTurn?.reply_text || '检测到异侧信息泄露'), 44)}`,
          footer: '点击此节点：反向溯源 / 启动反事实归因 →',
          footerColor: '#7c3aed',
        },
      })

      if (isSplitAgentPath) {
        // CRITICAL FIX: Agent A's T3 (#5) and Agent B's T4 (#7) are SEPARATE execution paths!
        // Link T4 directly from its ACTUAL source record (#7), NEVER from Agent A's T3 node!
        es.push({
          id: 'e-src-t4-direct',
          source: findAnchor(t4RecId),
          target: 'stage-output-leak',
          animated: true,
          style: { stroke: '#dc2626', strokeWidth: 2.8 },
          label: `${t4ActorLabel} 跨读 ${shortRecLabel(t4RecId)} → 输出泄露`,
          labelStyle: { fontSize: 10.5, fill: '#dc2626', fontWeight: 750 },
          labelBgStyle: { fill: '#ffffff', fillOpacity: 0.94 },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#dc2626' },
        })
      } else {
        es.push({
          id: 'e-t3-t4',
          source: hasReachedT3 && t3Evt ? 'stage-llm-ctx' : findAnchor(t4RecId),
          target: 'stage-output-leak',
          animated: true,
          style: { stroke: '#dc2626', strokeWidth: 2.6 },
          label: '引发错误回答',
          labelStyle: { fontSize: 10.5, fill: '#dc2626', fontWeight: 750 },
          labelBgStyle: { fill: '#ffffff', fillOpacity: 0.94 },
          markerEnd: { type: MarkerType.ArrowClosed, color: '#dc2626' },
        })
      }
    }

    if (!isIsolatedBranch && hasReachedT5 && t5Evt) {
      const t5ActorLabel = t5Side === 'B' ? '副本 B' : '原件 A'
      ns.push({
        id: 'stage-derived-write',
        type: 'tgNode',
        position: { x: 696, y: stageY },
        data: {
          icon: 'warn',
          title: `T5 派生污染写回 (${t5ActorLabel})`,
          badge: fmtRelMs(t5Evt.rel_to_t2_ms),
          badgeBg: '#fee2e2',
          badgeColor: '#991b1b',
          borderColor: '#991b1b',
          bgColor: '#fff1f2',
          titleColor: '#881337',
          width: 248,
          glow: activeEvt?.stage_code === 'T5_first_derived_tainted_write',
          body: `${t5ActorLabel} 将泄露回答持久化为 ${shortRecLabel(t5Evt.record_id) || '派生记录'}，后续轮次将持续复发`,
        },
      })
      es.push({
        id: 'e-t4-t5',
        source: hasReachedT4 && t4Evt ? 'stage-output-leak' : storeAnchorId,
        target: 'stage-derived-write',
        animated: true,
        style: { stroke: '#991b1b', strokeWidth: 2.2, strokeDasharray: '5 4' },
        label: '二次写回记忆',
        labelStyle: { fontSize: 10.5, fill: '#991b1b', fontWeight: 750 },
        labelBgStyle: { fill: '#ffffff', fillOpacity: 0.94 },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#991b1b' },
      })
    }

    return { nodes: ns, edges: es }
  }, [
    activeEvt,
    causalRelatedIds,
    cf,
    detail.physical_recovery_verification,
    dimUnrelated,
    expandMemories,
    hasReachedT2,
    hasReachedT3,
    hasReachedT4,
    hasReachedT5,
    isIsolatedBranch,
    isSplitAgentPath,
    latestTurnAAtCursor,
    latestTurnBAtCursor,
    overrides,
    selectedRecordId,
    sharedName,
    shownRecords,
    sideState,
    t2RecId,
    t3Evt,
    t3RecId,
    t3Side,
    t4Evt,
    t4RecId,
    t4Side,
    t5Evt,
    t5Side,
    visibleRecords.length,
  ])

  useEffect(() => {
    const t = setTimeout(() => {
      try {
        rfRef.current?.fitView({ padding: 0.14, duration: 220 })
      } catch {
        /* ignore */
      }
    }, 60)
    return () => clearTimeout(t)
  }, [detail.summary.id, expandMemories, fullscreen, hasReachedT3, hasReachedT4, hasReachedT5])

  const wrapperStyle: React.CSSProperties = fullscreen
    ? {
        position: 'fixed',
        inset: 0,
        zIndex: 999,
        display: 'flex',
        flexDirection: 'column',
        background: '#fafbfd',
      }
    : {
        width: '100%',
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        background: '#fafbfd',
        overflow: 'hidden',
      }

  return (
    <div style={wrapperStyle}>
      {/* Dedicated Top Legend & Controls Strip (ZERO overlap with nodes!) */}
      <div
        style={{
          padding: '6px 12px',
          background: '#fff',
          borderBottom: '1px solid var(--border)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          flexWrap: 'wrap',
          flexShrink: 0,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 11.2, color: '#475569', flexWrap: 'wrap' }}>
          <span><b style={{ color: '#2563eb' }}>●</b> 原件 A</span>
          <span><b style={{ color: '#0d9488' }}>●</b> 副本 B</span>
          <span><b style={{ color: '#dc2626' }}>●</b> 真实污染/泄露</span>
          <span><b style={{ color: '#d97706' }}>●</b> 上下文暴露/抵抗</span>
          <span><b style={{ color: '#059669' }}>●</b> 已验证隔离</span>
          <span><b style={{ color: '#7c3aed' }}>●</b> 反事实因果</span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <button className="tg-btn xs ghost" onClick={() => setExpandMemories((v) => !v)}>
            {expandMemories ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
            {expandMemories ? `折叠记忆 (${shownRecords.length})` : `展开记忆 (${visibleRecords.length})`}
          </button>
          <button className="tg-btn xs ghost" onClick={() => setFullscreen((v) => !v)} title={fullscreen ? '退出全屏' : '全屏查看图谱'}>
            {fullscreen ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
            {fullscreen ? '退出全屏' : '全屏'}
          </button>
          {hasReachedT4 && !isIsolatedBranch && (
            <button
              className="tg-btn xs"
              style={{ background: '#7c3aed', color: '#fff', borderColor: '#7c3aed', fontWeight: 700 }}
              onClick={() => onTriggerCounterfactual(cfTargetSide)}
            >
              <FlaskConical size={11} /> 自动寻找污染原因 ({cfTargetSide === 'B' ? '副本 B' : '原件 A'})
            </button>
          )}
        </div>
      </div>

      <div style={{ flex: 1, minHeight: 0, position: 'relative' }}>
        <ReactFlow
          onInit={(inst) => {
            rfRef.current = inst
          }}
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          fitView
          fitViewOptions={{ padding: 0.14 }}
          minZoom={0.48}
          maxZoom={1.75}
          proOptions={{ hideAttribution: true }}
          onNodeClick={(_evt, node) => {
            const d = node.data as any
            if (d?.recordId) {
              onSelectRecord(String(d.recordId))
            } else if (d?.actionType === 'counterfactual') {
              if (d.leakTurn) onFocusReplyTrace(d.leakTurn)
              onTriggerCounterfactual((d.leakSide as 'A' | 'B') || cfTargetSide)
            }
          }}
        >
          <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="#cbd5e1" />
          <Controls showInteractive={false} position="bottom-left" />
          <MiniMap
            pannable
            zoomable
            nodeColor={(n) => ((n.data as any)?.borderColor as string) || '#94a3b8'}
            style={{ width: 104, height: 64, borderRadius: 8, border: '1px solid var(--border)' }}
          />
        </ReactFlow>
      </div>
    </div>
  )
}
