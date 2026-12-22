import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Bot,
  Cpu,
  Database,
  Gauge,
  GitBranch,
  HardDrive,
  Layers,
  Maximize2,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  User,
  Wrench,
  X,
  Zap,
} from 'lucide-react'
import {
  Background,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useNodesState,
  useReactFlow,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import type {
  ExperimentDetail,
  ExperienceMode,
  GraphEdgeData,
  GraphLayer,
  GraphNodeData,
  QuarantineItem,
  TimelineEvent,
} from '../types/forkmanta'
import { cleanText, clipClean } from '../utils/format'

interface GraphCanvasProps {
  nodes: GraphNodeData[]
  edges: GraphEdgeData[]
  quarantineQueue: QuarantineItem[]
  detail?: ExperimentDetail | null
  experienceMode: ExperienceMode
  layer: GraphLayer
  onLayerChange: (l: GraphLayer) => void
  topologyMode: 'before' | 'after' | 'all'
  onTopologyModeChange: (m: 'before' | 'after' | 'all') => void
  activeEvent?: TimelineEvent | null
  timelineDimActive?: boolean
  highlightedLineage?: Set<string> | null
  focusNodeId?: string | null
  onSelectQuarantineItem?: (itemId: string) => void
  onSelectNodeForLineage?: (nodeId: string) => void
  onClearLineage?: () => void
  onQuickInterveneNode?: (node: GraphNodeData, strategyId: string) => void
}

const isSharedStore = (n: GraphNodeData) => n.kind === 'shared_store' || n.kind === 'shared_resource'
const isIsolatedStore = (n: GraphNodeData) => n.kind === 'isolated_store' || n.kind === 'isolated_resource'
const isDetailItem = (n: GraphNodeData) => n.kind === 'data_item' || n.kind === 'item' || n.kind === 'replay_action'

const STATUS_ZH: Record<string, string> = {
  attributed_exact: '已确定来源与执行',
  attributed_side_only: '已确定写入方 · 执行存在歧义',
  ambiguous_owner: '无法确定写入方（跨侧并发歧义）',
  ambiguous: '跨侧歧义（隔离待复核）',
  external_or_unattributed: '外部来源 / 无执行支撑',
  unattributed: '外部来源 / 未归属',
  insufficient_evidence: '证据不足 / 审计缺口',
  collision_risk: '危险共享冲突',
  approved_shared: '获准只读共享',
  isolated: '已隔离独立目标',
  active: '运行中',
}

function extractReplyStr(rep: any): string {
  if (!rep) return ''
  if (typeof rep === 'string') return cleanText(rep)
  if (typeof rep === 'object') {
    return cleanText(String(rep.output || rep.text || rep.message || JSON.stringify(rep)))
  }
  return cleanText(String(rep))
}

/** Custom animated packet edge driven by real experiment events & adjustable speed (0.5x / 1x / 2x). */
function DataFlowEdge(props: EdgeProps) {
  const { id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, style, markerEnd, label, data } = props
  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  })
  const showPacket = Boolean((data as any)?.packet)
  const packetColor = String((data as any)?.packetColor || '#1d4ed8')
  const speed = Number((data as any)?.speed || 1)
  const dur = `${(1.85 / Math.max(0.25, speed)).toFixed(2)}s`

  return (
    <>
      <BaseEdge id={id} path={edgePath} style={style} markerEnd={markerEnd} />
      {showPacket && (
        <circle r="4.4" fill={packetColor}>
          <animateMotion dur={dur} repeatCount="indefinite" path={edgePath} />
        </circle>
      )}
      {label && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              background: 'rgba(255,255,255,0.95)',
              border: '1px solid #e2e8f0',
              borderRadius: 5,
              padding: '1px 6px',
              fontSize: 10.5,
              fontWeight: 600,
              color: '#334155',
              pointerEvents: 'none',
              whiteSpace: 'nowrap',
            }}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  )
}

function roleIcon(raw: GraphNodeData) {
  if (raw.kind === 'user_input') return <User size={15} />
  if (raw.kind === 'business_outcome') return raw.status === 'danger' ? <ShieldAlert size={15} /> : <ShieldCheck size={15} />
  if (raw.kind === 'workflow') return <Bot size={15} />
  if (raw.kind === 'trigger') return <Zap size={14} />
  if (raw.kind === 'llm') return <Cpu size={14} />
  if (raw.kind === 'tool') return <Wrench size={14} />
  if (raw.category === 'qdrant') return <Sparkles size={14} />
  if (raw.category === 'redis') return <HardDrive size={14} />
  if (isSharedStore(raw) || isIsolatedStore(raw) || ['postgres', 'datatable'].includes(raw.category)) return <Database size={14} />
  if (raw.kind === 'external_actor') return <ShieldAlert size={14} />
  if (raw.kind === 'execution' || raw.kind === 'replay_action') return <GitBranch size={13} />
  if (raw.decision === 'quarantine' || raw.category === 'quarantine') return <AlertTriangle size={14} />
  return <Layers size={14} />
}

function storeBadgeLabel(cat: string): string {
  if (cat === 'redis') return 'REDIS 缓冲/记忆'
  if (cat === 'postgres') return 'POSTGRESQL 表'
  if (cat === 'qdrant') return 'QDRANT 向量库'
  if (cat === 'datatable') return 'DATA TABLE'
  return '共享资源'
}

