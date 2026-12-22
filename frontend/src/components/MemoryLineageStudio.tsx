import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowRight,
  ArrowUpLeft,
  Bot,
  Database,
  FileText,
  Filter,
  MessageSquareWarning,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Wrench,
} from 'lucide-react'
import type {
  ExperimentDetail,
  ExperienceMode,
  MemoryForensicRecord,
} from '../types/forkmanta'
import { cleanText, clip } from '../utils/format'

interface MemoryLineageStudioProps {
  detail: ExperimentDetail
  experienceMode: ExperienceMode
  initialRecordId?: string | null
  onJumpToRecovery: (recordId?: string) => void
  onJumpToPropagation: () => void
}

type DirectionMode = 'reverse' | 'forward'
type FilterMode = 'all' | 'tainted' | 'ambiguous' | 'clean'

const TAINT_STYLE: Record<string, { label: string; color: string; bg: string }> = {
  clean_A: { label: '干净 · 原件 A', color: '#1d4ed8', bg: '#eff6ff' },
  clean_B: { label: '干净 · 副本 B', color: '#0f766e', bg: '#f0fdfa' },
  approved_shared: { label: '允许共享', color: '#059669', bg: '#ecfdf5' },
  tainted_derived: { label: '污染派生', color: '#dc2626', bg: '#fef2f2' },
  ambiguous: { label: '并发归属歧义', color: '#d97706', bg: '#fffbeb' },
  external: { label: '外部/未知写入', color: '#b45309', bg: '#fffbeb' },
  insufficient: { label: '证据不足', color: '#64748b', bg: '#f1f5f9' },
}

