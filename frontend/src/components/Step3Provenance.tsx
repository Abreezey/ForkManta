import { useMemo, useState } from 'react'
import { AlertTriangle, CheckCircle2, Eye, Gavel, History, ShieldAlert } from 'lucide-react'
import type { ExperimentDetail, QuarantineItem } from '../types/forkmanta'

interface Props {
  detail: ExperimentDetail
  selectedQuarantineId: string | null
  onSelectQuarantineId: (itemId: string | null) => void
  onTraceLineage: (nodeId: string) => void
  onClearLineage: () => void
  onResolveItem: (payload: {
    item_id: string
    action: 'assign-A' | 'assign-B' | 'keep-quarantined'
    operator: string
    note: string
    allow_tainted: boolean
  }) => Promise<void>
  onNextStep: () => void
}

const STATUS_ZH: Record<string, { label: string; cls: string }> = {
  ambiguous_owner: { label: '跨侧并发歧义', cls: 'insufficient' },
  ambiguous: { label: '并发歧义', cls: 'insufficient' },
  external_or_unattributed: { label: '外部来源 / 未归属', cls: 'external' },
  unattributed: { label: '外部来源', cls: 'external' },
  insufficient_evidence: { label: '证据不足 / 断流', cls: 'insufficient' },
  attributed_exact: { label: '已确定来源（因果污染）', cls: 'fail' },
  attributed_side_only: { label: '确定写入方 · 执行歧义', cls: 'insufficient' },
}