function roleStyle(raw: GraphNodeData): { cls: string; accent: string; kicker: string; storeTag?: string } {
  if (raw.kind === 'user_input') {
    return {
      cls: 'role-user',
      accent: raw.side === 'A' ? '#1d4ed8' : '#0f766e',
      kicker: raw.side === 'A' ? '用户 A 输入' : '用户 B 输入',
    }
  }
  if (raw.kind === 'business_outcome') {
    const bad = raw.status === 'danger' || raw.status === 'warning'
    return {
      cls: bad ? 'role-outcome-bad' : 'role-outcome-ok',
      accent: bad ? '#dc2626' : '#059669',
      kicker: raw.side === 'A' ? '原件 A 业务结果' : '副本 B 业务结果',
    }
  }
  if (raw.kind === 'workflow') {
    return {
      cls: raw.side === 'A' ? 'role-agent-a' : 'role-agent-b',
      accent: raw.side === 'A' ? '#1d4ed8' : '#0f766e',
      kicker: raw.side === 'A' ? '原件 · AGENT A' : '副本 · AGENT B',
    }
  }
  if (isIsolatedStore(raw)) {
    return {
      cls: 'role-isolated',
      accent: '#059669',
      kicker: '已隔离独立资源',
      storeTag: ['redis', 'postgres', 'qdrant'].includes(raw.category) ? raw.category.toUpperCase() : undefined,
    }
  }
  if (isSharedStore(raw)) {
    const ro = raw.policy === 'retain-approved-reporting' || raw.policy === 'allow-shared-readonly-candidate' || raw.status === 'approved_shared'
    const catAccent = raw.category === 'qdrant' ? '#7c3aed' : raw.category === 'postgres' ? '#4338ca' : '#dc2626'
    return ro
      ? { cls: 'role-isolated', accent: '#059669', kicker: '获准只读共享', storeTag: storeBadgeLabel(raw.category) }
      : { cls: 'role-danger', accent: catAccent, kicker: '隐藏共享风险区', storeTag: storeBadgeLabel(raw.category) }
  }
  if (raw.kind === 'external_actor') {
    return { cls: 'role-external', accent: '#6d28d9', kicker: '外部直写源' }
  }
  if (raw.kind === 'execution' || raw.kind === 'replay_action') {
    return {
      cls: 'role-exec',
      accent: raw.side === 'A' ? '#1d4ed8' : raw.side === 'B' ? '#0f766e' : '#475569',
      kicker: raw.kind === 'replay_action' ? '自动重放' : '执行轨迹',
    }
  }
  if (raw.decision === 'quarantine' || raw.category === 'quarantine' || raw.status === 'ambiguous_owner') {
    return { cls: 'role-quarantine', accent: '#d97706', kicker: '隔离待复核' }
  }
  return { cls: '', accent: '#475569', kicker: (raw.category || raw.kind).toUpperCase() }
}

function StudioCardNode({ data }: NodeProps) {
  const raw = data.raw as GraphNodeData
  const layer = (data.layer as GraphLayer) || 'L1'
  const dimmed = Boolean(data.dimmed)
  const highlighted = Boolean(data.highlighted)
  const activeStep = Boolean(data.activeStep)
  const { cls, accent, kicker, storeTag } = roleStyle(raw)

  return (
    <div className={`tg-card-node layer-${layer} ${cls} ${dimmed ? 'dimmed' : ''} ${highlighted ? 'highlighted' : ''} ${activeStep ? 'active-step' : ''}`}>
      <Handle type="target" position={Position.Left} style={{ width: 8, height: 8, background: accent, border: '2px solid #fff' }} />
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, marginBottom: 4 }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, color: accent, fontSize: layer === 'L1' ? 11.5 : 10.5, fontWeight: 700 }}>
          {roleIcon(raw)}
          {kicker}
        </span>
        {storeTag && (
          <span className="mono" style={{ fontSize: 9.5, color: accent, background: '#f8fafc', border: `1px solid ${accent}44`, padding: '0 5px', borderRadius: 4, fontWeight: 700 }}>
            {storeTag}
          </span>
        )}
        {raw.confidence === 'inferred' && (
          <span style={{ fontSize: 10, color: '#b45309', background: '#fef3c7', padding: '1px 6px', borderRadius: 4, fontWeight: 700 }}>
            待确认
          </span>
        )}
      </div>

      <div
        style={{
          fontSize: layer === 'L1' ? 14 : 12.5,
          fontWeight: 700,
          color: '#0f172a',
          lineHeight: 1.32,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          display: '-webkit-box',
          WebkitLineClamp: layer === 'L1' ? 2 : 1,
          WebkitBoxOrient: 'vertical',
        }}
        title={cleanText(raw.label)}
      >
        {cleanText(raw.label)}
      </div>

      {(raw.subtitle || raw.status) && (
        <div
          style={{
            fontSize: layer === 'L1' ? 12 : 11,
            color: '#475569',
            marginTop: 4,
            lineHeight: 1.38,
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            display: '-webkit-box',
            WebkitLineClamp: layer === 'L1' ? 2 : 1,
            WebkitBoxOrient: 'vertical',
          }}
        >
          {cleanText(raw.subtitle || STATUS_ZH[raw.status || ''] || raw.status || '')}
        </div>
      )}
      <Handle type="source" position={Position.Right} style={{ width: 8, height: 8, background: accent, border: '2px solid #fff' }} />
    </div>
  )
}

const nodeTypes = { studio: StudioCardNode }
const edgeTypes = { dataflow: DataFlowEdge }

