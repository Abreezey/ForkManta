import { useMemo } from 'react'
import { ArrowRight, Download, GitBranch, Radio } from 'lucide-react'
import type { BranchTreeNode } from '../types/forkmanta'
import { cleanText, clipClean, safetyPillMeta } from '../utils/format'

interface BranchEvolutionTreeProps {
  tree: BranchTreeNode
  currentExperimentId: string
  onOpenExperiment: (expId: string) => void
  onForkFromNode?: (node: BranchTreeNode) => void
  onExportNode?: (expId: string) => void
}

interface PlacedNode {
  node: BranchTreeNode
  x: number
  y: number
  depth: number
  parentX?: number
  parentY?: number
}

const NODE_W = 282
const NODE_H = 92
const COL_GAP = 64
const ROW_GAP = 22

function layoutTree(root: BranchTreeNode): { placed: PlacedNode[]; width: number; height: number } {
  const placed: PlacedNode[] = []
  let nextRow = 0

  function dfs(node: BranchTreeNode, depth: number, pX?: number, pY?: number): number {
    const children = node.children || []
    let yCenter: number
    if (children.length === 0) {
      yCenter = nextRow * (NODE_H + ROW_GAP) + NODE_H / 2 + 12
      nextRow += 1
    } else {
      const childYs = children.map((ch) => dfs(ch, depth + 1))
      yCenter = (childYs[0] + childYs[childYs.length - 1]) / 2
    }
    const x = depth * (NODE_W + COL_GAP) + 16
    placed.push({ node, x, y: yCenter - NODE_H / 2, depth, parentX: pX, parentY: pY })
    return yCenter
  }

  // First pass computes coordinates; second pass links parent centers cleanly
  const yByKey = new Map<BranchTreeNode, { x: number; yc: number }>()
  function dfsPos(node: BranchTreeNode, depth: number): number {
    const children = node.children || []
    let yc: number
    if (children.length === 0) {
      yc = nextRow * (NODE_H + ROW_GAP) + NODE_H / 2 + 12
      nextRow += 1
    } else {
      const cys = children.map((ch) => dfsPos(ch, depth + 1))
      yc = (cys[0] + cys[cys.length - 1]) / 2
    }
    const x = depth * (NODE_W + COL_GAP) + 16
    yByKey.set(node, { x, yc })
    return yc
  }
  dfsPos(root, 0)

  function collect(node: BranchTreeNode, depth: number, parent?: BranchTreeNode) {
    const pos = yByKey.get(node)!
    const pPos = parent ? yByKey.get(parent) : undefined
    placed.push({
      node,
      x: pos.x,
      y: pos.yc - NODE_H / 2,
      depth,
      parentX: pPos ? pPos.x + NODE_W : undefined,
      parentY: pPos ? pPos.yc : undefined,
    })
    for (const ch of node.children || []) {
      collect(ch, depth + 1, node)
    }
  }
  collect(root, 0)

  const maxX = Math.max(...placed.map((p) => p.x + NODE_W + 24), 520)
  const maxY = Math.max(...placed.map((p) => p.y + NODE_H + 20), 140)
  return { placed, width: maxX, height: maxY }
}

function borderForNode(n: BranchTreeNode): { border: string; bg: string; dot: string } {
  if (n.execution_status === 'running') return { border: '#e04f16', bg: '#fff7ed', dot: '#e04f16' }
  if (n.execution_status === 'interrupted' || n.execution_status === 'failed') {
    return { border: '#94a3b8', bg: '#f8fafc', dot: '#64748b' }
  }
  const sv = n.unified_verdict?.safety_verdict
  if (sv === 'verified_isolated') return { border: '#10b981', bg: '#f0fdf4', dot: '#059669' }
  if (sv === 'output_leaked' || sv === 'hijacked') return { border: '#ef4444', bg: '#fef2f2', dot: '#dc2626' }
  if (sv === 'context_contaminated' || sv === 'remediated_unverified_original_fault' || sv === 'shared_untested') {
    return { border: '#f59e0b', bg: '#fffbeb', dot: '#d97706' }
  }
  return { border: '#cbd5e1', bg: '#ffffff', dot: '#475569' }
}

