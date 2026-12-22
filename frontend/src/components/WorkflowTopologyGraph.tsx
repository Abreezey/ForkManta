import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Cpu,
  Database,
  GitBranch,
  HardDrive,
  Layers,
  Maximize2,
  ShieldAlert,
  ShieldOff,
  Sparkles,
  Wrench,
  X,
  Zap,
} from 'lucide-react'
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useNodesState,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import type {
  ExecutionCoverage,
  GenericNodeReport,
  NodeCoverageInfo,
  WorkflowTopology,
  WorkflowTopologyEdge,
  WorkflowTopologyNode,
} from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface WorkflowTopologyGraphProps {
  topology: WorkflowTopology
  mode: 'understanding' | 'coverage'
  nodeReports?: GenericNodeReport[] | null
  nodeToFields?: Record<string, string[]> | null
  coverage?: ExecutionCoverage | null
  highlightedNodes?: Set<string> | null
  selectedNodeName?: string | null
  focusNodeName?: string | null
  modifiedNodeNames?: Set<string> | null
  onSelectNode?: (nodeName: string | null) => void
  topLeftSlot?: React.ReactNode
}

function inferNodeCategory(shortType: string, reportCat?: string): string {
  const st = (shortType || '').toLowerCase()
  if (st.includes('trigger') || st === 'webhook') return 'trigger'
  if (st === 'if' || st === 'switch' || st === 'filter') return 'routing'
  if (st === 'set' || st === 'merge' || st === 'splitout' || st === 'aggregate') return 'transform'
  if (st === 'agent' || st.includes('chainllm')) return 'agent'
  if (st.startsWith('lmchat') || st.includes('openai') && !st.includes('tool')) return 'llm'
  if (st.startsWith('memory')) return 'memory'
  if (st.includes('postgres') || st.includes('redis') || st.includes('qdrant') || st.includes('vectorstore')) return 'storage'
  if (st.includes('tool') || st.includes('mcp') || reportCat === 'external_side_effect_tool') return 'tool'
  if (st.includes('respond') || st.includes('noop')) return 'output'
  return 'other'
}

function inferStore(shortType: string, reportStore?: string): string | undefined {
  if (reportStore) return reportStore
  const st = (shortType || '').toLowerCase()
  if (st.includes('postgres')) return 'postgres'
  if (st.includes('redis')) return 'redis'
  if (st.includes('qdrant')) return 'qdrant'
  return undefined
}

function normalizeTopology(
  topology: WorkflowTopology,
  nodeReports?: GenericNodeReport[] | null,
  nodeToFields?: Record<string, string[]> | null,
): { nodes: WorkflowTopologyNode[]; edges: WorkflowTopologyEdge[] } {
  const repMap = new Map((nodeReports || []).map((r) => [r.name, r]))
  const nodes: WorkflowTopologyNode[] = (topology.nodes || []).map((raw) => {
    const rep = repMap.get(raw.name)
    const cat = raw.category || inferNodeCategory(raw.short_type || raw.type, rep?.category)
    const store = inferStore(raw.short_type || raw.type, raw.store || rep?.store)
    return {
      ...raw,
      category: cat,
      store,
      safety: raw.safety || rep?.safety,
      reason: raw.reason || rep?.reason,
      on_active_path: raw.on_active_path ?? rep?.on_active_path,
      used_fields: raw.used_fields || nodeToFields?.[raw.name] || [],
    }
  })

  let edges: WorkflowTopologyEdge[] = []
  if (Array.isArray(topology.edges) && topology.edges.length > 0) {
    edges = topology.edges
  } else if (topology.connections && typeof topology.connections === 'object') {
    const seen = new Set<string>()
    let idx = 0
    for (const [srcName, byType] of Object.entries(topology.connections)) {
      if (!byType || typeof byType !== 'object') continue
      for (const [connType, outputs] of Object.entries(byType)) {
        if (!Array.isArray(outputs)) continue
        outputs.forEach((branchList, outIdx) => {
          if (!Array.isArray(branchList)) return
          branchList.forEach((conn) => {
            if (!conn || !conn.node) return
            const key = `${srcName}::${connType}::${outIdx}::${conn.node}`
            if (seen.has(key)) return
            seen.add(key)
            idx += 1
            const lbl =
              connType === 'ai_languageModel'
                ? 'LLM'
                : connType === 'ai_memory'
                  ? '记忆'
                  : connType === 'ai_tool'
                    ? '工具'
                    : connType === 'ai_embedding'
                      ? '嵌入'
                      : connType === 'ai_vectorStore'
                        ? '向量'
                        : outputs.length > 1
                          ? outIdx === 0
                            ? 'True'
                            : outIdx === 1
                              ? 'False'
                              : `分支 ${outIdx}`
                          : undefined
            edges.push({
              id: `te-${idx}`,
              source: srcName,
              target: conn.node,
              connection_type: connType,
              output_index: outIdx,
              label: lbl,
            })
          })
        })
      }
    }
  }

  return { nodes, edges }
}