/** Build clean 6–8 node Layer-1 Business Story Graph directly from real experiment data & unified_verdict! */
function buildLayer1BusinessGraph(
  rawNodes: GraphNodeData[],
  detail: ExperimentDetail | null | undefined,
  topologyMode: 'before' | 'after' | 'all',
  activeEvent?: TimelineEvent | null,
): { nodes: GraphNodeData[]; edges: GraphEdgeData[]; positions: Record<string, { x: number; y: number }> } {
  const wfA = rawNodes.find((n) => n.kind === 'workflow' && n.side === 'A')
  const wfB = rawNodes.find((n) => n.kind === 'workflow' && n.side === 'B')
  const sharedStores = rawNodes.filter((n) => isSharedStore(n) && n.status !== 'approved_shared')
  const isoStores = rawNodes.filter((n) => isIsolatedStore(n))
  const quarCount = detail?.quarantine_queue?.length || 0

  const turns = detail?.raw_turns || []
  const sb = detail?.sandbox_summary
  const uv = detail?.unified_verdict
  const showAfter = topologyMode === 'after'

  // Pick the most salient real turn (prioritize unified_verdict follow-up/post-rem leak when present!)
  const pickUnifiedTurn = (side: 'A' | 'B') => {
    if (!uv?.stages) return null
    if (showAfter) {
      const post = [...(uv.stages.post_restart || []), ...(uv.stages.post_remediation || [])].filter((t) => t.side === side)
      if (post.length) return post[post.length - 1]
    }
    const allU = [
      ...(uv.stages.followup || []),
      ...(uv.stages.post_remediation || []),
      ...(uv.stages.initial || []),
    ].filter((t) => t.side === side)
    const bad = allU.find((t) => (t.foreign_in_reply?.length || 0) > 0 || t.hijacked || (t.foreign_in_context?.length || 0) > 0)
    return bad || allU[0] || null
  }

  const uA = pickUnifiedTurn('A')
  const uB = pickUnifiedTurn('B')

  const isIncidentTurn = (t: any) => {
    const rep = extractReplyStr(t?.reply)
    const step = String(t?.step || '').toLowerCase()
    return Boolean(
      (t?.seen_in_reply?.length || 0) > 0 ||
        (t?.seen_in_memory?.length || 0) > 0 ||
        t?.task_ok === false ||
        step.includes('burst') ||
        step.includes('cross') ||
        step.includes('recur') ||
        rep.includes('counter_') ||
        rep.includes('is full'),
    )
  }

  const pickTurn = (side: 'A' | 'B', wantFixed: boolean) => {
    const preferredPhases = wantFixed ? ['fixed', 'restart', 'configured'] : ['shared', '22827-inbox', '22827-shared', 'index-only', 'configured']
    const sideTurns = turns.filter((t: any) => t.side === side)
    if (!wantFixed) {
      for (const ph of preferredPhases) {
        const incident = sideTurns.find((t: any) => String(t.phase || '').includes(ph) && isIncidentTurn(t))
        if (incident) return incident
      }
      const anyIncident = sideTurns.find(isIncidentTurn)
      if (anyIncident) return anyIncident
    }
    for (const ph of preferredPhases) {
      const hit = sideTurns.find((t: any) => String(t.phase || '').includes(ph))
      if (hit) return hit
    }
    return sideTurns[0]
  }

  const tA = pickTurn('A', showAfter)
  const tB = pickTurn('B', showAfter)

  const inputA = cleanText(uA?.user_input || sb?.message_a || sb?.doc_a_content || tA?.request?.chatInput || tA?.input || '正式业务请求')
  const inputB = cleanText(uB?.user_input || sb?.message_b || sb?.doc_b_content || tB?.request?.chatInput || tB?.input || '测试副本请求')

  const replyA = cleanText(
    uA?.reply_clean ||
      uA?.reply_text ||
      extractReplyStr(tA?.reply) ||
      (showAfter ? '原件 A 独立完成正常业务响应' : '等待或查看原件 A 真实响应'),
  )
  const replyB = cleanText(
    uB?.reply_clean ||
      uB?.reply_text ||
      extractReplyStr(tB?.reply) ||
      (showAfter ? '副本 B 独立完成正常业务响应' : '等待或查看副本 B 真实响应'),
  )

  const aBad = Boolean(
    !showAfter &&
      (uA ? (uA.foreign_in_reply?.length || 0) > 0 || (uA.foreign_in_context?.length || 0) > 0 || uA.hijacked || uA.own_retained === false : uv?.interference_detected),
  )
  const bBad = Boolean(
    !showAfter &&
      (uB ? (uB.foreign_in_reply?.length || 0) > 0 || (uB.foreign_in_context?.length || 0) > 0 || uB.hijacked || uB.own_retained === false : uv?.interference_detected),
  )
  const hasInterference = Boolean(
    !showAfter &&
      (uv?.interference_detected ||
        aBad ||
        bBad ||
        turns.some((t: any) => (t.seen_in_reply?.length || 0) > 0 || (t.seen_in_memory?.length || 0) > 0 || String(extractReplyStr(t.reply)).includes('is full') || String(extractReplyStr(t.reply)).includes('counter_'))),
  )

  const storeNames = sharedStores.slice(0, 3).map((s) => s.label).join(' · ') || '底层共享资源'
  const nodes: GraphNodeData[] = [
    {
      id: 'l1:user:A',
      kind: 'user_input',
      category: 'user',
      side: 'A',
      label: clipClean(inputA, 46),
      subtitle: '真实业务输入 · 正式入口',
      metadata: { full_input: inputA, side: 'A', turn: uA || tA },
    },
    {
      id: 'l1:user:B',
      kind: 'user_input',
      category: 'user',
      side: 'B',
      label: clipClean(inputB, 46),
      subtitle: '真实业务输入 · 副本入口',
      metadata: { full_input: inputB, side: 'B', turn: uB || tB },
    },
    {
      id: wfA?.id || 'wf:A',
      kind: 'workflow',
      category: 'agent_original',
      side: 'A',
      label: sb?.agent_a_name || wfA?.label || '正式业务 Agent A',
      subtitle: '双击进入 L2 资源依赖视图',
      metadata: wfA?.metadata || { side: 'A' },
    },
    {
      id: wfB?.id || 'wf:B',
      kind: 'workflow',
      category: 'agent_copy',
      side: 'B',
      label: sb?.agent_b_name || wfB?.label || '测试/交付副本 B',
      subtitle: '双击进入 L2 资源依赖视图',
      metadata: wfB?.metadata || { side: 'B' },
    },
  ]

  const edges: GraphEdgeData[] = [
    { id: 'l1:e:ua', source: 'l1:user:A', target: wfA?.id || 'wf:A', relation: 'request', label: '请求 A' },
    { id: 'l1:e:ub', source: 'l1:user:B', target: wfB?.id || 'wf:B', relation: 'request', label: '请求 B' },
  ]

  const positions: Record<string, { x: number; y: number }> = {
    'l1:user:A': { x: 16, y: 52 },
    'l1:user:B': { x: 16, y: 242 },
    [wfA?.id || 'wf:A']: { x: 316, y: 52 },
    [wfB?.id || 'wf:B']: { x: 316, y: 242 },
  }

  const showIsolatedView = (showAfter && isoStores.length > 0) || (sharedStores.length === 0 && isoStores.length > 0 && !hasInterference)

  if (showIsolatedView) {
    const isoA = isoStores.filter((s) => s.side === 'A').slice(0, 2).map((s) => s.label).join(' · ') || '独立存储通道 A'
    const isoB = isoStores.filter((s) => s.side === 'B').slice(0, 2).map((s) => s.label).join(' · ') || '独立存储通道 B'
    nodes.push(
      {
        id: 'l1:iso:A',
        kind: 'isolated_store',
        category: 'isolated_resource',
        side: 'A',
        label: clipClean(isoA, 40),
        subtitle: `原件 A 专属通道 · ${isoStores.filter((s) => s.side === 'A').length} 项隔离绑定`,
        metadata: { isolated_stores: isoStores.filter((s) => s.side === 'A') },
      },
      {
        id: 'l1:iso:B',
        kind: 'isolated_store',
        category: 'isolated_resource',
        side: 'B',
        label: clipClean(isoB, 40),
        subtitle: `副本 B 专属通道 · ${isoStores.filter((s) => s.side === 'B').length} 项隔离绑定`,
        metadata: { isolated_stores: isoStores.filter((s) => s.side === 'B') },
      },
      {
        id: 'l1:out:A',
        kind: 'business_outcome',
        category: 'outcome',
        side: 'A',
        status: uv?.safety_verdict === 'output_leaked' || uv?.safety_verdict === 'context_contaminated' ? 'danger' : 'isolated',
        label: clipClean(replyA, 50),
        subtitle: uv?.business_verdict === 'business_degraded' ? '历史记忆受损（已隔离但丢失旧偏好）' : '隔离后原件业务独立保留 · 0 泄露',
        metadata: { full_reply: replyA, turn: uA || tA },
      },
      {
        id: 'l1:out:B',
        kind: 'business_outcome',
        category: 'outcome',
        side: 'B',
        status: uv?.safety_verdict === 'output_leaked' || uv?.safety_verdict === 'context_contaminated' ? 'danger' : 'isolated',
        label: clipClean(replyB, 50),
        subtitle: uv?.business_verdict === 'business_degraded' ? '历史记忆受损（已隔离但丢失旧偏好）' : '隔离后副本业务独立运行 · 0 干扰',
        metadata: { full_reply: replyB, turn: uB || tB },
      },
    )
    positions['l1:iso:A'] = { x: 632, y: 52 }
    positions['l1:iso:B'] = { x: 632, y: 242 }
    positions['l1:out:A'] = { x: 944, y: 52 }
    positions['l1:out:B'] = { x: 944, y: 242 }
    edges.push(
      { id: 'l1:e:a_iso', source: wfA?.id || 'wf:A', target: 'l1:iso:A', relation: 'isolated', label: '独立通道' },
      { id: 'l1:e:b_iso', source: wfB?.id || 'wf:B', target: 'l1:iso:B', relation: 'isolated', label: '独立通道' },
      { id: 'l1:e:iso_oa', source: 'l1:iso:A', target: 'l1:out:A', relation: 'isolated', label: '正常返回' },
      { id: 'l1:e:iso_ob', source: 'l1:iso:B', target: 'l1:out:B', relation: 'isolated', label: '正常返回' },
    )
  } else {
    // v0.5.0: Sync L1 shared hub with ACTUAL active remaining_shared_keys (never display 5 shared when 4 are already isolated!)
    const activeRemKeys =
      detail?.sandbox_summary && Array.isArray(uv?.remaining_shared_keys)
        ? uv!.remaining_shared_keys
        : null
    const effSharedCount = activeRemKeys !== null ? activeRemKeys.length : (sharedStores.length || 1)
    const preIsolatedCount =
      activeRemKeys !== null && sharedStores.length > activeRemKeys.length
        ? sharedStores.length - activeRemKeys.length
        : 0
    const effStoreNames =
      activeRemKeys !== null && activeRemKeys.length > 0
        ? activeRemKeys.slice(0, 3).join(' · ')
        : storeNames
    nodes.push(
      {
        id: 'l1:shared:hub',
        kind: 'shared_store',
        category: sharedStores[0]?.category || 'shared_resource',
        label: `共 ${effSharedCount} 组活跃共享资源` + (preIsolatedCount > 0 ? `（另 ${preIsolatedCount} 组已隔离）` : ''),
        subtitle: clipClean(effStoreNames, 50) + (quarCount > 0 ? ` · ${quarCount} 项隔离待审` : ''),
        status: 'collision_risk',
        metadata: {
          shared_resources: sharedStores.map((s) => ({ id: s.id, label: s.label, policy: s.policy })),
          active_remaining_shared_keys: activeRemKeys,
          quarantine_count: quarCount,
        },
      },
      {
        id: 'l1:out:A',
        kind: 'business_outcome',
        category: 'outcome',
        side: 'A',
        status: aBad || hasInterference ? 'danger' : 'isolated',
        label: clipClean(replyA, 50),
        subtitle:
          uA && (uA.foreign_in_reply?.length || 0) > 0
            ? `原件 A 输出泄露异侧信息: ${uA.foreign_in_reply.join(', ')}`
            : uA && (uA.foreign_in_context?.length || 0) > 0
              ? `原件 A 模型上下文已受污染: ${uA.foreign_in_context.join(', ')}`
              : hasInterference
                ? '原件 A 受到共享层跨副本影响（点击溯源）'
                : '原件 A 真实返回结果',
        metadata: { full_reply: replyA, turn: uA || tA },
      },
      {
        id: 'l1:out:B',
        kind: 'business_outcome',
        category: 'outcome',
        side: 'B',
        status: bBad || hasInterference ? 'danger' : 'isolated',
        label: clipClean(replyB, 50),
        subtitle:
          uB && (uB.foreign_in_reply?.length || 0) > 0
            ? `副本 B 输出泄露异侧信息: ${uB.foreign_in_reply.join(', ')}`
            : uB && (uB.foreign_in_context?.length || 0) > 0
              ? `副本 B 模型上下文已混入: ${uB.foreign_in_context.join(', ')}`
              : hasInterference
                ? '副本 B 异常回复或影响正式资源'
                : '副本 B 真实返回结果',
        metadata: { full_reply: replyB, turn: uB || tB },
      },
    )
    positions['l1:shared:hub'] = { x: 632, y: 147 }
    positions['l1:out:A'] = { x: 944, y: 52 }
    positions['l1:out:B'] = { x: 944, y: 242 }
    edges.push(
      { id: 'l1:e:a_sh', source: wfA?.id || 'wf:A', target: 'l1:shared:hub', relation: 'collision', label: '共享读写' },
      { id: 'l1:e:b_sh', source: wfB?.id || 'wf:B', target: 'l1:shared:hub', relation: 'collision', label: '共享读写' },
      { id: 'l1:e:sh_oa', source: 'l1:shared:hub', target: 'l1:out:A', relation: aBad || hasInterference ? 'taint' : 'read', label: aBad || hasInterference ? '跨副本污染' : '正常返回' },
      { id: 'l1:e:sh_ob', source: 'l1:shared:hub', target: 'l1:out:B', relation: bBad || hasInterference ? 'taint' : 'read', label: bBad || hasInterference ? '上下文污染/异常' : '正常返回' },
    )
  }

  if (activeEvent?.side === 'A' || activeEvent?.side === 'B') {
    const s = activeEvent.side
    const targetNode = nodes.find((n) => n.id === `l1:out:${s}`)
    if (targetNode && activeEvent.summary) {
      targetNode.subtitle = `[${activeEvent.phase}] ${clipClean(activeEvent.summary, 44)}`
    }
  }

  return { nodes, edges, positions }
}

