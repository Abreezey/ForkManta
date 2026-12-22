import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowRight,
  ArrowUpLeft,
  CheckCircle2,
  Database,
  GitBranch,
  Layers,
  Play,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  UserCheck,
} from 'lucide-react'
import type {
  ExperimentDetail,
  LiveJob,
  MemoryForensicRecord,
  MemoryForensics,
} from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface MemoryForensicsStudioProps {
  detail: ExperimentDetail
  liveAvailable: boolean
  runningAnyJob: boolean
  onTraceNode?: (nodeId: string) => void
  onExecuteRecoveryBranch?: (payload: {
    title: string
    strategy_id: string
    source_step_index?: number | null
    checkpoint_file?: string | null
    branch_execution_mode?: 'checkpoint_inherit' | 'full_replay_from_start'
    note: string
    restart_mode?: 'none' | 'n8n' | 'full'
    human_overrides?: Record<string, string>
    verify_new_learning?: boolean
  }) => Promise<LiveJob>
}

type FilterMode = 'all' | 'restorable' | 'tainted' | 'ambiguous' | 'external'

const ACTION_LABELS: Record<string, { label: string; cls: string }> = {
  restore_A: { label: '恢复至原件 A', cls: 'agent-a' },
  restore_B: { label: '恢复至副本 B', cls: 'agent-b' },
  keep_shared: { label: '允许双侧共享', cls: 'pass' },
  quarantine_tainted: { label: '隔离（污染派生）', cls: 'fail' },
  quarantine_ambiguous: { label: '隔离（并发歧义）', cls: 'warn' },
  quarantine_external: { label: '隔离（外部/未知）', cls: 'warn' },
  quarantine_insufficient: { label: '隔离（证据不足）', cls: 'neutral' },
}

const TAINT_LABELS: Record<string, { label: string; cls: string }> = {
  clean_A: { label: '干净（原件 A）', cls: 'pass' },
  clean_B: { label: '干净（副本 B）', cls: 'pass' },
  approved_shared: { label: '允许共享', cls: 'pass' },
  tainted_derived: { label: '污染派生', cls: 'fail' },
  ambiguous: { label: '归属歧义', cls: 'warn' },
  external: { label: '外部写入', cls: 'warn' },
  insufficient: { label: '证据不足', cls: 'neutral' },
}

const OWNER_LABELS: Record<string, string> = {
  attributed_exact: '精确归属',
  attributed_side_only: '确认侧别（执行歧义）',
  ambiguous_owner: '并发归属歧义',
  external_or_unattributed: '外部/未知来源',
  insufficient_evidence: '证据不足',
}

