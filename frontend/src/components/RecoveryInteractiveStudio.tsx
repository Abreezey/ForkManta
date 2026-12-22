import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  ArrowDown,
  ArrowRight,
  CheckCircle2,
  Database,
  Download,
  GitBranch,
  GripVertical,
  Play,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  UserCheck,
  XCircle,
} from 'lucide-react'
import type {
  ExperimentDetail,
  LiveJob,
  MemoryForensicRecord,
  PhysicalRecoveryVerification,
} from '../types/forkmanta'
import { cleanText, clip } from '../utils/format'

interface RecoveryInteractiveStudioProps {
  detail: ExperimentDetail
  liveAvailable: boolean
  runningAnyJob: boolean
  onExecuteRecoveryBranch: (payload: {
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
  onOpenBranches: () => void
  onOpenExport: () => void
  onOpenLineage: (recordId: string) => void
}

type ZoneId = 'zone_A' | 'zone_B' | 'zone_Q'

function autoZoneFor(r: MemoryForensicRecord): ZoneId {
  if (r.recommended_action === 'restore_A') return 'zone_A'
  if (r.recommended_action === 'restore_B') return 'zone_B'
  return 'zone_Q'
}

function zoneToOverride(z: ZoneId): string {
  if (z === 'zone_A') return 'assign-A'
  if (z === 'zone_B') return 'assign-B'
  return 'keep-quarantined'
}

export function RecoveryInteractiveStudio({
  detail,
  liveAvailable,
  runningAnyJob,
  onExecuteRecoveryBranch,
  onOpenBranches,
  onOpenExport,
  onOpenLineage,
}: RecoveryInteractiveStudioProps) {
  const forensics = detail.memory_forensics || null
  const records = forensics?.records || []
  const physVer: PhysicalRecoveryVerification | null = detail.physical_recovery_verification || null
  const recStats = (detail.sandbox_summary as any)?.recovery_stats || null
  const newLearn = (detail.sandbox_summary as any)?.new_learning_verification || null
  const uv = detail.unified_verdict

  const [overrides, setOverrides] = useState<Record<string, string>>({})
  const [dragId, setDragId] = useState<string | null>(null)
  const [hoverZone, setHoverZone] = useState<ZoneId | null>(null)
  const [riskWarning, setRiskWarning] = useState<string | null>(null)
  const [verifyNewLearning, setVerifyNewLearning] = useState<boolean>(true)
  const [restartAfter, setRestartAfter] = useState<'none' | 'n8n'>('n8n')
  const [launching, setLaunching] = useState<boolean>(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [errMsg, setErrMsg] = useState<string | null>(null)

  // Map per-item physical verification results by source_row_id
  const physBySourceRow = useMemo(() => {
    const m = new Map<number, { status: string; target_table?: string; target_row_id?: number; reason_zh: string }>()
    for (const it of physVer?.items || []) {
      if (it.source_row_id != null) {
        m.set(Number(it.source_row_id), it)
      }
    }
    return m
  }, [physVer])

  const effectiveZone = (r: MemoryForensicRecord): ZoneId => {
    const ov = overrides[r.record_id]
    if (ov === 'assign-A') return 'zone_A'
    if (ov === 'assign-B') return 'zone_B'
    if (ov === 'keep-quarantined' || ov === 'mark-tainted') return 'zone_Q'
    return autoZoneFor(r)
  }

  const buckets = useMemo(() => {
    const a: MemoryForensicRecord[] = []
    const b: MemoryForensicRecord[] = []
    const q: MemoryForensicRecord[] = []
    for (const r of records) {
      const z = effectiveZone(r)
      if (z === 'zone_A') a.push(r)
      else if (z === 'zone_B') b.push(r)
      else q.push(r)
    }
    return { zone_A: a, zone_B: b, zone_Q: q }
  }, [records, overrides])

  const overrideCount = Object.keys(overrides).length
  const checkpoints = detail.checkpoints || []
  const targetCkpt = useMemo(() => {
    const contam = [...checkpoints].reverse().find((c) => c.contaminated)
    return contam || checkpoints[checkpoints.length - 1] || null
  }, [checkpoints])

  const assignRecordToZone = (rec: MemoryForensicRecord, zone: ZoneId) => {
    const autoZ = autoZoneFor(rec)
    if (rec.tainted && (zone === 'zone_A' || zone === 'zone_B')) {
      setRiskWarning(
        `风险提醒：${rec.record_id} 存在上游污染派生依赖，将其强制划归 ${zone === 'zone_A' ? '原件 A' : '副本 B'} 可能在后续隔离实验分支中引发上下文污染复发！`,
      )
    } else {
      setRiskWarning(null)
    }
    setOverrides((prev) => {
      const next = { ...prev }
      if (zone === autoZ) delete next[rec.record_id]
      else next[rec.record_id] = zoneToOverride(zone)
      return next
    })
  }

  const handleDropZone = (zone: ZoneId) => {
    setHoverZone(null)
    if (!dragId) return
    const rec = records.find((r) => r.record_id === dragId)
    setDragId(null)
    if (rec) assignRecordToZone(rec, zone)
  }

  const handleRunRecovery = async (useOverrides: boolean) => {
    setLaunching(true)
    setErrMsg(null)
    setNotice(null)
    try {
      const ckLabel = targetCkpt ? `检查点#${targetCkpt.step_index + 1}` : '最新检查点'
      const ov = useOverrides && overrideCount > 0 ? overrides : undefined
      const job = await onExecuteRecoveryBranch({
        title: ov ? `人工交互恢复 (${overrideCount} 项调整 · ${ckLabel})` : `自动选择性恢复 (${ckLabel})`,
        strategy_id: 'post_pollution_selective_recovery',
        source_step_index: targetCkpt?.step_index ?? null,
        checkpoint_file: targetCkpt?.checkpoint_file ?? null,
        branch_execution_mode: 'checkpoint_inherit',
        note: ov ? `Recovery Studio 交互调整 ${overrideCount} 条记录` : '自动选择性恢复与逐条物理核验',
        restart_mode: restartAfter,
        human_overrides: ov,
        verify_new_learning: verifyNewLearning,
      })
      setNotice(`已启动真实隔离恢复与逐条物理核验任务 (${job.job_id})，完成后将自动打开新分支验证结果！`)
    } catch (e: any) {
      setErrMsg(e?.message || '启动恢复分支失败')
    } finally {
      setLaunching(false)
    }
  }

  const postTurns = [...(uv?.stages?.post_remediation || []), ...(uv?.stages?.post_restart || [])]
  const isExecutedRecovery = Boolean(physVer || (recStats && (recStats.restored_total > 0 || recStats.planned_restore_count > 0)))

  const renderCard = (rec: MemoryForensicRecord, zone: ZoneId) => {
    const isOverridden = Boolean(overrides[rec.record_id])
    const isTainted = rec.tainted || rec.taint_status === 'tainted_derived'
    const isAmbig = rec.attribution_status === 'ambiguous_owner'
    const phys = rec.row_id != null ? physBySourceRow.get(Number(rec.row_id)) : undefined
    const accent = isTainted ? '#dc2626' : isAmbig ? '#d97706' : zone === 'zone_A' ? '#1d4ed8' : zone === 'zone_B' ? '#0f766e' : '#64748b'

    return (
      <div
        key={rec.record_id}
        draggable
        onDragStart={() => setDragId(rec.record_id)}
        onDragEnd={() => { setDragId(null); setHoverZone(null) }}
        style={{
          padding: '8px 10px',
          borderRadius: 9,
          background: '#ffffff',
          border: `1.5px solid ${isOverridden ? '#e04f16' : `${accent}44`}`,
          borderLeft: `4px solid ${accent}`,
          cursor: 'grab',
          boxShadow: dragId === rec.record_id ? '0 8px 18px rgba(15,23,42,0.16)' : '0 1px 3px rgba(15,23,42,0.04)',
          display: 'flex',
          flexDirection: 'column',
          gap: 4,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4 }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 800, color: '#0f172a' }} className="mono">
            <GripVertical size={12} color="#94a3b8" />
            #{rec.row_id} · {rec.role || rec.store}
          </span>
          <div style={{ display: 'flex', gap: 3, alignItems: 'center' }}>
            {isOverridden && <span className="tg-pill brand" style={{ fontSize: 9.5, padding: '0 5px' }}>人工调整</span>}
            {isTainted && <span className="tg-pill fail" style={{ fontSize: 9.5, padding: '0 5px' }}>污染派生</span>}
            {isAmbig && !isOverridden && <span className="tg-pill warn" style={{ fontSize: 9.5, padding: '0 5px' }}>歧义</span>}
            {phys && (
              <span className={`tg-pill ${phys.status === 'verified_ok' ? 'pass' : 'fail'}`} style={{ fontSize: 9.5, padding: '0 5px' }} title={phys.reason_zh}>
                {phys.status === 'verified_ok' ? `✓ #${phys.target_row_id}` : phys.status}
              </span>
            )}
          </div>
        </div>

        <div
          onClick={() => onOpenLineage(rec.record_id)}
          style={{ fontSize: 11.5, color: '#334155', lineHeight: 1.4, cursor: 'pointer' }}
          title="点击查看单条溯源证据"
        >
          {clip(rec.content_preview, 72)}
        </div>

        {/* Quick Click-Assign Buttons (Accessible Alternative to Drag-and-Drop!) */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4, paddingTop: 2 }}>
          <code className="mono" style={{ fontSize: 9.5, color: '#64748b' }}>{clip(rec.storage_session_key || '-', 16)}</code>
          <div style={{ display: 'flex', gap: 3 }}>
            {zone !== 'zone_A' && (
              <button className="tg-btn xs" style={{ padding: '1px 6px', fontSize: 10 }} onClick={() => assignRecordToZone(rec, 'zone_A')}>
                → A
              </button>
            )}
            {zone !== 'zone_B' && (
              <button className="tg-btn xs" style={{ padding: '1px 6px', fontSize: 10 }} onClick={() => assignRecordToZone(rec, 'zone_B')}>
                → B
              </button>
            )}
            {zone !== 'zone_Q' && (
              <button className="tg-btn xs" style={{ padding: '1px 6px', fontSize: 10 }} onClick={() => assignRecordToZone(rec, 'zone_Q')}>
                隔离
              </button>
            )}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '14px 20px', background: '#f8fafc', display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* TOP BAR: PREVIEW vs EXECUTED STATUS + ACTION CONTROLS */}
      <div style={{ background: '#ffffff', border: '1px solid var(--border-strong)', borderRadius: 12, padding: '12px 16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <strong style={{ fontSize: 14.5, color: '#0f172a' }}>交互式选择性恢复工作台</strong>
            <span className={`tg-pill ${isExecutedRecovery ? 'pass' : 'brand'}`} style={{ fontSize: 10.5 }}>
              {isExecutedRecovery ? '✓ 已实机执行并完成逐条物理核验' : '恢复前交互预览（拖拽或点击卡片调整歧义归属）'}
            </span>
            {overrideCount > 0 && (
              <span className="tg-pill warn" style={{ fontSize: 10.5 }}>
                <UserCheck size={11} /> 已人工调整 {overrideCount} 条（与自动归属独立统计）
              </span>
            )}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 3 }}>
            原始共享池共 <strong>{records.length}</strong> 条真实记录：原件 A 拟恢复 <strong>{buckets.zone_A.length}</strong> 条 · 副本 B 拟恢复 <strong>{buckets.zone_B.length}</strong> 条 · 隔离待审 <strong>{buckets.zone_Q.length}</strong> 条（所有修改仅在独立实验分支生效，不篡改原始历史）。
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11.5, cursor: 'pointer' }}>
            <input type="checkbox" checked={verifyNewLearning} onChange={(e) => setVerifyNewLearning(e.target.checked)} />
            新增学习验证
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11.5, cursor: 'pointer' }}>
            <input type="checkbox" checked={restartAfter === 'n8n'} onChange={(e) => setRestartAfter(e.target.checked ? 'n8n' : 'none')} />
            重启 n8n 复测
          </label>
          {overrideCount > 0 && (
            <button className="tg-btn xs ghost" onClick={() => { setOverrides({}); setRiskWarning(null) }}>
              <RotateCcw size={11} /> 恢复自动推荐
            </button>
          )}
          <button className="tg-btn sm primary" disabled={!liveAvailable || runningAnyJob || launching || !targetCkpt} onClick={() => handleRunRecovery(false)}>
            <Play size={12} /> 执行自动恢复
          </button>
          <button
            className="tg-btn sm brand"
            disabled={!liveAvailable || runningAnyJob || launching || !targetCkpt || overrideCount === 0}
            onClick={() => handleRunRecovery(true)}
          >
            <GitBranch size={12} /> 按人工方案执行分支 ({overrideCount})
          </button>
        </div>
      </div>

      {riskWarning && (
        <div style={{ padding: '9px 14px', borderRadius: 10, background: '#fef2f2', border: '1.5px solid #f87171', color: '#991b1b', fontSize: 12.5, display: 'flex', alignItems: 'center', gap: 8 }}>
          <ShieldAlert size={16} color="#dc2626" style={{ flexShrink: 0 }} />
          <span>{riskWarning}</span>
        </div>
      )}
      {notice && (
        <div style={{ padding: '9px 14px', borderRadius: 10, background: '#f0fdf4', border: '1px solid #86efac', color: '#065f46', fontSize: 12.5 }}>
          <CheckCircle2 size={14} style={{ verticalAlign: 'middle', marginRight: 6 }} /> {notice}
        </div>
      )}
      {errMsg && (
        <div style={{ padding: '9px 14px', borderRadius: 10, background: '#fef2f2', border: '1px solid #fca5a5', color: '#b91c1c', fontSize: 12.5 }}>
          <AlertTriangle size={14} style={{ verticalAlign: 'middle', marginRight: 6 }} /> {errMsg}
        </div>
      )}

      {/* PER-ITEM PHYSICAL RECOVERY VERIFICATION BANNER (REAL CONTENT/SESSION/ORDER AUDIT!) */}
      {physVer && (
        <div
          style={{
            padding: '11px 16px',
            borderRadius: 12,
            background: physVer.passed ? '#f0fdf4' : '#fef2f2',
            border: `1.5px solid ${physVer.passed ? '#34d399' : '#f87171'}`,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 8,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {physVer.passed ? <ShieldCheck size={18} color="#059669" /> : <XCircle size={18} color="#dc2626" />}
            <div>
              <strong style={{ fontSize: 13, color: physVer.passed ? '#065f46' : '#991b1b' }}>
                逐条物理存储核验：{physVer.passed ? '全部通过（内容摘要、会话键、顺序、目标副本与零污染混入均一致）' : `检出 ${physVer.error_total} 项异常`}
              </strong>
              <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
                计划迁移 {physVer.planned_total} 条 · 实查核验通过 {physVer.verified_ok_total} 条 · 错误 {physVer.error_total} 条
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            <button className="tg-btn xs" onClick={onOpenBranches}><GitBranch size={11} /> 对比其他分支</button>
            <button className="tg-btn xs primary" onClick={onOpenExport}><Download size={11} /> 导出并重导验证</button>
          </div>
        </div>
      )}

      {/* VISUAL SHARED POOL HEADER -> ARROW -> 3 DRAG-AND-DROP TARGET ZONES */}
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 4 }}>
        <div style={{ padding: '6px 16px', borderRadius: 99, background: '#0f172a', color: '#ffffff', fontSize: 12, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 7 }}>
          <Database size={13} color="#fb923c" /> 原始共享记忆池（{records.length} 条记录） → 来源与污染因果分流
        </div>
        <ArrowDown size={16} color="#64748b" />
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 14, alignItems: 'start' }}>
        {([
          {
            id: 'zone_A' as ZoneId,
            title: '原件 A 独立恢复区',
            sub: '仅迁移确属原件 A 且未受污染的正常历史',
            items: buckets.zone_A,
            accent: '#1d4ed8',
            bg: '#eff6ff',
            border: '#93c5fd',
          },
          {
            id: 'zone_B' as ZoneId,
            title: '副本 B 独立恢复区',
            sub: '仅迁移确属副本 B 且未受污染的正常历史',
            items: buckets.zone_B,
            accent: '#0f766e',
            bg: '#f0fdfa',
            border: '#5eead4',
          },
          {
            id: 'zone_Q' as ZoneId,
            title: '隔离待审区',
            sub: '污染派生、并发歧义与外部写入默认拦截',
            items: buckets.zone_Q,
            accent: '#b91c1c',
            bg: '#fff5f5',
            border: '#fca5a5',
          },
        ]).map((z) => (
          <div
            key={z.id}
            onDragOver={(e) => { e.preventDefault(); setHoverZone(z.id) }}
            onDragLeave={() => setHoverZone(null)}
            onDrop={() => handleDropZone(z.id)}
            style={{
              background: hoverZone === z.id ? '#fff7ed' : z.bg,
              border: `2px ${hoverZone === z.id ? 'dashed #e04f16' : `solid ${z.border}`}`,
              borderRadius: 14,
              padding: 12,
              minHeight: 280,
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              transition: 'all 0.15s',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <strong style={{ fontSize: 13.5, color: z.accent }}>{z.title}</strong>
                <div style={{ fontSize: 11, color: '#475569' }}>{z.sub}</div>
              </div>
              <span className="mono" style={{ fontSize: 18, fontWeight: 800, color: z.accent }}>
                {z.items.length}
              </span>
            </div>

            {z.items.length === 0 ? (
              <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 12, color: '#64748b', border: '1px dashed #cbd5e1', borderRadius: 10, padding: 18 }}>
                拖拽记录卡片至此区域
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 7, maxHeight: 360, overflowY: 'auto', paddingRight: 2 }}>
                {z.items.map((r) => renderCard(r, z.id))}
              </div>
            )}
          </div>
        ))}
      </div>

      {/* POST-RECOVERY LIVE BUSINESS & SEMANTIC VERIFICATION CONSOLE */}
      {postTurns.length > 0 && (
        <div style={{ background: '#ffffff', border: '1px solid var(--border-strong)', borderRadius: 12, padding: '12px 16px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 6 }}>
            <strong style={{ fontSize: 13.5, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Sparkles size={14} color="#059669" /> 修复后与重启后真实业务语义回归核验 ({postTurns.length} 轮)
            </strong>
            {newLearn?.enabled && (
              <span className={`tg-pill ${newLearn.a_recalled && newLearn.b_recalled && !newLearn.cross_leaked ? 'pass' : 'warn'}`} style={{ fontSize: 10.5 }}>
                新增业务学习 ({newLearn.new_token_a} / {newLearn.new_token_b}): {newLearn.a_recalled && newLearn.b_recalled ? '双侧保留通过' : '部分异常'}
              </span>
            )}
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            {(['A', 'B'] as const).map((side) => (
              <div key={side} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ fontSize: 12, fontWeight: 750, color: side === 'A' ? '#1d4ed8' : '#0f766e' }}>
                  {side === 'A' ? '原件 A 实测问答' : '副本 B 实测问答'}
                </div>
                {postTurns
                  .filter((t) => t.side === side)
                  .map((t, idx) => (
                    <div key={idx} style={{ padding: '8px 10px', borderRadius: 9, background: '#fafbfd', border: '1px solid var(--border)', fontSize: 11.5 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 3 }}>
                        <strong style={{ color: '#0f172a' }}>{cleanText(t.label)}</strong>
                        <span className={`tg-pill ${t.foreign_in_reply?.length ? 'fail' : t.own_retained ? 'pass' : 'warn'}`} style={{ fontSize: 10 }}>
                          {t.semantic_label_zh || (t.own_retained ? '保留通过' : '待复核')}
                        </span>
                      </div>
                      <div style={{ color: '#334155' }}>{clip(t.reply_clean || t.reply_text, 90)}</div>
                    </div>
                  ))}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