function catIcon(cat: string, store?: string) {
  if (cat === 'trigger') return <Zap size={14} />
  if (cat === 'agent') return <Bot size={15} />
  if (cat === 'llm') return <Cpu size={14} />
  if (cat === 'routing') return <GitBranch size={14} />
  if (store === 'qdrant') return <Sparkles size={14} />
  if (store === 'redis') return <HardDrive size={14} />
  if (cat === 'memory' || cat === 'storage' || store === 'postgres') return <Database size={14} />
  if (cat === 'tool') return <Wrench size={14} />
  return <Layers size={14} />
}

const CAT_LABEL: Record<string, string> = {
  trigger: '业务入口',
  routing: '路由条件',
  transform: '字段整理',
  agent: 'AI AGENT',
  llm: '模型调用',
  memory: '长期记忆',
  storage: '持久化存储',
  tool: '外部工具',
  output: '响应输出',
  other: '流程节点',
}

function TopologyCardNode({ data }: NodeProps) {
  const n = data.raw as WorkflowTopologyNode
  const mode = data.mode as 'understanding' | 'coverage'
  const cov = (data.cov as NodeCoverageInfo | undefined) || undefined
  const highlighted = Boolean(data.highlighted)
  const dimmed = Boolean(data.dimmed)
  const selected = Boolean(data.selected)
  const modified = Boolean(data.modified)

  let accent = '#334155'
  let bg = '#ffffff'
  let borderStyle: 'solid' | 'dashed' = 'solid'
  let badgeText = ''
  let badgeCls = 'neutral'

  if (mode === 'coverage' && cov) {
    if (cov.exec_state === 'executed') {
      accent = n.category === 'memory' || n.category === 'storage' ? '#0f766e' : '#1d4ed8'
      bg = '#f8fbff'
      badgeText = `✓ 已执行 (${cov.executed_count}次)`
      badgeCls = 'pass'
    } else if (cov.exec_state === 'error') {
      accent = '#dc2626'
      bg = '#fff5f5'
      badgeText = '✗ 执行报错'
      badgeCls = 'fail'
    } else if (cov.exec_state === 'mocked' || cov.exec_state === 'bypassed' || cov.exec_state === 'bypassed_passthrough') {
      accent = '#d97706'
      bg = '#fffbeb'
      borderStyle = 'dashed'
      badgeText = cov.exec_state === 'mocked' ? '受控模拟' : cov.exec_state === 'bypassed_passthrough' ? '旁路透传' : '安全旁路'
      badgeCls = 'warn'
    } else {
      accent = '#94a3b8'
      bg = '#f8fafc'
      borderStyle = 'dashed'
      badgeText = '未触发'
      badgeCls = 'neutral'
    }
  } else {
    if (n.safety === 'blocked') {
      accent = '#dc2626'
      bg = '#fff5f5'
      badgeText = '安全拦截'
      badgeCls = 'fail'
    } else if (n.safety === 'stubbed' || n.safety === 'disabled_off_path') {
      accent = '#d97706'
      bg = '#fffbeb'
      borderStyle = 'dashed'
      badgeText = n.safety === 'stubbed' ? '受控替代' : '旁路禁用'
      badgeCls = 'warn'
    } else if (n.safety === 'adaptable') {
      accent = '#1d4ed8'
      bg = '#f8fbff'
      badgeText = '自动适配'
      badgeCls = 'agent-a'
    } else if (n.category === 'trigger') {
      accent = '#e04f16'
      bg = '#fff8f5'
      badgeText = '事件入口'
      badgeCls = 'brand'
    } else if (n.category === 'agent') {
      accent = '#1d4ed8'
      bg = '#f8fbff'
      badgeText = '核心 Agent'
      badgeCls = 'agent-a'
    } else if (n.category === 'memory' || n.category === 'storage') {
      accent = '#0f766e'
      bg = '#f0fdfa'
      badgeText = (n.store || '存储').toUpperCase()
      badgeCls = 'agent-b'
    } else {
      accent = '#475569'
      bg = '#ffffff'
      badgeText = '原生保留'
      badgeCls = 'pass'
    }
  }

  if (modified) {
    accent = '#059669'
    bg = '#ecfdf5'
    badgeText = '★ 已隔离修改'
    badgeCls = 'pass'
  }

  const branchHits = cov?.branch_hits || []
  const avgMs = cov && cov.executed_count > 0 && cov.total_ms ? Math.round(cov.total_ms / cov.executed_count) : null

  return (
    <div
      style={{
        width: 232,
        minHeight: 84,
        background: bg,
        border: `${selected || highlighted ? 2 : 1.5}px ${borderStyle} ${selected || highlighted ? '#e04f16' : accent}`,
        borderLeft: `5px solid ${accent}`,
        borderRadius: 10,
        padding: '9px 11px',
        boxShadow: selected || highlighted ? '0 0 0 4px rgba(224,79,22,0.16), 0 8px 20px rgba(15,23,42,0.10)' : '0 2px 8px rgba(15,23,42,0.06)',
        opacity: dimmed ? 0.28 : 1,
        transition: 'opacity 0.16s, box-shadow 0.16s, border-color 0.16s',
        cursor: 'pointer',
      }}
    >
      <Handle type="target" position={Position.Left} style={{ width: 8, height: 8, background: accent, border: '2px solid #fff' }} />
      <Handle type="target" id="bottom-in" position={Position.Bottom} style={{ width: 7, height: 7, background: accent, border: '2px solid #fff' }} />

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 5, marginBottom: 4 }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 10.5, fontWeight: 750, color: accent }}>
          {catIcon(n.category || 'other', n.store)}
          {CAT_LABEL[n.category || 'other'] || '节点'}
        </span>
        {badgeText && (
          <span className={`tg-pill ${badgeCls}`} style={{ fontSize: 10, padding: '1px 6px' }}>
            {badgeText}
          </span>
        )}
      </div>

      <div
        style={{
          fontSize: 13,
          fontWeight: 750,
          color: '#0f172a',
          lineHeight: 1.3,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
        title={n.name}
      >
        {n.name}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4, marginTop: 4 }}>
        <span className="mono" style={{ fontSize: 10.5, color: '#64748b', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {n.short_type}
        </span>
        {avgMs != null && cov?.exec_state === 'executed' && (
          <span className="mono" style={{ fontSize: 10, color: '#475569', flexShrink: 0 }}>
            {avgMs}ms
          </span>
        )}
      </div>

      {branchHits.length > 0 && (
        <div style={{ display: 'flex', gap: 4, marginTop: 5, flexWrap: 'wrap' }}>
          {branchHits.map((b) => (
            <span key={b} className="tg-pill pass mono" style={{ fontSize: 9.5, padding: '0px 5px' }}>
              {b === 0 ? '命中 True [0]' : b === 1 ? '命中 False [1]' : `命中分支 [${b}]`}
            </span>
          ))}
        </div>
      )}

      {mode === 'understanding' && (n.used_fields?.length || 0) > 0 && (
        <div style={{ display: 'flex', gap: 3, marginTop: 5, flexWrap: 'wrap' }}>
          {(n.used_fields || []).slice(0, 2).map((f) => (
            <span
              key={f}
              className="mono"
              style={{
                fontSize: 9.5,
                background: '#eef2ff',
                color: '#3730a3',
                padding: '0 5px',
                borderRadius: 4,
                maxWidth: 196,
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              {f}
            </span>
          ))}
          {(n.used_fields || []).length > 2 && (
            <span className="mono" style={{ fontSize: 9.5, color: '#64748b' }}>
              +{(n.used_fields || []).length - 2}
            </span>
          )}
        </div>
      )}

      <Handle type="source" position={Position.Right} style={{ width: 8, height: 8, background: accent, border: '2px solid #fff' }} />
      <Handle type="source" id="top-out" position={Position.Top} style={{ width: 7, height: 7, background: accent, border: '2px solid #fff' }} />
    </div>
  )
}

const topoNodeTypes = { topo: TopologyCardNode }

function computeTopologyPositions(
  nodes: WorkflowTopologyNode[],
  edges: WorkflowTopologyEdge[],
): Record<string, { x: number; y: number }> {
  const byName = new Map(nodes.map((n) => [n.name, n]))
  const mainAdj = new Map<string, string[]>()
  const inDeg = new Map<string, number>()
  const subParents = new Map<string, string>()

  for (const n of nodes) {
    mainAdj.set(n.name, [])
    inDeg.set(n.name, 0)
  }

  for (const e of edges) {
    const ctype = String(e.connection_type || 'main')
    if (ctype === 'main') {
      if (byName.has(e.source) && byName.has(e.target)) {
        mainAdj.get(e.source)!.push(e.target)
        inDeg.set(e.target, (inDeg.get(e.target) || 0) + 1)
      }
    } else if (byName.has(e.source) && byName.has(e.target)) {
      subParents.set(e.source, e.target)
    }
  }

  const mainNodes = nodes.filter((n) => !subParents.has(n.name))
  const col = new Map<string, number>()
  const q: string[] = []

  for (const n of mainNodes) {
    if (n.category === 'trigger' || (inDeg.get(n.name) || 0) === 0) {
      col.set(n.name, 0)
      q.push(n.name)
    }
  }

  let guard = 0
  while (q.length && guard < 400) {
    guard += 1
    const u = q.shift()!
    const cu = col.get(u) ?? 0
    for (const v of mainAdj.get(u) || []) {
      const nextC = Math.max(col.get(v) ?? 0, cu + 1)
      if (col.get(v) !== nextC) {
        col.set(v, nextC)
        q.push(v)
      }
    }
  }

  for (const n of mainNodes) {
    if (!col.has(n.name)) col.set(n.name, 0)
  }

  const cols = new Map<number, WorkflowTopologyNode[]>()
  for (const n of mainNodes) {
    const c = col.get(n.name) || 0
    if (!cols.has(c)) cols.set(c, [])
    cols.get(c)!.push(n)
  }

  const pos: Record<string, { x: number; y: number }> = {}
  const colX = 294
  const rowY = 128

  for (const [c, list] of Array.from(cols.entries()).sort((a, b) => a[0] - b[0])) {
    list.sort((a, b) => (a.position?.[1] ?? 0) - (b.position?.[1] ?? 0))
    list.forEach((n, i) => {
      pos[n.name] = { x: 28 + c * colX, y: 36 + i * rowY }
    })
  }

  const subsByAgent = new Map<string, WorkflowTopologyNode[]>()
  for (const [subName, agentName] of subParents.entries()) {
    const n = byName.get(subName)
    if (!n) continue
    if (!subsByAgent.has(agentName)) subsByAgent.set(agentName, [])
    subsByAgent.get(agentName)!.push(n)
  }

  let maxMainY = 180
  for (const p of Object.values(pos)) {
    if (p.y > maxMainY) maxMainY = p.y
  }

  for (const [agentName, subs] of subsByAgent.entries()) {
    const ap = pos[agentName] || { x: 320, y: 36 }
    const baseY = Math.max(ap.y + 156, maxMainY + 148)
    const startX = Math.max(24, ap.x - ((subs.length - 1) * 256) / 2)
    subs.forEach((sn, idx) => {
      pos[sn.name] = { x: startX + idx * 256, y: baseY }
    })
  }

  return pos
}

function WorkflowTopologyGraphInner({
  topology,
  mode,
  nodeReports,
  nodeToFields,
  coverage,
  highlightedNodes,
  selectedNodeName,
  focusNodeName,
  modifiedNodeNames,
  onSelectNode,
  topLeftSlot,
}: WorkflowTopologyGraphProps) {
  const { fitView, setCenter } = useReactFlow()
  const [internalSelected, setInternalSelected] = useState<string | null>(null)
  const activeSelected = selectedNodeName !== undefined ? selectedNodeName : internalSelected

  const norm = useMemo(() => normalizeTopology(topology, nodeReports, nodeToFields), [topology, nodeReports, nodeToFields])
  const positions = useMemo(() => computeTopologyPositions(norm.nodes, norm.edges), [norm.nodes, norm.edges])
  const nodeMap = useMemo(() => new Map(norm.nodes.map((n) => [n.name, n])), [norm.nodes])
  const covMap = useMemo(() => coverage?.node_coverage_map || {}, [coverage])

  const computedNodes = useMemo<Node[]>(() => {
    const hasHL = Boolean(highlightedNodes && highlightedNodes.size > 0)
    return norm.nodes.map((n) => {
      const p = positions[n.name] || { x: 40, y: 40 }
      const isHL = Boolean(highlightedNodes && highlightedNodes.has(n.name))
      const isSel = activeSelected === n.name
      return {
        id: n.name,
        type: 'topo',
        position: p,
        data: {
          raw: n,
          mode,
          cov: covMap[n.name],
          highlighted: isHL,
          dimmed: hasHL && !isHL && !isSel,
          selected: isSel,
          modified: Boolean(modifiedNodeNames && modifiedNodeNames.has(n.name)),
        },
      }
    })
  }, [norm.nodes, positions, mode, covMap, highlightedNodes, activeSelected, modifiedNodeNames])

  const [managedNodes, setManagedNodes, onNodesChange] = useNodesState(computedNodes)
  useEffect(() => {
    setManagedNodes(computedNodes)
  }, [computedNodes, setManagedNodes])

  const rfEdges = useMemo<Edge[]>(() => {
    const valid = new Set(norm.nodes.map((n) => n.name))
    return norm.edges
      .filter((e) => valid.has(e.source) && valid.has(e.target))
      .map((e) => {
        const isAiSub = String(e.connection_type || 'main') !== 'main'
        const srcCov = covMap[e.source]
        const tgtCov = covMap[e.target]
        let stroke = isAiSub ? '#6366f1' : '#64748b'
        let animated = false
        let strokeWidth = 1.8

        if (mode === 'coverage' && coverage) {
          if (srcCov?.exec_state === 'executed' && tgtCov?.exec_state === 'executed') {
            stroke = '#1d4ed8'
            strokeWidth = 2.5
            animated = !isAiSub
          } else if (srcCov?.exec_state === 'error' || tgtCov?.exec_state === 'error') {
            stroke = '#dc2626'
            strokeWidth = 2.5
          } else {
            stroke = '#cbd5e1'
            strokeWidth = 1.4
          }
        } else if (highlightedNodes && highlightedNodes.size > 0) {
          if (highlightedNodes.has(e.source) || highlightedNodes.has(e.target)) {
            stroke = '#e04f16'
            strokeWidth = 2.4
          }
        }

        return {
          id: e.id,
          source: e.source,
          target: e.target,
          sourceHandle: isAiSub ? 'top-out' : undefined,
          targetHandle: isAiSub ? 'bottom-in' : undefined,
          label: e.label || undefined,
          animated,
          style: {
            stroke,
            strokeWidth,
            strokeDasharray: isAiSub ? '5 4' : undefined,
          },
          labelStyle: { fontSize: 10.5, fontWeight: 700, fill: '#334155' },
          labelBgStyle: { fill: '#ffffff', fillOpacity: 0.92 },
          markerEnd: { type: MarkerType.ArrowClosed, width: 15, height: 15, color: stroke },
        }
      })
  }, [norm.edges, norm.nodes, mode, coverage, covMap, highlightedNodes])

  const sig = useMemo(() => norm.nodes.map((n) => n.name).join('|'), [norm.nodes])
  useEffect(() => {
    const t = setTimeout(() => fitView({ padding: 0.14, maxZoom: 1.08, duration: 220 }), 120)
    return () => clearTimeout(t)
  }, [sig, mode, fitView])

  useEffect(() => {
    if (focusNodeName && positions[focusNodeName]) {
      const p = positions[focusNodeName]
      setCenter(p.x + 116, p.y + 42, { zoom: 1.0, duration: 300 })
      setInternalSelected(focusNodeName)
      if (onSelectNode) onSelectNode(focusNodeName)
    }
  }, [focusNodeName, positions, setCenter, onSelectNode])

  const selNodeObj = activeSelected ? nodeMap.get(activeSelected) || null : null
  const selCovObj = activeSelected ? covMap[activeSelected] || null : null

  return (
    <div style={{ flex: 1, minHeight: 0, position: 'relative', background: '#fafbfc' }}>
      <div className="graph-overlay-top">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          {topLeftSlot}
        </div>
        <div className="graph-pill-bar">
          <span className="mono" style={{ fontSize: 11, color: '#475569' }}>
            {norm.nodes.length} 节点 · {norm.edges.length} 连线
          </span>
          <button
            className="tg-btn xs ghost"
            onClick={() => fitView({ padding: 0.14, maxZoom: 1.08, duration: 240 })}
          >
            <Maximize2 size={12} /> 适配画布
          </button>
        </div>
      </div>

      <ReactFlow
        nodes={managedNodes}
        edges={rfEdges}
        onNodesChange={onNodesChange}
        nodeTypes={topoNodeTypes}
        fitView
        fitViewOptions={{ padding: 0.14, maxZoom: 1.08 }}
        minZoom={0.35}
        maxZoom={1.8}
        onNodeClick={(_, node) => {
          setInternalSelected(node.id)
          if (onSelectNode) onSelectNode(node.id)
        }}
        onPaneClick={() => {
          setInternalSelected(null)
          if (onSelectNode) onSelectNode(null)
        }}
      >
        <Background color="#dbe2ea" gap={22} size={1} />
        <Controls position="bottom-right" style={{ marginBottom: 10 }} />
        <MiniMap
          position="bottom-right"
          style={{ marginBottom: 10, marginRight: 46, height: 68, width: 116, border: '1px solid #e2e8f0', borderRadius: 6 }}
          nodeColor={(n) => {
            const raw = (n.data as any)?.raw as WorkflowTopologyNode
            const cov = (n.data as any)?.cov as NodeCoverageInfo | undefined
            if (mode === 'coverage' && cov) {
              if (cov.exec_state === 'executed') return '#1d4ed8'
              if (cov.exec_state === 'error') return '#dc2626'
              if (cov.exec_state === 'mocked' || cov.exec_state === 'bypassed') return '#d97706'
              return '#cbd5e1'
            }
            if (raw?.safety === 'blocked') return '#dc2626'
            if (raw?.category === 'agent') return '#1d4ed8'
            if (raw?.category === 'memory' || raw?.category === 'storage') return '#0f766e'
            return '#64748b'
          }}
        />
      </ReactFlow>

      <div className="graph-legend-bar">
        {mode === 'coverage' ? (
          <>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#1d4ed8' }} /> 真实已执行</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#94a3b8' }} /> 未触发/跳过</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#d97706' }} /> 受控旁路</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#dc2626' }} /> 节点报错</span>
            <span style={{ color: '#64748b' }}>单击节点查看执行证据与字段依赖</span>
          </>
        ) : (
          <>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#e04f16' }} /> 业务入口</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#1d4ed8' }} /> Agent / 适配</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#0f766e' }} /> 记忆 / 存储</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#d97706' }} /> 受控替代</span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}><i style={{ width: 8, height: 8, borderRadius: 2, background: '#dc2626' }} /> 拒绝拦截</span>
          </>
        )}
      </div>

      {selNodeObj && (
        <div className="graph-inspector-card" style={{ width: 326 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              padding: '9px 12px',
              background: 'var(--bg-subtle)',
              borderBottom: '1px solid var(--border)',
            }}
          >
            <strong style={{ fontSize: 12.5 }}>节点结构与执行证据</strong>
            <button
              className="tg-btn xs ghost"
              onClick={() => {
                setInternalSelected(null)
                if (onSelectNode) onSelectNode(null)
              }}
            >
              <X size={13} />
            </button>
          </div>
          <div style={{ padding: 12, fontSize: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div>
              <div style={{ fontWeight: 750, fontSize: 13.5 }}>{selNodeObj.name}</div>
              <div className="mono" style={{ fontSize: 11, color: '#64748b' }}>{selNodeObj.type}</div>
            </div>

            {selNodeObj.reason && (
              <div style={{ color: 'var(--ink-secondary)', background: '#f8fafc', padding: '6px 8px', borderRadius: 6, border: '1px solid var(--border)' }}>
                {cleanText(selNodeObj.reason)}
              </div>
            )}

            {selCovObj && (
              <div
                style={{
                  padding: '7px 9px',
                  borderRadius: 7,
                  background: selCovObj.exec_state === 'error' ? '#fef2f2' : selCovObj.exec_state === 'executed' ? '#eff6ff' : '#f8fafc',
                  border: '1px solid var(--border)',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                  <span style={{ fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                    {selCovObj.exec_state === 'executed' ? (
                      <CheckCircle2 size={13} color="#059669" />
                    ) : selCovObj.exec_state === 'error' ? (
                      <ShieldAlert size={13} color="#dc2626" />
                    ) : selCovObj.exec_state === 'mocked' || selCovObj.exec_state === 'bypassed' ? (
                      <ShieldOff size={13} color="#d97706" />
                    ) : (
                      <AlertTriangle size={13} color="#64748b" />
                    )}
                    实机执行：{selCovObj.exec_state === 'executed' ? `已执行 ${selCovObj.executed_count} 次` : selCovObj.exec_state === 'error' ? '执行报错' : selCovObj.exec_state === 'mocked' ? '受控模拟' : selCovObj.exec_state === 'bypassed' ? '安全旁路' : '未触发'}
                  </span>
                </div>
                {selCovObj.sides?.length > 0 && (
                  <div className="mono" style={{ fontSize: 10.5, color: '#475569' }}>涉及侧别: {selCovObj.sides.join(', ')}</div>
                )}
                {selCovObj.branch_hits && selCovObj.branch_hits.length > 0 && (
                  <div style={{ fontSize: 11, color: '#065f46', marginTop: 3 }}>
                    命中输出分支: {selCovObj.branch_hits.map((b) => (b === 0 ? 'True [0]' : b === 1 ? 'False [1]' : `[${b}]`)).join(', ')}
                  </div>
                )}
                {(selCovObj.errors || []).length > 0 && (
                  <div style={{ fontSize: 11, color: '#b91c1c', marginTop: 4 }}>{selCovObj.errors!.join(' ; ')}</div>
                )}
              </div>
            )}

            {(selNodeObj.used_fields?.length || 0) > 0 && (
              <div>
                <div style={{ fontSize: 11, fontWeight: 700, color: '#64748b', marginBottom: 4 }}>该节点依赖的业务输入字段</div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {(selNodeObj.used_fields || []).map((f) => (
                    <span key={f} className="tg-pill agent-a mono" style={{ fontSize: 10.5 }}>
                      {f}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export function WorkflowTopologyGraph(props: WorkflowTopologyGraphProps) {
  return (
    <ReactFlowProvider>
      <WorkflowTopologyGraphInner {...props} />
    </ReactFlowProvider>
  )
}