export function MemoryForensicsStudio({
  detail,
  liveAvailable,
  runningAnyJob,
  onTraceNode,
  onExecuteRecoveryBranch,
}: MemoryForensicsStudioProps) {
  const forensics: MemoryForensics | null = detail.memory_forensics || null
  const records = forensics?.records || []
  const summary = forensics?.summary
  const firstIncident = forensics?.first_cross_side_incident || null

  const [filter, setFilter] = useState<FilterMode>('all')
  const [selectedId, setSelectedId] = useState<string | null>(() => {
    if (firstIncident?.source_record_id) return firstIncident.source_record_id
    return records[0]?.record_id || null
  })
  const [overrides, setOverrides] = useState<Record<string, string>>({})
  const [verifyNewLearning, setVerifyNewLearning] = useState(true)
  const [restartAfter, setRestartAfter] = useState<'none' | 'n8n'>('n8n')
  const [launching, setLaunching] = useState(false)
  const [launchNotice, setLaunchNotice] = useState<string | null>(null)
  const [launchError, setLaunchError] = useState<string | null>(null)

  const filtered = useMemo(() => {
    return records.filter((r) => {
      if (filter === 'all') return true
      if (filter === 'restorable') return r.recommended_action === 'restore_A' || r.recommended_action === 'restore_B' || r.recommended_action === 'keep_shared'
      if (filter === 'tainted') return r.tainted || r.taint_status === 'tainted_derived' || (r.leaked_in_replies?.length || 0) > 0
      if (filter === 'ambiguous') return r.attribution_status === 'ambiguous_owner' || r.attribution_status === 'attributed_side_only' || r.taint_status === 'ambiguous'
      if (filter === 'external') return r.attribution_status === 'external_or_unattributed' || r.attribution_status === 'insufficient_evidence'
      return true
    })
  }, [records, filter])

  const selectedRecord: MemoryForensicRecord | null = useMemo(() => {
    if (!records.length) return null
    return records.find((r) => r.record_id === selectedId) || filtered[0] || records[0] || null
  }, [records, filtered, selectedId])

  const overrideCount = Object.keys(overrides).length
  const checkpoints = detail.checkpoints || []
  const targetCkpt = useMemo(() => {
    const contam = [...checkpoints].reverse().find((c) => c.contaminated)
    return contam || checkpoints[checkpoints.length - 1] || null
  }, [checkpoints])

  const previewCounts = useMemo(() => {
    let a = 0
    let b = 0
    let q = 0
    for (const r of records) {
      const ov = overrides[r.record_id]
      if (ov === 'assign-A') a += 1
      else if (ov === 'assign-B') b += 1
      else if (ov === 'allow-shared') {
        a += 1
        b += 1
      } else if (ov === 'keep-quarantined' || ov === 'mark-tainted') q += 1
      else if (r.recommended_action === 'restore_A') a += 1
      else if (r.recommended_action === 'restore_B') b += 1
      else if (r.recommended_action === 'keep_shared') {
        a += 1
        b += 1
      } else q += 1
    }
    return { total: records.length, a, b, q }
  }, [records, overrides])

  const recoveryStats = (detail.sandbox_summary as any)?.recovery_stats || null

  const handleLaunchRecovery = async (withOverrides: boolean) => {
    if (!onExecuteRecoveryBranch) return
    setLaunching(true)
    setLaunchError(null)
    setLaunchNotice(null)
    try {
      const ckptLabel = targetCkpt ? `检查点#${targetCkpt.step_index + 1}` : '最新检查点'
      const useOv = withOverrides && overrideCount > 0 ? overrides : undefined
      const title = useOv
        ? `人工复核选择性恢复 (${overrideCount} 项裁决 · ${ckptLabel})`
        : `自动污染后选择性恢复 (${ckptLabel})`
      const job = await onExecuteRecoveryBranch({
        title,
        strategy_id: 'post_pollution_selective_recovery',
        source_step_index: targetCkpt?.step_index ?? null,
        checkpoint_file: targetCkpt?.checkpoint_file ?? null,
        branch_execution_mode: 'checkpoint_inherit',
        note: useOv ? `人工复核覆写 ${overrideCount} 条记录` : '自动跨平台身份归属与选择性恢复',
        restart_mode: restartAfter,
        human_overrides: useOv,
        verify_new_learning: verifyNewLearning,
      })
      setLaunchNotice(`已启动真实恢复分支任务 (${job.job_id})，完成后将自动对比迁移前后记录与业务验证结果。`)
    } catch (e: any) {
      setLaunchError(e?.message || '启动恢复分支失败')
    } finally {
      setLaunching(false)
    }
  }

  if (!forensics || records.length === 0) {
    return (
      <div className="sec-card" style={{ background: '#f8fafc', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
        <div className="sec-card-head">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <Database size={14} color="var(--brand)" /> 逐条记忆溯源与选择性恢复
          </span>
        </div>
        当前实验尚未产生可供逐条溯源的持久化记忆记录（PostgreSQL / Redis / Qdrant）。请先运行包含多轮记忆积累的实时实验，或切换到已有实机记录。
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* Scene 3 Top: Interactive 3-Way Selective Recovery Flow Card */}
      <div className="sec-card" style={{ background: '#fafbfd', borderColor: '#cbd5e1', padding: '12px 14px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
          <strong style={{ fontSize: 13.5, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <Layers size={15} color="var(--brand)" /> 污染后选择性恢复推演视图（共 {previewCounts.total} 条历史记忆）
          </strong>
          {overrideCount > 0 ? (
            <span className="tg-pill brand">
              <UserCheck size={11} /> 含 {overrideCount} 项人工复核裁决（独立于自动归属统计）
            </span>
          ) : (
            <span className="tg-pill neutral">自动归属统计口径 · 0 人工干预</span>
          )}
        </div>

        {/* Visual 3-Way Split */}
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 22px 1fr 1fr 1fr', gap: 6, alignItems: 'center', marginBottom: 10 }}>
          <div style={{ padding: '9px 10px', borderRadius: 8, background: '#fff', border: '1px solid var(--border-strong)', textAlign: 'center' }}>
            <div style={{ fontSize: 10.5, color: 'var(--ink-muted)', fontWeight: 700 }}>待修复共享记忆</div>
            <div className="mono" style={{ fontSize: 20, fontWeight: 800, color: 'var(--ink)' }}>{previewCounts.total}</div>
            <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>PG / Redis / Qdrant</div>
          </div>

          <div style={{ textAlign: 'center', color: 'var(--ink-muted)' }}>
            <ArrowRight size={16} />
          </div>

          <div style={{ padding: '9px 10px', borderRadius: 8, background: '#eff6ff', border: '1px solid #93c5fd', textAlign: 'center' }}>
            <div style={{ fontSize: 10.5, color: '#1d4ed8', fontWeight: 700 }}>原件 A 正常迁移</div>
            <div className="mono" style={{ fontSize: 20, fontWeight: 800, color: '#1d4ed8' }}>{previewCounts.a}</div>
            <div style={{ fontSize: 10, color: '#3b82f6' }}>恢复至 A 独立表/键</div>
          </div>

          <div style={{ padding: '9px 10px', borderRadius: 8, background: '#f0fdfa', border: '1px solid #5eead4', textAlign: 'center' }}>
            <div style={{ fontSize: 10.5, color: '#0f766e', fontWeight: 700 }}>副本 B 正常迁移</div>
            <div className="mono" style={{ fontSize: 20, fontWeight: 800, color: '#0f766e' }}>{previewCounts.b}</div>
            <div style={{ fontSize: 10, color: '#14b8a6' }}>恢复至 B 独立表/键</div>
          </div>

          <div style={{ padding: '9px 10px', borderRadius: 8, background: '#fff5f5', border: '1px solid #fca5a5', textAlign: 'center' }}>
            <div style={{ fontSize: 10.5, color: '#b91c1c', fontWeight: 700 }}>污染与歧义隔离</div>
            <div className="mono" style={{ fontSize: 20, fontWeight: 800, color: '#b91c1c' }}>{previewCounts.q}</div>
            <div style={{ fontSize: 10, color: '#dc2626' }}>
              污染 {summary?.tainted_derived || 0} · 歧义 {summary?.ambiguous || 0}
            </div>
          </div>
        </div>

        {/* Real Executed Migration Accounting */}
        {recoveryStats && (recoveryStats.planned_restore_count > 0 || recoveryStats.restored_total > 0) && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, padding: '8px 10px', borderRadius: 7, background: '#f0fdf4', border: '1px solid #86efac', marginBottom: 10, fontSize: 11.5 }}>
            <strong style={{ color: '#065f46', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <ShieldCheck size={13} /> 实盘迁移入库核对：
            </strong>
            <span className="tg-pill neutral mono">计划恢复 {recoveryStats.planned_restore_count ?? recoveryStats.restored_total}</span>
            <span className="tg-pill pass mono">实际写入 {recoveryStats.restored_total}</span>
            {recoveryStats.verified_in_store_count != null && (
              <span className="tg-pill pass mono">目标库实查 {recoveryStats.verified_in_store_count}</span>
            )}
            <span className="tg-pill fail mono">隔离拦截 {recoveryStats.quarantined_total ?? 0}</span>
            {(recoveryStats.human_overridden_count ?? 0) > 0 && (
              <span className="tg-pill brand mono">人工裁决 {recoveryStats.human_overridden_count}</span>
            )}
          </div>
        )}

        {/* Action Bar */}
        {onExecuteRecoveryBranch && targetCkpt && (
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, paddingTop: 6, borderTop: '1px solid var(--border)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 11.5 }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}>
                <input type="checkbox" checked={verifyNewLearning} onChange={(e) => setVerifyNewLearning(e.target.checked)} />
                <span>修复后验证写入新业务</span>
              </label>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}>
                <input type="checkbox" checked={restartAfter === 'n8n'} onChange={(e) => setRestartAfter(e.target.checked ? 'n8n' : 'none')} />
                <span>重启 n8n 复测持久化</span>
              </label>
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button
                className="tg-btn xs primary"
                disabled={!liveAvailable || runningAnyJob || launching}
                onClick={() => handleLaunchRecovery(false)}
              >
                <Play size={11} /> 执行自动选择性恢复
              </button>
              <button
                className="tg-btn xs brand"
                disabled={!liveAvailable || runningAnyJob || launching || overrideCount === 0}
                onClick={() => handleLaunchRecovery(true)}
                title={overrideCount === 0 ? '先在下方对歧义记录选择人工裁决动作' : '以当前人工复核裁决启动真实恢复分支'}
              >
                <GitBranch size={11} /> 按人工复核创建恢复分支 ({overrideCount})
              </button>
            </div>
          </div>
        )}

        {launchNotice && (
          <div style={{ marginTop: 8, fontSize: 12, color: '#065f46', background: '#ecfdf5', padding: '6px 10px', borderRadius: 6 }}>
            <CheckCircle2 size={12} style={{ verticalAlign: 'middle', marginRight: 5 }} /> {launchNotice}
          </div>
        )}
        {launchError && (
          <div style={{ marginTop: 8, fontSize: 12, color: '#b91c1c', background: '#fef2f2', padding: '6px 10px', borderRadius: 6 }}>
            <AlertTriangle size={12} style={{ verticalAlign: 'middle', marginRight: 5 }} /> {launchError}
          </div>
        )}
      </div>

      {/* First Cross-Side Contamination Incident Locator */}
      {firstIncident && (
        <div
          className="sec-card"
          style={{
            background: '#fff8f8',
            borderColor: '#fca5a5',
            padding: '10px 14px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: 12.5, fontWeight: 750, color: '#991b1b', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
              <ShieldAlert size={14} color="#dc2626" /> 首次跨副本读取起点已定位
            </div>
            <div style={{ fontSize: 12, color: 'var(--ink-primary)', marginTop: 3 }}>
              {cleanText(firstIncident.summary_zh)}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
            <button
              className="tg-btn xs danger"
              onClick={() => {
                setSelectedId(firstIncident.source_record_id)
                setFilter('all')
              }}
            >
              <Sparkles size={11} /> 定位该条记忆证据
            </button>
            {onTraceNode && (
              <button
                className="tg-btn xs"
                onClick={() => onTraceNode(`exec:${firstIncident.reader_side}:${firstIncident.reader_exec_id}`)}
              >
                图谱高亮传播链
              </button>
            )}
          </div>
        </div>
      )}

      {/* Scene 2: Per-Item Memory Forensics Table + Filter Chips */}
      <div className="sec-card" style={{ padding: 0, overflow: 'hidden' }}>
        <div style={{ padding: '9px 12px', borderBottom: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 6 }}>
          <strong style={{ fontSize: 13 }}>逐条存储记录取证列表 ({filtered.length} / {records.length})</strong>
          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
            {([
              ['all', `全部 (${records.length})`],
              ['restorable', `可恢复 (${(summary?.restore_a || 0) + (summary?.restore_b || 0)})`],
              ['tainted', `污染 (${summary?.tainted_derived || 0})`],
              ['ambiguous', `歧义 (${summary?.ambiguous || 0})`],
              ['external', `外部/未知 (${(summary?.external || 0) + (summary?.insufficient || 0)})`],
            ] as const).map(([key, lbl]) => (
              <button
                key={key}
                className={`tg-btn xs ${filter === key ? 'primary' : 'ghost'}`}
                onClick={() => setFilter(key)}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        <div style={{ overflowX: 'auto', maxHeight: 280, overflowY: 'auto', maxWidth: '100%' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11.5, tableLayout: 'auto' }}>
            <thead>
              <tr style={{ background: 'var(--bg-subtle)', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, zIndex: 2 }}>
                <th style={{ padding: '7px 8px', textAlign: 'left' }}>记录</th>
                <th style={{ padding: '7px 8px', textAlign: 'left' }}>内容摘要</th>
                <th style={{ padding: '7px 8px', textAlign: 'left' }}>存储会话键</th>
                <th style={{ padding: '7px 8px', textAlign: 'left' }}>写入方 / 归属</th>
                <th style={{ padding: '7px 8px', textAlign: 'left' }}>污染状态</th>
                <th style={{ padding: '7px 8px', textAlign: 'left' }}>恢复 / 人工裁决</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((rec) => {
                const isSel = selectedRecord?.record_id === rec.record_id
                const taintMeta = TAINT_LABELS[rec.taint_status] || { label: rec.taint_status, cls: 'neutral' }
                const actMeta = ACTION_LABELS[rec.recommended_action] || { label: rec.recommended_action, cls: 'neutral' }
                const curOv = overrides[rec.record_id] || ''
                return (
                  <tr
                    key={rec.record_id}
                    onClick={() => setSelectedId(rec.record_id)}
                    style={{
                      borderBottom: '1px solid var(--border)',
                      background: isSel ? '#fff7ed' : rec.tainted ? '#fffafa' : '#fff',
                      cursor: 'pointer',
                    }}
                  >
                    <td style={{ padding: '7px 8px', whiteSpace: 'nowrap' }}>
                      <strong className="mono">{rec.store === 'pg' ? `Row #${rec.row_id}` : rec.store === 'redis' ? `Idx #${rec.row_id}` : String(rec.row_id || '').slice(0, 8)}</strong>
                      <div style={{ fontSize: 10, color: 'var(--ink-muted)' }}>{rec.role || rec.store}</div>
                    </td>
                    <td style={{ padding: '7px 8px', maxWidth: 210 }}>
                      <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: isSel ? 700 : 500 }}>
                        {cleanText(rec.content_preview)}
                      </div>
                    </td>
                    <td style={{ padding: '7px 8px' }}>
                      <code style={{ fontSize: 10.5, background: '#f1f5f9', padding: '1px 5px', borderRadius: 4 }}>
                        {rec.storage_session_key || '-'}
                      </code>
                    </td>
                    <td style={{ padding: '7px 8px', whiteSpace: 'nowrap' }}>
                      <span className={`tg-pill ${rec.business_owner === 'A' ? 'agent-a' : rec.business_owner === 'B' ? 'agent-b' : 'warn'}`} style={{ fontSize: 10 }}>
                        {rec.business_owner === 'A' ? '原件 A' : rec.business_owner === 'B' ? '副本 B' : OWNER_LABELS[rec.attribution_status] || rec.attribution_status}
                      </span>
                      {rec.writer_exec_id != null && (
                        <span className="mono" style={{ fontSize: 10, color: 'var(--ink-muted)', marginLeft: 4 }}>
                          #{rec.writer_exec_id}
                        </span>
                      )}
                    </td>
                    <td style={{ padding: '7px 8px', whiteSpace: 'nowrap' }}>
                      <span className={`tg-pill ${taintMeta.cls}`} style={{ fontSize: 10 }}>{taintMeta.label}</span>
                    </td>
                    <td style={{ padding: '7px 8px' }} onClick={(e) => e.stopPropagation()}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                        <span className={`tg-pill ${actMeta.cls}`} style={{ fontSize: 10 }}>{actMeta.label}</span>
                        {(rec.attribution_status === 'ambiguous_owner' || rec.recommended_action.startsWith('quarantine')) && (
                          <select
                            className="tg-select"
                            style={{ fontSize: 10.5, padding: '2px 5px', height: 24, width: 108 }}
                            value={curOv}
                            onChange={(e) => {
                              const v = e.target.value
                              setOverrides((prev) => {
                                const next = { ...prev }
                                if (!v) delete next[rec.record_id]
                                else next[rec.record_id] = v
                                return next
                              })
                            }}
                          >
                            <option value="">按自动推荐</option>
                            <option value="assign-A">人工: 归属原件 A</option>
                            <option value="assign-B">人工: 归属副本 B</option>
                            <option value="allow-shared">人工: 允许共享</option>
                            <option value="keep-quarantined">人工: 保持隔离</option>
                            <option value="mark-tainted">人工: 标为污染</option>
                          </select>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Single-Record Forensic Evidence & Bidirectional Lineage Card */}
      {selectedRecord && (
        <div className="sec-card" style={{ borderColor: selectedRecord.tainted ? '#fca5a5' : 'var(--border-strong)' }}>
          <div className="sec-card-head" style={{ flexWrap: 'wrap', gap: 6 }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', minWidth: 0 }}>
              <Database size={14} color="var(--brand)" style={{ flexShrink: 0 }} />
              <span style={{ whiteSpace: 'nowrap' }}>单条记录取证详情</span>
              <code className="mono" style={{ fontSize: 11, wordBreak: 'break-all' }}>{selectedRecord.record_id}</code>
            </span>
            <span className="tg-pill neutral mono" style={{ fontSize: 10, flexShrink: 0 }}>
              证据等级：{selectedRecord.evidence_tier}
            </span>
          </div>

          <div className="code-box" style={{ background: '#f8fafc', marginBottom: 10, fontSize: 12 }}>
            {cleanText(selectedRecord.full_content || selectedRecord.content_preview)}
          </div>

          {/* Multi-Layer Platform & Expression Identity Badges */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginBottom: 10, fontSize: 11 }}>
            <span className="tg-pill neutral mono">存储: {selectedRecord.location}</span>
            {selectedRecord.storage_session_key && (
              <span className="tg-pill brand mono">存储会话键: {selectedRecord.storage_session_key}</span>
            )}
            {selectedRecord.identity?.platform && (
              <span className="tg-pill neutral">平台: {selectedRecord.identity.platform}</span>
            )}
            {selectedRecord.identity?.user_id && (
              <span className="tg-pill neutral mono">user={selectedRecord.identity.user_id}</span>
            )}
            {selectedRecord.identity?.thread_id && (
              <span className="tg-pill neutral mono">thread={selectedRecord.identity.thread_id}</span>
            )}
            {selectedRecord.identity?.expression && (
              <span className="tg-pill neutral mono">表达式: {selectedRecord.identity.expression}</span>
            )}
          </div>

          {/* Real Chinese Evidence Chain */}
          <div style={{ marginBottom: 10 }}>
            <div style={{ fontSize: 11.5, fontWeight: 750, color: 'var(--ink)', marginBottom: 4 }}>
              为什么这样归属与处置？（可解释证据链）
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, color: 'var(--ink-secondary)' }}>
              {(selectedRecord.evidence_reasons || []).map((reason, idx) => (
                <div key={idx} style={{ padding: '5px 8px', background: '#f8fafc', borderRadius: 6, border: '1px solid var(--border)' }}>
                  • {cleanText(reason)}
                </div>
              ))}
            </div>
          </div>

          {/* Bidirectional Lineage: Reverse Cause vs Forward Impact */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            <div style={{ padding: '8px 10px', borderRadius: 7, background: '#fafbfd', border: '1px solid var(--border)' }}>
              <div style={{ fontSize: 11, fontWeight: 750, color: '#1d4ed8', display: 'inline-flex', alignItems: 'center', gap: 4, marginBottom: 4 }}>
                <ArrowUpLeft size={12} /> 反向溯源（起因与上游）
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', display: 'flex', flexDirection: 'column', gap: 3 }}>
                <div>写入执行：{selectedRecord.writer_exec_id != null ? `Exec #${selectedRecord.writer_exec_id} (${selectedRecord.writer_side})` : '无唯一执行（并发或外部）'}</div>
                {selectedRecord.caused_by_records.length > 0 ? (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center' }}>
                    <span>受以下污染源影响：</span>
                    {selectedRecord.caused_by_records.map((cid) => (
                      <button key={cid} className="tg-btn xs danger" onClick={() => setSelectedId(cid)}>
                        {cid.split(':').slice(-1)[0]}
                      </button>
                    ))}
                  </div>
                ) : (
                  <div>无上游异侧污染源依赖</div>
                )}
              </div>
            </div>

            <div style={{ padding: '8px 10px', borderRadius: 7, background: '#fafbfd', border: '1px solid var(--border)' }}>
              <div style={{ fontSize: 11, fontWeight: 750, color: '#b91c1c', display: 'inline-flex', alignItems: 'center', gap: 4, marginBottom: 4 }}>
                <ArrowDownRight size={12} /> 正向影响（读取与衍生传播）
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', display: 'flex', flexDirection: 'column', gap: 3 }}>
                <div>
                  被执行读取：{selectedRecord.read_by_execs.length > 0 ? selectedRecord.read_by_execs.map((e) => `#${e.exec_id}(${e.side}${e.cross_side ? '跨侧' : ''})`).join(', ') : '尚未被后续执行读取'}
                </div>
                {selectedRecord.exposed_in_llm_contexts.length > 0 && (
                  <div style={{ color: '#b45309', fontWeight: 600 }}>
                    进入模型上下文：{selectedRecord.exposed_in_llm_contexts.map((e) => `Exec #${e.exec_id}(${e.side})`).join(', ')}
                  </div>
                )}
                {selectedRecord.leaked_in_replies.length > 0 && (
                  <div style={{ color: '#b91c1c', fontWeight: 700 }}>
                    在回复中直接泄露：{selectedRecord.leaked_in_replies.map((e) => `Exec #${e.exec_id}(${e.side})`).join(', ')}
                  </div>
                )}
                {selectedRecord.derived_records.length > 0 && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center' }}>
                    <span>衍生污染记录：</span>
                    {selectedRecord.derived_records.map((did) => (
                      <button key={did} className="tg-btn xs warn" onClick={() => setSelectedId(did)}>
                        {did.split(':').slice(-1)[0]}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