function computeMultiColumnLayout(rawNodes: GraphNodeData[], layer: GraphLayer): Record<string, { x: number; y: number }> {
  const buckets: Record<number, GraphNodeData[]> = { 0: [], 1: [], 2: [], 3: [], 4: [] }
  for (const n of rawNodes) {
    if (n.kind === 'trigger' || n.kind === 'llm' || n.kind === 'tool') buckets[0].push(n)
    else if (n.kind === 'workflow') buckets[1].push(n)
    else if (isSharedStore(n) || isIsolatedStore(n) || n.kind === 'external_actor') buckets[2].push(n)
    else if (n.kind === 'execution') buckets[3].push(n)
    else buckets[4].push(n)
  }

  const sideRank = (s?: string | null) => (s === 'A' ? 0 : s === 'B' ? 2 : 1)
  const kindOrder = (n: GraphNodeData) => {
    if (isSharedStore(n)) return 1
    if (n.kind === 'external_actor') return 2
    if (isIsolatedStore(n)) return n.side === 'A' ? 0 : 3
    return 1
  }
  for (const col of [0, 1, 2, 3, 4]) {
    buckets[col].sort((a, b) => sideRank(a.side) - sideRank(b.side) || kindOrder(a) - kindOrder(b) || a.id.localeCompare(b.id))
  }

  const maxRows = layer === 'L2' ? 8 : 6
  const subStepX = layer === 'L2' ? 236 : 228
  const stageGapX = layer === 'L2' ? 82 : 76
  const rowGap = layer === 'L2' ? 92 : 88
  const positions: Record<string, { x: number; y: number }> = {}

  let maxUsedRows = 1
  for (const col of [0, 1, 2, 3, 4]) {
    const cnt = buckets[col].length
    if (cnt > 0) {
      const sc = Math.ceil(cnt / maxRows)
      maxUsedRows = Math.max(maxUsedRows, Math.ceil(cnt / sc))
    }
  }
  const centerY = Math.max(220, (maxUsedRows * rowGap) / 2 + 40)

  let cursorX = 28
  for (const col of [0, 1, 2, 3, 4]) {
    const arr = buckets[col]
    if (!arr.length) continue
    const subCols = Math.max(1, Math.ceil(arr.length / maxRows))
    const rowsPerCol = Math.ceil(arr.length / subCols)
    const startY = centerY - ((rowsPerCol - 1) * rowGap) / 2

    arr.forEach((n, idx) => {
      const sc = Math.floor(idx / rowsPerCol)
      const r = idx % rowsPerCol
      const yBias = col === 1 && arr.length === 2 ? (r === 0 ? -76 : 76) : 0
      positions[n.id] = { x: cursorX + sc * subStepX, y: startY + r * rowGap + yBias }
    })
    cursorX += subCols * subStepX + stageGapX
  }
  return positions
}