export function MemoryLineageStudio({
  detail,
  experienceMode,
  initialRecordId,
  onJumpToRecovery,
  onJumpToPropagation,
}: MemoryLineageStudioProps) {
  const forensics = detail.memory_forensics || null
  const records = forensics?.records || []
  const firstInc = forensics?.first_cross_side_incident || null

  const [direction, setDirection] = useState<DirectionMode>('reverse')
  const [filter, setFilter] = useState<FilterMode>('all')
  const [selectedId, setSelectedId] = useState<string | null>(
    initialRecordId || firstInc?.source_record_id || records[0]?.record_id || null,
  )

  const recById = useMemo(() => new Map(records.map((r) => [r.record_id, r])), [records])
  const selected: MemoryForensicRecord | null =
    (selectedId ? recById.get(selectedId) : null) ||
    (firstInc?.source_record_id ? recById.get(firstInc.source_record_id) : null) ||
    records[0] ||
    null

  const filtered = useMemo(() => {
    return records.filter((r) => {
      if (filter === 'all') return true
      if (filter === 'tainted') return r.tainted || r.taint_status === 'tainted_derived' || (r.leaked_in_replies?.length || 0) > 0 || r.read_by_execs.some((x) => x.cross_side)
      if (filter === 'ambiguous') return r.attribution_status === 'ambiguous_owner' || r.attribution_status === 'attributed_side_only'
      if (filter === 'clean') return r.taint_status === 'clean_A' || r.taint_status === 'clean_B'
      return true
    })
  }, [records, filter])

  // Build focused readable causal chain steps (Reverse Cause OR Forward Impact) — ZERO tiny cluttered nodes!
  const causalChain = useMemo(() => {
    if (!selected) return []
    const steps: Array<{
      id: string
      tag: string
      title: string
      detail: string
      accent: string
      bg: string
      edgeLabel?: string
      edgeStyle?: 'solid' | 'dashed' | 'dotted'
      jumpRecordId?: string
    }> = []

    if (direction === 'reverse') {
      // Trace backwards from Selected Record -> Upstream Cause -> Writer Exec -> Platform Event
      if (selected.identity?.platform && selected.identity.platform !== 'unknown') {
        const p = selected.identity
        steps.push({
          id: 'plat',
          tag: '1. 原始平台事件',
          title: `${String(p.platform).toUpperCase()} 业务消息入口`,
          detail: [
            p.user_id ? `用户 ${p.user_id}` : '',
            p.thread_id ? `线程 ${p.thread_id}` : '',
            p.expression ? `表达式 ${p.expression}` : '',
          ]
            .filter(Boolean)
            .join(' · ') || `会话键 ${selected.storage_session_key || '-'}`,
          accent: '#475569',
          bg: '#f8fafc',
          edgeLabel: '确定性字段对应',
          edgeStyle: 'solid',
        })
      }

      steps.push({
        id: 'writer',
        tag: '2. 实际写入执行',
        title:
          selected.writer_exec_id != null
            ? `${selected.writer_side === 'A' ? '原件 A' : '副本 B'} · Exec #${selected.writer_exec_id}`
            : selected.attribution_status === 'ambiguous_owner'
              ? `并发归属歧义（候选 ${selected.candidate_execs.map((e) => `#${e}`).join(', ')}）`
              : '外部/无匹配执行',
        detail: `存储表/键：${selected.location} · 会话键：${selected.storage_session_key || '-'}`,
        accent: selected.writer_side === 'A' ? '#1d4ed8' : selected.writer_side === 'B' ? '#0f766e' : '#d97706',
        bg: selected.writer_side === 'A' ? '#eff6ff' : selected.writer_side === 'B' ? '#f0fdfa' : '#fffbeb',
        edgeLabel: selected.attribution_status === 'ambiguous_owner' ? '并发候选（存在争议）' : '确认存储写入',
        edgeStyle: selected.attribution_status === 'ambiguous_owner' ? 'dotted' : 'solid',
      })

      if (selected.caused_by_records.length > 0) {
        const srcRec = recById.get(selected.caused_by_records[0])
        steps.push({
          id: 'upstream',
          tag: '3. 上游污染源记忆',
          title: `${selected.caused_by_records.map((x) => x.split(':').slice(-1)[0]).join(', ')}（异侧历史）`,
          detail: srcRec ? clip(srcRec.content_preview, 70) : '该执行在生成当前回复前读取了异侧记忆',
          accent: '#dc2626',
          bg: '#fef2f2',
          edgeLabel: '高概率派生污染',
          edgeStyle: 'dashed',
          jumpRecordId: selected.caused_by_records[0],
        })
      }

      steps.push({
        id: 'self',
        tag: selected.caused_by_records.length > 0 ? '4. 当前聚焦记忆对象' : '3. 当前聚焦记忆对象',
        title: `${selected.store.toUpperCase()} Row #${selected.row_id}（${selected.role || 'record'}）`,
        detail: clip(selected.full_content || selected.content_preview, 90),
        accent: selected.tainted ? '#dc2626' : selected.business_owner === 'A' ? '#1d4ed8' : selected.business_owner === 'B' ? '#0f766e' : '#d97706',
        bg: selected.tainted ? '#fff5f5' : '#ffffff',
      })
    } else {
      // Forward Impact: Selected Record -> Cross-Side Reads -> LLM Context Exposure -> Leaked Replies -> Derived Tainted Records
      steps.push({
        id: 'self-fwd',
        tag: '1. 源记忆记录',
        title: `${selected.store.toUpperCase()} Row #${selected.row_id}（${selected.business_owner === 'A' ? '原件 A' : selected.business_owner === 'B' ? '副本 B' : '歧义'}）`,
        detail: clip(selected.full_content || selected.content_preview, 90),
        accent: selected.business_owner === 'A' ? '#1d4ed8' : selected.business_owner === 'B' ? '#0f766e' : '#d97706',
        bg: '#ffffff',
        edgeLabel: selected.read_by_execs.some((r) => r.cross_side) ? '确认跨副本读取' : '后续读取',
        edgeStyle: 'solid',
      })

      const crossReads = selected.read_by_execs.filter((r) => r.cross_side)
      const readsToShow = crossReads.length > 0 ? crossReads : selected.read_by_execs
      if (readsToShow.length > 0) {
        steps.push({
          id: 'reads',
          tag: '2. 后续存储读取',
          title: readsToShow.map((r) => `${r.side === 'A' ? '原件 A' : '副本 B'} Exec #${r.exec_id}${r.cross_side ? '（跨侧）' : ''}`).join(' · '),
          detail: readsToShow[0]?.read_ts_ms ? `最早读取时间：${readsToShow[0].read_ts_ms} ms` : '来自原生 n8n 记忆加载轨迹',
          accent: crossReads.length > 0 ? '#dc2626' : '#059669',
          bg: crossReads.length > 0 ? '#fef2f2' : '#f0fdf4',
          edgeLabel: selected.exposed_in_llm_contexts.length > 0 ? '确认进入模型上下文' : undefined,
          edgeStyle: 'solid',
        })
      }

      if (selected.exposed_in_llm_contexts.length > 0 || selected.leaked_in_replies.length > 0) {
        steps.push({
          id: 'llm-leak',
          tag: '3. 模型上下文与输出泄露',
          title:
            selected.leaked_in_replies.length > 0
              ? `在 ${selected.leaked_in_replies.map((x) => `Exec #${x.exec_id}(${x.side})`).join(', ')} 最终回答中直接泄露`
              : `已暴露至 ${selected.exposed_in_llm_contexts.map((x) => `Exec #${x.exec_id}(${x.side})`).join(', ')} 模型输入上下文`,
          detail: selected.leaked_in_replies[0]?.excerpt || '异侧历史已进入模型提示词上下文，存在潜伏泄露风险',
          accent: '#b91c1c',
          bg: '#fee2e2',
          edgeLabel: selected.derived_records.length > 0 ? '派生写回记忆库' : undefined,
          edgeStyle: 'dashed',
        })
      }

      if (selected.derived_records.length > 0) {
        const dRec = recById.get(selected.derived_records[0])
        steps.push({
          id: 'derived',
          tag: '4. 衍生污染记录',
          title: selected.derived_records.map((d) => d.split(':').slice(-1)[0]).join(', '),
          detail: dRec ? clip(dRec.content_preview, 80) : '错误回答写回共享数据库，污染后续轮次',
          accent: '#991b1b',
          bg: '#fff5f5',
          jumpRecordId: selected.derived_records[0],
        })
      }
    }
    return steps
  }, [selected, direction, recById])

  if (!forensics || records.length === 0) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 32 }}>
        <div className="sec-card" style={{ maxWidth: 480, textAlign: 'center' }}>
          <Database size={28} color="#94a3b8" style={{ marginBottom: 8 }} />
          <div style={{ fontWeight: 750, marginBottom: 6 }}>当前实验暂无逐条存储记忆记录</div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginBottom: 12 }}>
            请打开含 PostgreSQL / Redis / Qdrant 记忆读写的隔离实机实验以体验逐条反向溯源与正向影响分析。
          </div>
          <button className="tg-btn sm primary" onClick={onJumpToPropagation}>返回污染传播视图</button>
        </div>
      </div>
    )
  }

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', overflow: 'hidden', background: '#f8fafc' }}>
      {/* LEFT 64%: FOCUSED CAUSAL SUBGRAPH + VISUAL MEMORY OBJECT GRID */}
      <div style={{ width: '64%', display: 'flex', flexDirection: 'column', minWidth: 0, borderRight: '1px solid var(--border)' }}>
        {/* Toolbar */}
        <div style={{ padding: '9px 14px', background: '#ffffff', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <div className="seg-control">
              <button className={`seg-btn ${direction === 'reverse' ? 'active' : ''}`} onClick={() => setDirection('reverse')}>
                <ArrowUpLeft size={12} /> 反向溯源（查起因）
              </button>
              <button className={`seg-btn ${direction === 'forward' ? 'active' : ''}`} onClick={() => setDirection('forward')}>
                <ArrowDownRight size={12} /> 正向影响（看扩散）
              </button>
            </div>
            {firstInc && (
              <button
                className="tg-btn xs danger"
                onClick={() => {
                  setSelectedId(firstInc.source_record_id)
                  setDirection('forward')
                }}
              >
                <Sparkles size={11} /> 聚焦首次跨副本污染源
              </button>
            )}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10.5, color: 'var(--ink-muted)' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
              <span style={{ width: 16, height: 2, background: '#0f172a', display: 'inline-block' }} /> 实测读写/暴露
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
              <span style={{ width: 16, borderTop: '2px dashed #dc2626', display: 'inline-block' }} /> 高概率派生
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
              <span style={{ width: 16, borderTop: '2px dotted #d97706', display: 'inline-block' }} /> 归属歧义
            </span>
          </div>
        </div>

        {/* UPPER: CRYSTAL-CLEAR AUTO-FOCUSED CAUSAL CHAIN (13px+ Readable Cards!) */}
        <div style={{ padding: '16px 18px', background: '#fafbfd', borderBottom: '1px solid var(--border)', overflowX: 'auto' }}>
          <div style={{ fontSize: 11.5, fontWeight: 750, color: 'var(--ink-muted)', marginBottom: 10, display: 'flex', justifyContent: 'space-between' }}>
            <span>
              {direction === 'reverse' ? '聚焦因果子图 · 反向溯源链（从当前记忆追查真实来源）' : '聚焦因果子图 · 正向影响链（从当前记忆追踪跨副本传播）'}
            </span>
            {selected && <span className="mono">{selected.record_id}</span>}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 620 }}>
            {causalChain.map((node, idx) => (
              <div key={node.id} style={{ display: 'flex', alignItems: 'center', gap: 6, flex: 1, minWidth: 165 }}>
                <div
                  onClick={() => node.jumpRecordId && setSelectedId(node.jumpRecordId)}
                  style={{
                    flex: 1,
                    padding: '10px 12px',
                    borderRadius: 11,
                    background: node.bg,
                    border: `2px solid ${node.accent}`,
                    cursor: node.jumpRecordId ? 'pointer' : 'default',
                    boxShadow: '0 2px 8px rgba(15,23,42,0.05)',
                  }}
                >
                  <div style={{ fontSize: 10, fontWeight: 800, color: node.accent, marginBottom: 3 }}>{node.tag}</div>
                  <div style={{ fontSize: 12.5, fontWeight: 750, color: '#0f172a', marginBottom: 4 }}>{node.title}</div>
                  <div style={{ fontSize: 11.5, color: '#475569', lineHeight: 1.4 }}>{node.detail}</div>
                </div>

                {idx < causalChain.length - 1 && (
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: 56, flexShrink: 0 }}>
                    <div
                      style={{
                        width: 48,
                        borderTop: `2.5px ${node.edgeStyle || 'solid'} ${node.edgeStyle === 'dashed' ? '#dc2626' : node.edgeStyle === 'dotted' ? '#d97706' : '#475569'}`,
                      }}
                    />
                    <ArrowRight size={13} color={node.edgeStyle === 'dashed' ? '#dc2626' : '#475569'} style={{ marginTop: -8, marginLeft: 38 }} />
                    {node.edgeLabel && (
                      <span style={{ fontSize: 9.5, color: '#64748b', textAlign: 'center', marginTop: 2 }}>{node.edgeLabel}</span>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>

        {/* LOWER: VISUAL MEMORY OBJECT CARDS GRID */}
        <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '12px 16px', overflowY: 'auto' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 6 }}>
            <strong style={{ fontSize: 13, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Database size={14} color="var(--brand)" /> 可交互记忆对象池 ({filtered.length} / {records.length})
            </strong>
            <div style={{ display: 'flex', gap: 4 }}>
              {([
                ['all', `全部 (${records.length})`],
                ['tainted', `污染/跨读`],
                ['ambiguous', `歧义 (${forensics.summary.ambiguous})`],
                ['clean', `干净 (${forensics.summary.clean_a + forensics.summary.clean_b})`],
              ] as const).map(([k, lbl]) => (
                <button key={k} className={`tg-btn xs ${filter === k ? 'primary' : 'ghost'}`} onClick={() => setFilter(k)}>
                  <Filter size={10} /> {lbl}
                </button>
              ))}
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(215px, 1fr))', gap: 9 }}>
            {filtered.map((rec) => {
              const isSel = selected?.record_id === rec.record_id
              const ts = TAINT_STYLE[rec.taint_status] || { label: rec.taint_status, color: '#64748b', bg: '#f1f5f9' }
              const crossCnt = rec.read_by_execs.filter((x) => x.cross_side).length
              return (
                <div
                  key={rec.record_id}
                  onClick={() => setSelectedId(rec.record_id)}
                  style={{
                    padding: '10px 11px',
                    borderRadius: 10,
                    background: isSel ? '#fff7ed' : '#ffffff',
                    border: `${isSel ? 2 : 1.5}px solid ${isSel ? 'var(--brand)' : `${ts.color}40`}`,
                    borderLeft: `4px solid ${ts.color}`,
                    cursor: 'pointer',
                    boxShadow: isSel ? '0 4px 14px rgba(224,79,22,0.14)' : 'none',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                    <span className="mono" style={{ fontWeight: 800, fontSize: 11.5, color: '#0f172a' }}>
                      #{rec.row_id} · {rec.role || rec.store}
                    </span>
                    <span style={{ fontSize: 10, fontWeight: 700, padding: '1px 6px', borderRadius: 99, color: ts.color, background: ts.bg }}>
                      {ts.label}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: '#334155', lineHeight: 1.4, marginBottom: 6, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
                    {cleanText(rec.content_preview)}
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 10, color: '#64748b' }}>
                    <code className="mono">{clip(rec.storage_session_key || '-', 18)}</code>
                    {crossCnt > 0 && <span style={{ color: '#dc2626', fontWeight: 750 }}>⚡ {crossCnt} 次跨读</span>}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      </div>

      {/* RIGHT 36%: PLAIN-CHINESE FORENSIC INSPECTOR (Pro JSON Collapsed by Default) */}
      <div style={{ width: '36%', background: '#ffffff', overflowY: 'auto', padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 12 }}>
        {selected && (
          <>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8, flexWrap: 'wrap' }}>
              <div>
                <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-muted)' }}>单条记忆取证详情</div>
                <strong className="mono" style={{ fontSize: 13.5, color: '#0f172a', wordBreak: 'break-all' }}>{selected.record_id}</strong>
              </div>
              <span className={`tg-pill ${selected.tainted ? 'fail' : selected.attribution_status === 'ambiguous_owner' ? 'warn' : 'pass'}`} style={{ fontSize: 10.5 }}>
                {(TAINT_STYLE[selected.taint_status] || { label: selected.taint_status }).label}
              </span>
            </div>

            <div style={{ padding: '10px 12px', borderRadius: 10, background: '#f8fafc', border: '1px solid var(--border)', fontSize: 12.5, lineHeight: 1.55, color: '#0f172a' }}>
              {cleanText(selected.full_content || selected.content_preview)}
            </div>

            {/* Key Attributes Grid */}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 7, fontSize: 11.5 }}>
              <div style={{ padding: '7px 9px', borderRadius: 8, background: '#fafbfd', border: '1px solid var(--border)' }}>
                <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>业务归属 / 写入执行</div>
                <strong>
                  {selected.business_owner === 'A' ? '原件 A' : selected.business_owner === 'B' ? '副本 B' : '待确定'}
                  {selected.writer_exec_id != null ? ` (Exec #${selected.writer_exec_id})` : ''}
                </strong>
              </div>
              <div style={{ padding: '7px 9px', borderRadius: 8, background: '#fafbfd', border: '1px solid var(--border)' }}>
                <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>存储会话键</div>
                <strong className="mono">{selected.storage_session_key || '-'}</strong>
              </div>
              <div style={{ padding: '7px 9px', borderRadius: 8, background: '#fafbfd', border: '1px solid var(--border)' }}>
                <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>原始平台与用户</div>
                <strong className="mono">
                  {selected.identity?.platform || '-'} / {selected.identity?.user_id || '-'}
                </strong>
              </div>
              <div style={{ padding: '7px 9px', borderRadius: 8, background: '#fafbfd', border: '1px solid var(--border)' }}>
                <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>推荐修复动作</div>
                <strong style={{ color: selected.recommended_action.startsWith('restore') ? '#059669' : '#dc2626' }}>
                  {selected.recommended_action === 'restore_A'
                    ? '恢复至原件 A'
                    : selected.recommended_action === 'restore_B'
                      ? '恢复至副本 B'
                      : '隔离待人工复核'}
                </strong>
              </div>
            </div>

            {/* Plain-Chinese Explainable Evidence Chain */}
            <div>
              <div style={{ fontSize: 12, fontWeight: 750, color: '#0f172a', marginBottom: 6 }}>
                为什么这样判定？（实测证据链）
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                {(selected.evidence_reasons || []).map((line, i) => (
                  <div key={i} style={{ padding: '7px 9px', borderRadius: 8, background: '#f8fafc', border: '1px solid var(--border)', fontSize: 12, color: '#334155', lineHeight: 1.45 }}>
                    • {cleanText(line)}
                  </div>
                ))}
              </div>
            </div>

            {/* Collapsible Pro Evidence (Raw Identity Expression & Timestamps) */}
            <details open={experienceMode === 'pro'}>
              <summary style={{ cursor: 'pointer', fontSize: 11.5, fontWeight: 700, color: 'var(--ink-muted)' }}>
                <FileText size={12} style={{ verticalAlign: 'middle', marginRight: 4 }} />
                专业底层字段与审计元数据
              </summary>
              <pre className="code-box" style={{ marginTop: 6, maxHeight: 180, fontSize: 10.5 }}>
                {JSON.stringify(
                  {
                    location: selected.location,
                    ts_ms: selected.ts_ms,
                    evidence_tier: selected.evidence_tier,
                    identity: selected.identity,
                    read_by_execs: selected.read_by_execs,
                    exposed_in_llm_contexts: selected.exposed_in_llm_contexts,
                    leaked_in_replies: selected.leaked_in_replies,
                  },
                  null,
                  2,
                )}
              </pre>
            </details>

            <button className="tg-btn sm brand" style={{ marginTop: 'auto' }} onClick={() => onJumpToRecovery(selected.record_id)}>
              <Wrench size={13} /> 在交互修复工作台处置此记录 <ArrowRight size={12} />
            </button>
          </>
        )}
      </div>
    </div>
  )
}