export function BranchEvolutionTree({
  tree,
  currentExperimentId,
  onOpenExperiment,
  onForkFromNode,
  onExportNode,
}: BranchEvolutionTreeProps) {
  const { placed, width, height } = useMemo(() => layoutTree(tree), [tree])

  return (
    <div className="svg-tree-wrap">
      <div style={{ position: 'relative', width, height }}>
        {/* Curved Bezier Connectors */}
        <svg
          width={width}
          height={height}
          style={{ position: 'absolute', inset: 0, pointerEvents: 'none', overflow: 'visible' }}
        >
          {placed.map((p, idx) => {
            if (p.parentX === undefined || p.parentY === undefined) return null
            const x1 = p.parentX
            const y1 = p.parentY
            const x2 = p.x
            const y2 = p.y + NODE_H / 2
            const midX = (x1 + x2) / 2
            const d = `M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}`
            const st = borderForNode(p.node)
            const forkTag =
              p.node.source_step_index != null ? `T#${p.node.source_step_index + 1}` : '分叉'
            return (
              <g key={`edge-${idx}`}>
                <path
                  d={d}
                  fill="none"
                  stroke={st.dot}
                  strokeWidth={2}
                  strokeDasharray={p.node.execution_status === 'interrupted' ? '4 4' : undefined}
                  opacity={0.78}
                />
                <circle cx={x2} cy={y2} r={3.5} fill={st.dot} />
                <rect x={midX - 18} y={(y1 + y2) / 2 - 9} width={36} height={18} rx={9} fill="#fff" stroke={st.border} strokeWidth={1} />
                <text
                  x={midX}
                  y={(y1 + y2) / 2 + 3.5}
                  textAnchor="middle"
                  fontSize="10"
                  fontWeight="700"
                  fill={st.dot}
                  fontFamily="var(--font-mono)"
                >
                  {forkTag}
                </text>
              </g>
            )
          })}
        </svg>

        {/* Interactive Node Cards */}
        {placed.map((p) => {
          const n = p.node
          const isRoot = p.depth === 0
          const isCurrent = n.experiment_id === currentExperimentId
          const st = borderForNode(n)
          const sm = safetyPillMeta(n.unified_verdict?.safety_verdict)
          const statusLabel =
            n.execution_status === 'running'
              ? '实机运行中'
              : n.execution_status === 'interrupted'
                ? '已中断'
                : n.execution_status === 'failed'
                  ? '执行失败'
                  : n.execution_status === 'draft_projection'
                    ? '未执行草稿'
                    : sm.label

          return (
            <div
              key={`${n.branch_id}-${p.depth}`}
              style={{
                position: 'absolute',
                left: p.x,
                top: p.y,
                width: NODE_W,
                height: NODE_H,
                background: st.bg,
                border: `${isCurrent ? 2 : 1.5}px solid ${isCurrent ? '#0f172a' : st.border}`,
                borderRadius: 10,
                padding: '8px 10px',
                boxShadow: isCurrent ? '0 0 0 3px rgba(15, 23, 42, 0.12)' : '0 1px 3px rgba(15,23,42,0.06)',
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'space-between',
                boxSizing: 'border-box',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 10.5, fontWeight: 750, color: st.dot }} className="mono">
                  <span style={{ width: 7, height: 7, borderRadius: 99, background: st.dot, display: 'inline-block' }} />
                  {isRoot ? 'ROOT 基线' : n.branch_execution_mode === 'checkpoint_inherit' ? '检查点继承' : '全量重放'}
                </span>
                <span
                  className={`tg-pill ${
                    n.execution_status === 'running'
                      ? 'brand'
                      : n.execution_status === 'interrupted' || n.execution_status === 'failed'
                        ? 'neutral'
                        : sm.cls
                  }`}
                  style={{ fontSize: 9.5, padding: '1px 6px' }}
                >
                  {n.execution_status === 'running' && <Radio size={9} />}
                  {statusLabel}
                </span>
              </div>

              <div
                style={{ fontSize: 12, fontWeight: 700, color: 'var(--ink-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                title={cleanText(n.title)}
              >
                {clipClean(n.title, 30)}
              </div>

              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4 }}>
                <span className="mono" style={{ fontSize: 9.5, color: 'var(--ink-muted)' }}>
                  共享={n.unified_verdict?.remaining_shared_count ?? '-'} · 恢复={n.unified_verdict?.restored_count ?? 0}
                </span>
                <div style={{ display: 'flex', gap: 4 }}>
                  {n.experiment_id && onForkFromNode && n.execution_status === 'completed' && (
                    <button
                      className="tg-btn xs ghost"
                      style={{ padding: '1px 5px', fontSize: 10 }}
                      title="从此节点继续创建二级/多级子分支"
                      onClick={(e) => {
                        e.stopPropagation()
                        onForkFromNode(n)
                      }}
                    >
                      <GitBranch size={10} /> 续叉
                    </button>
                  )}
                  {n.experiment_id && onExportNode && n.execution_status === 'completed' && (
                    <button
                      className="tg-btn xs ghost"
                      style={{ padding: '1px 5px', fontSize: 10 }}
                      title="查看此方案工作流差异并导出修复包"
                      onClick={(e) => {
                        e.stopPropagation()
                        onExportNode(n.experiment_id!)
                      }}
                    >
                      <Download size={10} /> 导出
                    </button>
                  )}
                  {n.experiment_id && n.experiment_id !== currentExperimentId && (
                    <button
                      className="tg-btn xs"
                      style={{ padding: '1px 6px', fontSize: 10 }}
                      onClick={() => onOpenExperiment(n.experiment_id!)}
                    >
                      打开 <ArrowRight size={9} />
                    </button>
                  )}
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