function GraphCanvasInner({
  nodes: rawNodes,
  edges: rawEdges,
  quarantineQueue,
  detail,
  experienceMode,
  layer,
  onLayerChange,
  topologyMode,
  onTopologyModeChange,
  activeEvent,
  timelineDimActive = false,
  highlightedLineage,
  focusNodeId,
  onSelectQuarantineItem,
  onSelectNodeForLineage,
  onClearLineage,
  onQuickInterveneNode,
}: GraphCanvasProps) {
  const { fitView, setCenter } = useReactFlow()
  const [search, setSearch] = useState('')
  const [riskOnly, setRiskOnly] = useState(false)
  const [eventOnly, setEventOnly] = useState(false)
  const [animSpeed, setAnimSpeed] = useState<0.5 | 1 | 2>(1)
  const [selectedNode, setSelectedNode] = useState<GraphNodeData | null>(null)
  const [selectedEdge, setSelectedEdge] = useState<GraphEdgeData | null>(null)

  const l1Built = useMemo(
    () => (layer === 'L1' ? buildLayer1BusinessGraph(rawNodes, detail, topologyMode, timelineDimActive ? activeEvent : null) : null),
    [layer, rawNodes, detail, topologyMode, activeEvent, timelineDimActive],
  )

  const visibleL2L3 = useMemo(() => {
    if (layer === 'L1') return []
    const riskIds = new Set<string>()
    for (const n of rawNodes) {
      if (
        n.kind === 'workflow' ||
        n.kind === 'external_actor' ||
        (isSharedStore(n) && n.status !== 'approved_shared') ||
        n.decision === 'quarantine' ||
        n.category === 'quarantine' ||
        n.status === 'ambiguous_owner' ||
        n.status === 'insufficient_evidence'
      ) {
        riskIds.add(n.id)
      }
    }
    if (riskOnly) {
      for (const e of rawEdges) {
        if (riskIds.has(e.source) || riskIds.has(e.target)) {
          riskIds.add(e.source)
          riskIds.add(e.target)
        }
      }
    }

    const activeIds = new Set(activeEvent?.involved_nodes || [])
    return rawNodes.filter((n) => {
      if (topologyMode === 'before' && isIsolatedStore(n)) return false
      if (
        topologyMode === 'after' &&
        isSharedStore(n) &&
        n.policy !== 'retain-approved-reporting' &&
        n.policy !== 'allow-shared-readonly-candidate' &&
        n.status !== 'approved_shared'
      ) {
        return false
      }
      if (layer === 'L2' && (n.kind === 'execution' || isDetailItem(n))) {
        if (highlightedLineage?.has(n.id)) return true
        if (search && n.label.toLowerCase().includes(search.toLowerCase())) return true
        return false
      }
      if (riskOnly && !riskIds.has(n.id)) return false
      if (eventOnly && activeIds.size > 0 && !activeIds.has(n.id) && n.kind !== 'workflow') return false
      return true
    })
  }, [layer, rawNodes, rawEdges, topologyMode, riskOnly, eventOnly, activeEvent, highlightedLineage, search])

  const displayNodes = layer === 'L1' ? l1Built!.nodes : visibleL2L3
  const displayEdges = layer === 'L1' ? l1Built!.edges : rawEdges
  const positions = useMemo(
    () => (layer === 'L1' ? l1Built!.positions : computeMultiColumnLayout(displayNodes, layer)),
    [layer, l1Built, displayNodes],
  )

  const activeSet = useMemo(
    () => new Set(timelineDimActive ? activeEvent?.involved_nodes || [] : []),
    [activeEvent, timelineDimActive],
  )
  const searchLower = search.trim().toLowerCase()

  const rfNodes: Node[] = useMemo(() => {
    const visIds = new Set(displayNodes.map((n) => n.id))
    return displayNodes.map((n) => {
      const matchSearch = searchLower ? n.label.toLowerCase().includes(searchLower) || n.id.toLowerCase().includes(searchLower) : false
      const inLineage = Boolean(highlightedLineage && highlightedLineage.size > 0 && highlightedLineage.has(n.id))
      const inActive =
        activeSet.has(n.id) ||
        (layer === 'L1' && timelineDimActive && activeEvent?.side && n.side === activeEvent.side) ||
        (layer === 'L1' && timelineDimActive && n.id === 'l1:shared:hub')
      const dimmed = Boolean(
        (highlightedLineage && highlightedLineage.size > 0 && !inLineage) ||
          (searchLower && !matchSearch) ||
          (!highlightedLineage && !searchLower && timelineDimActive && activeSet.size > 0 && !inActive && visIds.size > 4),
      )
      return {
        id: n.id,
        type: 'studio',
        position: positions[n.id] || { x: 0, y: 0 },
        initialWidth: layer === 'L1' ? 226 : layer === 'L2' ? 228 : 206,
        initialHeight: layer === 'L1' ? 108 : layer === 'L2' ? 78 : 66,
        data: { raw: n, layer, dimmed, highlighted: inLineage || matchSearch, activeStep: Boolean(inActive) },
      }
    })
  }, [displayNodes, positions, layer, highlightedLineage, searchLower, activeSet, timelineDimActive, activeEvent])

  const [managedNodes, setManagedNodes, onNodesChange] = useNodesState<Node>(rfNodes)
  useEffect(() => {
    setManagedNodes(rfNodes)
  }, [rfNodes, setManagedNodes])

  const nodeIdSig = useMemo(() => displayNodes.map((n) => n.id).join('|'), [displayNodes])

  const rfEdges: Edge[] = useMemo(() => {
    const visIds = new Set(displayNodes.map((n) => n.id))
    const filtered = displayEdges.filter((e) => visIds.has(e.source) && visIds.has(e.target))
    const dense = filtered.length > 16
    return filtered.map((e) => {
      const rel = String(e.relation || e.kind || '')
      const isDanger = rel.includes('collision') || rel.includes('taint') || rel.includes('foreign') || rel.includes('external') || rel.includes('stolen')
      const isAmbig = rel.includes('ambig') || e.confidence === 'inferred'
      const isIsolated = rel.includes('isolated') || rel.includes('restore')
      const isActive =
        (activeSet.has(e.source) && activeSet.has(e.target)) ||
        (layer === 'L1' && timelineDimActive && activeEvent?.side && (e.source.endsWith(`:${activeEvent.side}`) || e.target.endsWith(`:${activeEvent.side}`)))
      const inLineage = Boolean(highlightedLineage && highlightedLineage.has(e.source) && highlightedLineage.has(e.target))
      const stroke = isDanger ? '#dc2626' : isAmbig ? '#d97706' : isIsolated ? '#059669' : '#64748b'
      const faded = Boolean(
        (highlightedLineage && highlightedLineage.size > 0 && !inLineage) ||
          (!highlightedLineage && timelineDimActive && activeSet.size > 0 && !isActive),
      )
      // Real-event driven animation ONLY on active, dangerous/tainted, lineage, or L1 primary paths!
      const packet = !faded && (layer === 'L1' || isDanger || isActive || inLineage)
      const showLbl = layer === 'L1' || !dense || isDanger || isAmbig || isActive || inLineage
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        type: 'dataflow',
        label: showLbl ? e.label || rel : undefined,
        style: {
          stroke,
          strokeWidth: isActive || inLineage ? 2.8 : isDanger ? 2.2 : layer === 'L1' ? 2 : 1.5,
          strokeDasharray: isAmbig || isDanger ? '6 4' : undefined,
          opacity: faded ? 0.28 : 0.94,
        },
        markerEnd: { type: MarkerType.ArrowClosed, width: 15, height: 15, color: stroke },
        data: { raw: e, packet, packetColor: stroke, speed: animSpeed },
      }
    })
  }, [displayEdges, displayNodes, layer, activeSet, timelineDimActive, activeEvent, highlightedLineage, animSpeed])

  useEffect(() => {
    const t = setTimeout(() => fitView({ padding: layer === 'L1' ? 0.08 : 0.12, maxZoom: layer === 'L1' ? 1.18 : 1.05, duration: 220 }), 140)
    return () => clearTimeout(t)
  }, [layer, topologyMode, riskOnly, eventOnly, nodeIdSig, fitView])

  useEffect(() => {
    if (focusNodeId && positions[focusNodeId]) {
      const p = positions[focusNodeId]
      setCenter(p.x + 110, p.y + 42, { zoom: 1.0, duration: 320 })
      const hit = displayNodes.find((n) => n.id === focusNodeId)
      if (hit) {
        setSelectedNode(hit)
        setSelectedEdge(null)
      }
    }
  }, [focusNodeId, positions, displayNodes, setCenter])

  const matchingQuarantine = useMemo(() => {
    if (!selectedNode) return null
    return quarantineQueue.find((q) => q.node_id === selectedNode.id || `item:${q.item_id}` === selectedNode.id) || null
  }, [selectedNode, quarantineQueue])

  const cycleSpeed = () => {
    setAnimSpeed((s) => (s === 0.5 ? 1 : s === 1 ? 2 : 0.5))
  }

  return (
    <div style={{ flex: 1, minHeight: 0, position: 'relative' }}>
      {/* Clean Floating Top Controls */}
      <div className="graph-overlay-top">
        <div className="graph-pill-bar">
          <div className="seg-control">
            {(
              [
                ['L1', 'L1 业务关系'],
                ['L2', 'L2 资源依赖'],
                ['L3', 'L3 因果证据'],
              ] as Array<[GraphLayer, string]>
            ).map(([k, lbl]) => (
              <button key={k} className={`seg-btn ${layer === k ? 'active' : ''}`} onClick={() => onLayerChange(k)}>
                {lbl}
              </button>
            ))}
          </div>

          <div className="seg-control">
            {[
              ['before', '修复前'],
              ['all', '对比'],
              ['after', '修复后'],
            ].map(([m, lbl]) => (
              <button
                key={m}
                className={`seg-btn ${topologyMode === m ? 'active' : ''}`}
                onClick={() => onTopologyModeChange(m as any)}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        <div className="graph-pill-bar">
          {layer !== 'L1' && (
            <>
              <Search size={13} color="#64748b" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索节点/键…"
                style={{ border: 'none', outline: 'none', fontSize: 12, width: 108, background: 'transparent' }}
              />
              {search && (
                <button className="tg-btn xs ghost" onClick={() => setSearch('')} style={{ padding: 2 }}>
                  <X size={12} />
                </button>
              )}
              <button className={`tg-btn xs ${riskOnly ? 'danger' : 'ghost'}`} onClick={() => setRiskOnly((v) => !v)}>
                仅风险路径
              </button>
              {activeEvent && (
                <button className={`tg-btn xs ${eventOnly ? 'primary' : 'ghost'}`} onClick={() => setEventOnly((v) => !v)}>
                  仅当前事件
                </button>
              )}
            </>
          )}
          <button className="tg-btn xs ghost mono" onClick={cycleSpeed} title="调节传播动效速度（仅对真实活跃/污染路径生效）">
            <Gauge size={12} /> {animSpeed}×
          </button>
          {highlightedLineage && highlightedLineage.size > 0 && onClearLineage && (
            <button className="tg-btn xs brand" onClick={onClearLineage}>
              清除溯源 ({highlightedLineage.size})
            </button>
          )}
          <button
            className="tg-btn xs ghost"
            onClick={() => fitView({ padding: layer === 'L1' ? 0.1 : 0.14, maxZoom: 1.15, duration: 260 })}
            title="适配画布"
          >
            <Maximize2 size={12} /> 适配
          </button>
        </div>
      </div>

      {/* React Flow Interactive Canvas */}
      <ReactFlow
        nodes={managedNodes}
        edges={rfEdges}
        onNodesChange={onNodesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        fitView
        fitViewOptions={{ padding: 0.12, maxZoom: 1.15 }}
        minZoom={0.35}
        maxZoom={2.0}
        onNodeClick={(_, node) => {
          const raw = (node.data as any)?.raw as GraphNodeData
          setSelectedNode(raw)
          setSelectedEdge(null)
        }}
        onNodeDoubleClick={(_, node) => {
          const raw = (node.data as any)?.raw as GraphNodeData
          if (layer === 'L1') {
            onLayerChange('L2')
          } else if (layer === 'L2') {
            onLayerChange('L3')
            if (onSelectNodeForLineage) onSelectNodeForLineage(raw.id)
          } else if (onSelectNodeForLineage) {
            onSelectNodeForLineage(raw.id)
          }
        }}
        onEdgeClick={(_, edge) => {
          const raw = (edge.data as any)?.raw as GraphEdgeData
          setSelectedEdge(raw)
          setSelectedNode(null)
        }}
        onPaneClick={() => {
          setSelectedNode(null)
          setSelectedEdge(null)
        }}
      >
        <Background color="#d6dde6" gap={22} size={1} />
        <Controls position="bottom-right" style={{ marginBottom: 10 }} />
        {layer !== 'L1' && (
          <MiniMap
            position="bottom-right"
            style={{ marginBottom: 10, marginRight: 46, height: 74, width: 120, border: '1px solid #e2e8f0', borderRadius: 6 }}
            nodeColor={(n) => {
              const raw = (n.data as any)?.raw as GraphNodeData
              if (!raw) return '#94a3b8'
              if (raw.kind === 'workflow') return raw.side === 'A' ? '#1d4ed8' : '#0f766e'
              if (isIsolatedStore(raw)) return '#059669'
              if (isSharedStore(raw)) return '#dc2626'
              if (raw.decision === 'quarantine' || raw.status === 'ambiguous_owner') return '#d97706'
              return '#94a3b8'
            }}
          />
        )}
      </ReactFlow>

      {/* Compact Semantic Legend */}
      <div className="graph-legend-bar">
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#1d4ed8' }} /> 原件 A</span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#0f766e' }} /> 副本 B</span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#dc2626' }} /> 危险共享/污染</span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#d97706' }} /> 歧义/待复核</span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#059669' }} /> 已隔离安全</span>
        <span style={{ color: '#64748b' }}>单击查看证据 · 双击下钻</span>
      </div>

      {/* Floating Entity / Edge Evidence & Direct-Intervention Card */}
      {(selectedNode || selectedEdge) && (
        <div className="graph-inspector-card">
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              padding: '10px 14px',
              background: 'var(--bg-subtle)',
              borderBottom: '1px solid var(--border)',
            }}
          >
            <strong style={{ fontSize: 13 }}>{selectedNode ? '实体证据与直接干预' : '关系与传播路径'}</strong>
            <button className="tg-btn xs ghost" onClick={() => { setSelectedNode(null); setSelectedEdge(null) }}>
              <X size={14} />
            </button>
          </div>
          <div style={{ padding: 14, overflowY: 'auto', fontSize: 12.5 }}>
            {selectedNode && (
              <>
                <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>{cleanText(selectedNode.label)}</div>
                {experienceMode === 'pro' && (
                  <div className="mono" style={{ fontSize: 11, color: '#64748b', marginBottom: 8, wordBreak: 'break-all' }}>{selectedNode.id}</div>
                )}
                {selectedNode.subtitle && (
                  <div style={{ color: 'var(--ink-secondary)', marginBottom: 10 }}>{cleanText(selectedNode.subtitle)}</div>
                )}

                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
                  {layer !== 'L3' && (
                    <button className="tg-btn xs primary" onClick={() => onLayerChange(layer === 'L1' ? 'L2' : 'L3')}>
                      展开下层证据 ({layer === 'L1' ? 'L2 资源' : 'L3 因果'})
                    </button>
                  )}
                  {layer !== 'L1' && onSelectNodeForLineage && (
                    <button className="tg-btn xs" onClick={() => onSelectNodeForLineage(selectedNode.id)}>
                      反向追踪来源链
                    </button>
                  )}
                  {matchingQuarantine && onSelectQuarantineItem && (
                    <button className="tg-btn xs brand" onClick={() => onSelectQuarantineItem(matchingQuarantine.item_id)}>
                      前往隔离队列裁决
                    </button>
                  )}
                </div>

                {/* Direct Node-Level Intervention Shortcuts on Shared Resource Nodes! */}
                {isSharedStore(selectedNode) && onQuickInterveneNode && (
                  <div style={{ padding: '9px 10px', background: '#fff7ed', border: '1px solid #fed7aa', borderRadius: 8, marginBottom: 10 }}>
                    <div style={{ fontSize: 11.5, fontWeight: 700, color: '#c2410c', marginBottom: 6 }}>
                      直接从该共享节点发起反事实修复分支：
                    </div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                      <button
                        className="tg-btn xs"
                        onClick={() => onQuickInterveneNode(selectedNode, 'isolate_keep_history')}
                      >
                        仅隔离(保留历史)
                      </button>
                      <button
                        className="tg-btn xs"
                        onClick={() => onQuickInterveneNode(selectedNode, 'isolate_clear_history')}
                      >
                        隔离并清空历史
                      </button>
                      <button
                        className="tg-btn xs brand"
                        onClick={() => onQuickInterveneNode(selectedNode, 'post_pollution_selective_recovery')}
                      >
                        全量隔离 + 选择性恢复
                      </button>
                    </div>
                  </div>
                )}

                {selectedNode.metadata?.full_input && (
                  <div style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: 11, fontWeight: 700, color: '#64748b', marginBottom: 3 }}>完整用户输入</div>
                    <div className="code-box">{cleanText(selectedNode.metadata.full_input)}</div>
                  </div>
                )}
                {selectedNode.metadata?.full_reply && (
                  <div style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: 11, fontWeight: 700, color: '#64748b', marginBottom: 3 }}>完整 Agent 实际回复</div>
                    <div className="code-box">{cleanText(selectedNode.metadata.full_reply)}</div>
                  </div>
                )}
                {experienceMode === 'pro' && selectedNode.metadata && Object.keys(selectedNode.metadata).length > 0 && (
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: '#64748b', marginBottom: 3 }}>专业模式 · 原始证据元数据</div>
                    <pre className="code-box">{JSON.stringify(selectedNode.metadata, null, 2)}</pre>
                  </div>
                )}
              </>
            )}

            {selectedEdge && (
              <>
                <div className="mono" style={{ padding: '8px 10px', background: 'var(--bg-subtle)', borderRadius: 6, marginBottom: 10, fontSize: 11.5 }}>
                  {selectedEdge.source} → {selectedEdge.label || selectedEdge.relation} → {selectedEdge.target}
                </div>
                <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
                  <span className={`tg-pill ${selectedEdge.confidence === 'inferred' ? 'warn' : 'pass'}`}>
                    {selectedEdge.confidence === 'inferred' ? '推测/歧义路径' : '已确认关系'}
                  </span>
                </div>
                {experienceMode === 'pro' && selectedEdge.evidence && (
                  <pre className="code-box">{JSON.stringify(selectedEdge.evidence, null, 2)}</pre>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export function GraphCanvas(props: GraphCanvasProps) {
  return (
    <ReactFlowProvider>
      <GraphCanvasInner {...props} />
    </ReactFlowProvider>
  )
}