export function Step3Provenance({
  detail,
  selectedQuarantineId,
  onSelectQuarantineId,
  onTraceLineage,
  onClearLineage,
  onResolveItem,
  onNextStep,
}: Props) {
  const [filter, setFilter] = useState<'all' | 'ambiguous' | 'tainted' | 'external' | 'insufficient'>('all')
  const [operator, setOperator] = useState('reviewer')
  const [note, setNote] = useState('')
  const [allowTainted, setAllowTainted] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [errMsg, setErrMsg] = useState<string | null>(null)
  const [okMsg, setOkMsg] = useState<string | null>(null)

  const queue = detail.quarantine_queue || []
  const resolutions = detail.resolutions || []
  const latestById = useMemo(() => {
    const map: Record<string, (typeof resolutions)[number]> = {}
    for (const r of resolutions) map[r.item_id] = r
    return map
  }, [resolutions])

  const filtered = useMemo(() => {
    if (filter === 'all') return queue
    return queue.filter((q) => {
      const s = `${q.status || ''} ${q.reason || ''}`.toLowerCase()
      return s.includes(filter)
    })
  }, [queue, filter])

  const activeItem: QuarantineItem | null = useMemo(() => {
    if (!filtered.length) return null
    if (selectedQuarantineId) {
      const hit = filtered.find((q) => q.item_id === selectedQuarantineId)
      if (hit) return hit
    }
    return filtered[0]
  }, [filtered, selectedQuarantineId])

  const handleAction = async (action: 'assign-A' | 'assign-B' | 'keep-quarantined') => {
    if (!activeItem) return
    setSubmitting(true)
    setErrMsg(null)
    setOkMsg(null)
    try {
      await onResolveItem({
        item_id: activeItem.item_id,
        action,
        operator: operator.trim() || 'reviewer',
        note: note.trim(),
        allow_tainted: allowTainted,
      })
      setOkMsg(`已记录裁决 ${action} 至本地 resolutions.json 与 resolved_recovery_plan.json（未修改外部生产库）`)
      setNote('')
    } catch (e: any) {
      setErrMsg(e?.message || '裁决失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>污染传播溯源与人工隔离队列</h3>
          <p style={{ margin: '3px 0 0', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
            对无法确定来源、并发歧义或因果受污染的写入保守隔离，支持高亮上下游传播链并记录人工裁决。
          </p>
        </div>
        <div style={{ display: 'flex', gap: 6 }}>
          <button className="tg-btn sm" onClick={onClearLineage}>清除高亮</button>
          <button className="tg-btn sm primary" onClick={onNextStep}>多方案对比 →</button>
        </div>
      </div>

      {/* Filter Bar */}
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
        {[
          ['all', `全部 (${queue.length})`],
          ['ambiguous', '并发歧义'],
          ['tainted', '因果污染'],
          ['external', '外部来源'],
          ['insufficient', '证据不足'],
        ].map(([k, lbl]) => (
          <button
            key={k}
            className="tg-btn sm"
            style={{
              background: filter === k ? '#0f172a' : '#fff',
              color: filter === k ? '#fff' : '#475569',
              borderColor: filter === k ? '#0f172a' : 'var(--border)',
            }}
            onClick={() => setFilter(k as any)}
          >
            {lbl}
          </button>
        ))}
      </div>

      {/* Quarantine Queue List */}
      <div className="wb-card">
        <div className="wb-card-title">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <ShieldAlert size={14} color="#d97706" /> 待复核 / 已隔离数据项 ({filtered.length})
          </span>
        </div>

        {filtered.length === 0 ? (
          <div style={{ fontSize: 12.5, color: 'var(--ink-muted)', padding: '6px 0' }}>
            <CheckCircle2 size={14} color="#059669" style={{ verticalAlign: 'middle', marginRight: 5 }} />
            当前筛选条件下无隔离队列项。
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 7, maxHeight: 220, overflowY: 'auto' }}>
            {filtered.map((q) => {
              const isSel = activeItem?.item_id === q.item_id
              const stInfo = STATUS_ZH[q.status] || { label: q.status, cls: 'not-verified' }
              const existingRes = latestById[q.item_id]
              return (
                <div
                  key={q.item_id}
                  onClick={() => {
                    onSelectQuarantineId(q.item_id)
                    if (q.node_id) onTraceLineage(q.node_id)
                  }}
                  style={{
                    padding: '8px 10px',
                    borderRadius: 7,
                    border: `1px solid ${isSel ? 'var(--brand)' : 'var(--border)'}`,
                    background: isSel ? 'var(--brand-soft)' : '#fff',
                    cursor: 'pointer',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                    <span className="mono" style={{ fontSize: 11.5, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {q.item_id}
                    </span>
                    <div style={{ display: 'flex', gap: 4, flexShrink: 0 }}>
                      <span className={`tg-badge ${stInfo.cls}`}>{stInfo.label}</span>
                      {existingRes && <span className="tg-badge pass">已裁决: {existingRes.action}</span>}
                    </div>
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', marginTop: 3 }}>
                    {q.reason || q.status} {q.preview ? `· ${q.preview.slice(0, 72)}` : ''}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* Selected Item Evidence & Human Resolution Controls */}
      {activeItem && (
        <div className="wb-card" style={{ borderColor: '#fde68a' }}>
          <div className="wb-card-title">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Gavel size={14} color="#b45309" /> 证据审查与人工裁决
            </span>
            {activeItem.node_id && (
              <button className="tg-btn sm" onClick={() => onTraceLineage(activeItem.node_id!)}>
                <Eye size={12} /> 在图谱高亮溯源链
              </button>
            )}
          </div>

          <div style={{ fontSize: 12, display: 'grid', gridTemplateColumns: '92px 1fr', gap: '5px 8px', marginBottom: 10 }}>
            <span style={{ color: 'var(--ink-muted)' }}>对象标识:</span>
            <span className="mono" style={{ wordBreak: 'break-all' }}>{activeItem.item_id}</span>
            <span style={{ color: 'var(--ink-muted)' }}>存储位置:</span>
            <span className="mono">{activeItem.store} / {activeItem.location || '-'}</span>
            <span style={{ color: 'var(--ink-muted)' }}>归属状态:</span>
            <span><strong>{STATUS_ZH[activeItem.status]?.label || activeItem.status}</strong> ({activeItem.reason || '-'})</span>
            <span style={{ color: 'var(--ink-muted)' }}>候选执行:</span>
            <span className="mono">
              {activeItem.exec_id ? `#${activeItem.exec_id}` : activeItem.candidate_execs?.length ? activeItem.candidate_execs.map((e) => `#${e}`).join(', ') : '无唯一执行证据（绝不虚构）'}
            </span>
          </div>

          {(activeItem.preview || activeItem.value) && (
            <div className="code-block" style={{ marginBottom: 10, maxHeight: 90 }}>
              {activeItem.preview || JSON.stringify(activeItem.value)}
            </div>
          )}

          {/* Resolution Form */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1.6fr', gap: 8, marginBottom: 8 }}>
            <input className="tg-input" value={operator} onChange={(e) => setOperator(e.target.value)} placeholder="审查人" />
            <input className="tg-input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="裁决依据说明（记入 resolutions.json）" />
          </div>

          {String(activeItem.reason || '').startsWith('tainted:') && (
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: '#b91c1c', marginBottom: 8, cursor: 'pointer' }}>
              <input type="checkbox" checked={allowTainted} onChange={(e) => setAllowTainted(e.target.checked)} />
              <AlertTriangle size={13} /> 该项存在因果污染；确认显式覆写（等同 `--allow-tainted`）才允许分配给 A/B
            </label>
          )}

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button className="tg-btn sm" style={{ borderColor: '#93c5fd', color: 'var(--agent-a)' }} disabled={submitting} onClick={() => handleAction('assign-A')}>
              归属原件 A（写入恢复草稿）
            </button>
            <button className="tg-btn sm" style={{ borderColor: '#5eead4', color: 'var(--agent-b)' }} disabled={submitting} onClick={() => handleAction('assign-B')}>
              归属副本 B（写入恢复草稿）
            </button>
            <button className="tg-btn sm" disabled={submitting} onClick={() => handleAction('keep-quarantined')}>
              维持安全隔离
            </button>
          </div>

          {errMsg && <div style={{ marginTop: 8, fontSize: 12, color: 'var(--danger)' }}>{errMsg}</div>}
          {okMsg && <div style={{ marginTop: 8, fontSize: 12, color: 'var(--success)' }}>{okMsg}</div>}
        </div>
      )}

      {/* Resolution Audit History */}
      {resolutions.length > 0 && (
        <div className="wb-card">
          <div className="wb-card-title">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <History size={14} /> 人工裁决审计历史 ({resolutions.length})
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {resolutions.slice().reverse().map((r, i) => (
              <div key={i} style={{ fontSize: 11.5, padding: '6px 9px', background: 'var(--bg-subtle)', borderRadius: 6, border: '1px solid var(--border)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span className="mono" style={{ fontWeight: 700 }}>{r.item_id} → {r.action}</span>
                  <span className="mono" style={{ color: 'var(--ink-muted)' }}>{r.operator}</span>
                </div>
                {r.note && <div style={{ color: 'var(--ink-secondary)', marginTop: 2 }}>{r.note}</div>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
