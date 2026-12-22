import { useEffect, useMemo, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  ArrowDownRight,
  ArrowRight,
  ArrowUpLeft,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Database,
  Eye,
  EyeOff,
  Flame,
  FlaskConical,
  GitBranch,
  GitMerge,
  GripVertical,
  Layers,
  Lock,
  Maximize2,
  Minimize2,
  Pause,
  Play,
  Redo2,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  SkipBack,
  SkipForward,
  Sliders,
  Sparkles,
  Undo2,
  XCircle,
} from 'lucide-react'
import { api } from '../api/client'
import { ContaminationGraphCanvas } from './ContaminationGraphCanvas'
import { WorkflowTopologyGraph } from './WorkflowTopologyGraph'
import type {
  BranchRecord,
  ContaminationTimelineEvent,
  ExecutionCoverage,
  ExperimentDetail,
  ExperienceMode,
  LiveJob,
  MemoryForensicRecord,
  RecurrenceAttribution,
  VerdictTurn,
} from '../types/forkmanta'
import { businessPillMeta, cleanText, clip, safetyPillMeta } from '../utils/format'

export type WorkbenchLayoutMode = 'split' | 'fullscreen' | 'recovery_focus'
type CanvasPerspective = 'propagation' | 'topology' | 'coverage'
type InspectorTab = 'focus_lineage' | 'recovery' | 'qa_stream'
type ZoneId = 'zone_A' | 'zone_B' | 'zone_shared' | 'zone_Q'

interface UnifiedWorkbenchProps {
  detail: ExperimentDetail
  experienceMode: ExperienceMode
  layoutMode: WorkbenchLayoutMode
  onLayoutModeChange: (m: WorkbenchLayoutMode) => void
  liveAvailable: boolean
  runningAnyJob: boolean
  onExecuteBranch: (payload: {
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
  onOpenExperiment: (expId: string) => void
  onOpenBranches: () => void
  onOpenExport: () => void
  onOpenCounterfactual?: () => void
}

const STAGE_META: Record<string, { short: string; color: string; bg: string }> = {
  T0_first_normal_write: { short: 'T0 写入', color: '#1d4ed8', bg: '#eff6ff' },
  T1_first_shared_zone_mix: { short: 'T1 混合', color: '#b45309', bg: '#fffbeb' },
  T2_first_cross_side_read: { short: 'T2 跨读', color: '#dc2626', bg: '#fef2f2' },
  T3_first_llm_context_exposure: { short: 'T3 上下文', color: '#c2410c', bg: '#fff7ed' },
  T4_first_output_leak: { short: 'T4 泄露', color: '#b91c1c', bg: '#fee2e2' },
  T4b_first_workflow_output_delivered: { short: 'T4b 送达', color: '#991b1b', bg: '#fee2e2' },
  T5_first_derived_tainted_write: { short: 'T5 写回', color: '#7f1d1d', bg: '#fef2f2' },
}

const TAINT_BADGE: Record<string, { label: string; color: string; bg: string }> = {
  clean_A: { label: '干净 · 原件 A', color: '#1d4ed8', bg: '#eff6ff' },
  clean_B: { label: '干净 · 副本 B', color: '#0f766e', bg: '#f0fdfa' },
  approved_shared: { label: '允许共享', color: '#059669', bg: '#ecfdf5' },
  tainted_derived: { label: '污染派生', color: '#dc2626', bg: '#fef2f2' },
  ambiguous: { label: '并发歧义', color: '#d97706', bg: '#fffbeb' },
  external: { label: '外部/未知', color: '#b45309', bg: '#fffbeb' },
  insufficient: { label: '证据不足', color: '#64748b', bg: '#f1f5f9' },
}

const OBS_LABEL: Record<string, { text: string; cls: string }> = {
  observed: { text: '直接观测', cls: 'pass' },
  inferred: { text: '因果推断', cls: 'warn' },
  ambiguous: { text: '多候选歧义', cls: 'warn' },
  unknown: { text: '缺少时钟', cls: 'neutral' },
}

const PHYS_STATUS_META: Record<string, { label: string; bg: string; border: string; color: string }> = {
  verified: { label: '全部通过 (VERIFIED)', bg: '#f0fdf4', border: '#86efac', color: '#065f46' },
  failed: { label: '核验失败 (FAILED)', bg: '#fef2f2', border: '#fca5a5', color: '#991b1b' },
  partially_verified: { label: '部分核验 (PARTIAL)', bg: '#fffbeb', border: '#fcd34d', color: '#92400e' },
  not_verified: { label: '未能核验 (NOT VERIFIED)', bg: '#fffbeb', border: '#fcd34d', color: '#92400e' },
  not_applicable: { label: '无恢复任务 (N/A)', bg: '#f8fafc', border: '#cbd5e1', color: '#475569' },
}

function autoZoneFor(r: MemoryForensicRecord): ZoneId {
  if (r.recommended_action === 'restore_A') return 'zone_A'
  if (r.recommended_action === 'restore_B') return 'zone_B'
  if (r.recommended_action === 'keep_shared') return 'zone_shared'
  return 'zone_Q'
}

function zoneToOverride(z: ZoneId): string {
  if (z === 'zone_A') return 'assign-A'
  if (z === 'zone_B') return 'assign-B'
  if (z === 'zone_shared') return 'allow-shared'
  return 'keep-quarantined'
}

function zoneLabel(z: ZoneId): string {
  if (z === 'zone_A') return '原件 A 独立恢复区'
  if (z === 'zone_B') return '副本 B 独立恢复区'
  if (z === 'zone_shared') return '允许共享区'
  return '隔离待审区'
}

function fmtRelMs(relMs?: number | null): string {
  if (relMs == null) return '顺序推断'
  const sign = relMs >= 0 ? '+' : ''
  if (Math.abs(relMs) >= 1000) return `T2 ${sign}${(relMs / 1000).toFixed(2)}s`
  return `T2 ${sign}${relMs.toFixed(1)}ms`
}

export function UnifiedWorkbench({
  detail,
  experienceMode,
  layoutMode,
  onLayoutModeChange,
  liveAvailable,
  runningAnyJob,
  onExecuteBranch,
  onOpenExperiment,
  onOpenBranches,
  onOpenExport,
  onOpenCounterfactual,
}: UnifiedWorkbenchProps) {
  const forensics = detail.memory_forensics || null
  const records = forensics?.records || []
  const timelineData = forensics?.contamination_timeline || null
  const milestones = timelineData?.milestones || {}
  const firstInc = forensics?.first_cross_side_incident || null
  const uv = detail.unified_verdict || null
  const phys = detail.physical_recovery_verification || null
  const recurrence: RecurrenceAttribution | null = detail.recurrence_attribution || null

  const recById = useMemo(() => {
    const m = new Map<string, MemoryForensicRecord>()
    for (const r of records) m.set(r.record_id, r)
    return m
  }, [records])

  const allTurns: VerdictTurn[] = useMemo(() => {
    if (!uv?.stages) return []
    return [
      ...(uv.stages.initial || []),
      ...(uv.stages.followup || []),
      ...(uv.stages.post_remediation || []),
      ...(uv.stages.post_restart || []),
    ]
  }, [uv])

  // Real-timestamp timeline steps
  const timelineSteps: ContaminationTimelineEvent[] = useMemo(() => {
    if (timelineData?.events?.length) return timelineData.events
    return (detail.graph?.timeline || []).map((ev, i) => ({
      event_id: `g-${i}`,
      kind: ev.status === 'danger' ? 'output_leak' : 'normal_write',
      stage_code: null,
      ts_ms: ev.ts_ms ?? null,
      time_source: ev.ts_ms != null ? 'recorded' : 'order_only',
      observation_status: ev.ts_ms != null ? 'observed' : 'inferred',
      side: ev.actor === 'A' || ev.actor === 'B' ? ev.actor : null,
      exec_id: null,
      record_id: null,
      summary_zh: ev.summary || ev.title,
      content_preview: ev.title,
      visible_record_ids: records.map((r) => r.record_id),
    }))
  }, [timelineData, detail.graph?.timeline, records])

  // Default cursor lands cleanly on T2 (first cross-read) or latest event
  const defaultCursor = useMemo(() => {
    const t2Idx = timelineSteps.findIndex((e) => e.stage_code === 'T2_first_cross_side_read')
    if (t2Idx >= 0) return t2Idx
    const t4Idx = timelineSteps.findIndex((e) => e.stage_code === 'T4_first_output_leak')
    if (t4Idx >= 0) return t4Idx
    return Math.max(0, timelineSteps.length - 1)
  }, [timelineSteps])

  // === UNIFIED CONTINUOUS STATE (preserved across canvas, lineage, recovery & compare!) ===
  const [cursor, setCursor] = useState<number>(defaultCursor)
  const [playing, setPlaying] = useState<boolean>(false)
  const [speedMs, setSpeedMs] = useState<number>(1300)
  const [canvasView, setCanvasView] = useState<CanvasPerspective>('propagation')
  const [dimUnrelated, setDimUnrelated] = useState<boolean>(false)
  const [splitPct, setSplitPct] = useState<number>(64)
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>(
    recurrence?.recurrence_detected || phys ? 'recovery' : 'focus_lineage',
  )
  const [lineageDir, setLineageDir] = useState<'reverse' | 'forward'>('reverse')
  const [selectedRecordId, setSelectedRecordId] = useState<string | null>(
    recurrence?.culprit_record_ids?.[0] || firstInc?.source_record_id || records[0]?.record_id || null,
  )
  const [showLlmContext, setShowLlmContext] = useState<boolean>(experienceMode === 'pro')
  const [showBranchDock, setShowBranchDock] = useState<boolean>(true)
  const [showFutureTurns, setShowFutureTurns] = useState<boolean>(false)

  // === v0.9.1 UNIFIED LOCKED CHECKPOINT STATE (Fixes preview vs execution mismatch!) ===
  const availableCheckpoints = detail.checkpoints || []
  const defaultCkptFile: string | null = useMemo(() => {
    if (!availableCheckpoints.length) return null
    const contam = availableCheckpoints.filter((c) => c.contaminated)
    // Prefer the LATEST contaminated checkpoint (e.g. step_02.json with 12 rows after T4 leak) instead of step_01.json!
    if (contam.length) return contam[contam.length - 1].checkpoint_file ?? null
    return availableCheckpoints[availableCheckpoints.length - 1].checkpoint_file ?? null
  }, [availableCheckpoints])

  const [lockedCkptFile, setLockedCkptFile] = useState<string | null>(defaultCkptFile)
  const [ckptPreview, setCkptPreview] = useState<any | null>(null)
  const [ckptLoading, setCkptLoading] = useState<boolean>(false)
  const [ckptSwitchNote, setCkptSwitchNote] = useState<string | null>(null)

  // Interactive recovery overrides with full Undo / Redo history!
  const [overrideStack, setOverrideStack] = useState<Array<Record<string, ZoneId>>>([{}])
  const [stackPtr, setStackPtr] = useState<number>(0)
  const [dragRecordId, setDragRecordId] = useState<string | null>(null)
  const [hoverZone, setHoverZone] = useState<ZoneId | null>(null)
  const [restartMode, setRestartMode] = useState<'none' | 'n8n'>('none')
  const [verifyNewLearning, setVerifyNewLearning] = useState<boolean>(false)
  const [launching, setLaunching] = useState<boolean>(false)
  const [launchNotice, setLaunchNotice] = useState<string | null>(null)
  const [launchError, setLaunchError] = useState<string | null>(null)

  const overrides = overrideStack[stackPtr] || {}

  // Reset only when experiment ID changes
  useEffect(() => {
    setCursor(defaultCursor)
    setPlaying(false)
    setSelectedRecordId(recurrence?.culprit_record_ids?.[0] || firstInc?.source_record_id || records[0]?.record_id || null)
    setLockedCkptFile(defaultCkptFile)
    setCkptPreview(null)
    setCkptSwitchNote(null)
    setOverrideStack([{}])
    setStackPtr(0)
    setLaunchNotice(null)
    setLaunchError(null)
    setInspectorTab(recurrence?.recurrence_detected || phys ? 'recovery' : 'focus_lineage')
  }, [detail.summary.id, defaultCursor, defaultCkptFile])

  // Load exact locked checkpoint state from backend so preview == execution!
  useEffect(() => {
    if (!lockedCkptFile) {
      setCkptPreview(null)
      return
    }
    let alive = true
    setCkptLoading(true)
    api
      .checkpointState(detail.summary.id, { checkpoint_file: lockedCkptFile })
      .then((res) => {
        if (!alive) return
        setCkptPreview(res)
        // Drop overrides that do not exist in the newly selected checkpoint
        const validIds = new Set<string>((res.records || []).map((r: any) => String(r.record_id)))
        const curOv = overrideStack[stackPtr] || {}
        const dropped = Object.keys(curOv).filter((k) => !validIds.has(k))
        if (dropped.length > 0) {
          const cleaned: Record<string, ZoneId> = {}
          for (const [k, v] of Object.entries(curOv)) {
            if (validIds.has(k)) cleaned[k] = v
          }
          setOverrideStack([cleaned])
          setStackPtr(0)
          setCkptSwitchNote(`切换历史节点后已自动清理 ${dropped.length} 条该节点尚未产生的改派`)
        }
      })
      .catch(() => {
        if (alive) setCkptPreview(null)
      })
      .finally(() => {
        if (alive) setCkptLoading(false)
      })
    return () => {
      alive = false
    }
  }, [detail.summary.id, lockedCkptFile])

  useEffect(() => {
    setShowLlmContext(experienceMode === 'pro')
  }, [experienceMode])

  useEffect(() => {
    if (!playing || timelineSteps.length <= 1) return
    const timer = window.setInterval(() => {
      setCursor((prev) => {
        if (prev >= timelineSteps.length - 1) {
          setPlaying(false)
          return prev
        }
        return prev + 1
      })
    }, speedMs)
    return () => window.clearInterval(timer)
  }, [playing, speedMs, timelineSteps.length])

  const activeEvt = timelineSteps[Math.min(cursor, Math.max(0, timelineSteps.length - 1))] || null

  const t2Idx = useMemo(() => timelineSteps.findIndex((e) => e.stage_code === 'T2_first_cross_side_read'), [timelineSteps])
  const t3Idx = useMemo(() => timelineSteps.findIndex((e) => e.stage_code === 'T3_first_llm_context_exposure'), [timelineSteps])
  const t4Idx = useMemo(() => timelineSteps.findIndex((e) => e.stage_code === 'T4_first_output_leak'), [timelineSteps])
  const t5Idx = useMemo(() => timelineSteps.findIndex((e) => e.stage_code === 'T5_first_derived_tainted_write'), [timelineSteps])
  const hasLeakOccurredAtCursor = t4Idx < 0 || cursor >= t4Idx
  const leakExecId = firstInc?.reader_exec_id ?? (t4Idx >= 0 ? timelineSteps[t4Idx]?.exec_id : null) ?? null

  // === TRUE PER-AGENT TIME-CURSOR STATE (v0.9.2: Fixes Codex P0 3.4 Agent B T4+203ms future-bleed!) ===
  // Compare each turn's ACTUAL gateway response completion timestamp (`response_ts_ms`) against
  // `activeEvt.ts_ms`! When `response_ts_ms` is present (e.g. A=1797854287831.4ms vs B=1797854288034.5ms),
  // Agent B's later reply is STRICTLY hidden at A's T4 cursor!
  const occurredCompletedExecs = useMemo(() => {
    const completed = new Set<number>()
    let maxCompleted = 0
    for (let i = 0; i <= Math.min(cursor, timelineSteps.length - 1); i++) {
      const ev = timelineSteps[i]
      if (ev?.exec_id != null && ev.kind !== 'cross_side_read' && ev.kind !== 'llm_context_exposure') {
        completed.add(Number(ev.exec_id))
        if (Number(ev.exec_id) > maxCompleted) maxCompleted = Number(ev.exec_id)
      }
    }
    return { completed, maxCompleted }
  }, [timelineSteps, cursor])

  const { turnsUpToCursor, futureTurns } = useMemo(() => {
    if (!timelineSteps.length) {
      return { turnsUpToCursor: allTurns, futureTurns: [] as VerdictTurn[] }
    }
    const curTs = activeEvt?.ts_ms ?? null
    const past: VerdictTurn[] = []
    const fut: VerdictTurn[] = []
    for (const t of allTurns) {
      const respTs = (t as any).response_ts_ms as number | null | undefined
      const isFutureLeakReply = !hasLeakOccurredAtCursor && leakExecId != null && t.exec_id === leakExecId
      if (isFutureLeakReply) {
        fut.push(t)
      } else if (curTs != null && respTs != null) {
        // Real physical wall-clock gate (tolerance 0.5ms for float rounding)
        if (respTs <= curTs + 0.5) {
          past.push(t)
        } else {
          fut.push(t)
        }
      } else if (t.exec_id == null) {
        past.push(t)
      } else if (occurredCompletedExecs.completed.has(Number(t.exec_id)) || Number(t.exec_id) <= occurredCompletedExecs.maxCompleted) {
        past.push(t)
      } else {
        fut.push(t)
      }
    }
    return { turnsUpToCursor: past, futureTurns: fut }
  }, [allTurns, timelineSteps.length, activeEvt?.ts_ms, occurredCompletedExecs, hasLeakOccurredAtCursor, leakExecId])

  const latestTurnAAtCursor = useMemo(() => {
    const aTurns = turnsUpToCursor.filter((t) => t.side === 'A')
    if (uv?.safety_verdict === 'verified_isolated') {
      const postA = allTurns.filter((t) => t.side === 'A' && !t.foreign_in_reply?.length)
      if (postA.length) return postA[postA.length - 1]
    }
    if (!aTurns.length) return null
    if (activeEvt?.side === 'A' && activeEvt.exec_id != null) {
      const exact = aTurns.find((t) => t.exec_id === activeEvt.exec_id)
      if (exact) return exact
    }
    return aTurns[aTurns.length - 1]
  }, [turnsUpToCursor, activeEvt, uv?.safety_verdict, allTurns])

  const latestTurnBAtCursor = useMemo(() => {
    const bTurns = turnsUpToCursor.filter((t) => t.side === 'B')
    if (uv?.safety_verdict === 'verified_isolated') {
      const postB = allTurns.filter((t) => t.side === 'B' && !t.foreign_in_reply?.length)
      if (postB.length) return postB[postB.length - 1]
    }
    if (!bTurns.length) return null
    if (activeEvt?.side === 'B' && activeEvt.exec_id != null) {
      const exact = bTurns.find((t) => t.exec_id === activeEvt.exec_id)
      if (exact) return exact
    }
    return bTurns[bTurns.length - 1]
  }, [turnsUpToCursor, activeEvt, uv?.safety_verdict, allTurns])

  // Visible memory records STRICTLY at `cursor`
  const visibleRecords = useMemo(() => {
    if (!records.length) return []
    const visIds = activeEvt?.visible_record_ids
    if (visIds && visIds.length > 0) {
      const s = new Set(visIds)
      return records.filter((r) => s.has(r.record_id))
    }
    return records
  }, [records, activeEvt])

  // Selected record & causal lineage sets (for dim-unrelated highlighting on canvas!)
  const selectedRec: MemoryForensicRecord | null = useMemo(() => {
    if (selectedRecordId && recById.has(selectedRecordId)) return recById.get(selectedRecordId)!
    if (activeEvt?.record_id && recById.has(activeEvt.record_id)) return recById.get(activeEvt.record_id)!
    return records[0] || null
  }, [selectedRecordId, recById, activeEvt, records])

  const causalRelatedIds = useMemo(() => {
    const s = new Set<string>()
    if (!selectedRec) return s
    s.add(selectedRec.record_id)
    for (const id of selectedRec.caused_by_records || []) s.add(id)
    for (const id of selectedRec.derived_records || []) s.add(id)
    return s
  }, [selectedRec])

  // === UNIFIED LOCKED CHECKPOINT RECORDS (Recovery Board == Executed Checkpoint!) ===
  const recoveryRecords: MemoryForensicRecord[] = useMemo(() => {
    if (ckptPreview?.records?.length) {
      return (ckptPreview.records as any[]).map((cr) => {
        const full = recById.get(cr.record_id)
        if (full) return { ...full, recommended_action: cr.recommended_action || full.recommended_action }
        return {
          record_id: cr.record_id,
          store: cr.store || 'postgres',
          location: cr.location || 'public.chat_histories',
          row_id: cr.row_id ?? null,
          role: cr.role ?? null,
          storage_session_key: cr.storage_session_key ?? null,
          content_preview: cr.content_preview || '',
          full_content: cr.content_preview || '',
          writer_side: cr.writer_side ?? null,
          business_owner: cr.business_owner ?? cr.writer_side ?? null,
          writer_exec_id: null,
          write_ts_ms: null,
          taint_status: cr.taint_status || 'ambiguous',
          tainted: Boolean(cr.tainted),
          recommended_action: cr.recommended_action || 'quarantine',
          evidence_reasons: [],
          identity: {},
          read_by_execs: [],
          leaked_in_replies: [],
          caused_by_records: [],
          derived_records: [],
        } as unknown as MemoryForensicRecord
      })
    }
    return records
  }, [ckptPreview, recById, records])

  const recoveryRecById = useMemo(() => {
    const m = new Map<string, MemoryForensicRecord>()
    for (const r of recoveryRecords) m.set(r.record_id, r)
    return m
  }, [recoveryRecords])

  // Recovery zones & live pre-execution risk computation (STRICTLY from locked checkpoint!)
  const zones = useMemo(() => {
    const zA: MemoryForensicRecord[] = []
    const zB: MemoryForensicRecord[] = []
    const zS: MemoryForensicRecord[] = []
    const zQ: MemoryForensicRecord[] = []
    for (const r of recoveryRecords) {
      const z = overrides[r.record_id] || autoZoneFor(r)
      if (z === 'zone_A') zA.push(r)
      else if (z === 'zone_B') zB.push(r)
      else if (z === 'zone_shared') zS.push(r)
      else zQ.push(r)
    }
    return { zone_A: zA, zone_B: zB, zone_shared: zS, zone_Q: zQ }
  }, [recoveryRecords, overrides])

  const overrideEntries = useMemo(() => {
    const out: Array<{
      record: MemoryForensicRecord
      fromZone: ZoneId
      toZone: ZoneId
      action: string
      highRisk: boolean
      riskSummary: string
    }> = []
    for (const [rid, toZone] of Object.entries(overrides)) {
      const rec = recoveryRecById.get(rid) || recById.get(rid)
      if (!rec) continue
      const fromZone = autoZoneFor(rec)
      if (fromZone === toZone) continue
      const isTainted = rec.tainted || rec.taint_status === 'tainted_derived' || rec.taint_status === 'external'
      const isWrongSide =
        (rec.business_owner === 'B' && toZone === 'zone_A') ||
        (rec.business_owner === 'A' && toZone === 'zone_B')
      const highRisk = (isTainted || isWrongSide) && (toZone === 'zone_A' || toZone === 'zone_B' || toZone === 'zone_shared')
      let riskSummary = '人工复核调整归属（低风险歧义分流）'
      if (isTainted && (toZone === 'zone_A' || toZone === 'zone_B')) {
        riskSummary = `高风险：该记录为「${TAINT_BADGE[rec.taint_status]?.label || rec.taint_status}」，强行划归 ${zoneLabel(toZone)} 可能在后续业务追问中引发真实污染复发`
      } else if (isWrongSide) {
        riskSummary = `高风险：该记录原属 ${rec.business_owner === 'B' ? '副本 B' : '原件 A'}，错误改派至 ${zoneLabel(toZone)} 将把异侧业务事实写入目标独立存储`
      }
      out.push({ record: rec, fromZone, toZone, action: zoneToOverride(toZone), highRisk, riskSummary })
    }
    return out
  }, [overrides, recoveryRecById, recById])

  const highRiskOverrides = overrideEntries.filter((e) => e.highRisk)

  const physByRow = useMemo(() => {
    const m = new Map<string, any>()
    for (const it of phys?.items || []) {
      if (it.source_row_id != null) m.set(`row_${it.source_row_id}`, it)
      if (it.source_key != null && it.pos != null) m.set(`${it.source_key}:${it.pos}`, it)
      if (it.point_id != null) m.set(String(it.point_id), it)
    }
    return m
  }, [phys])

  // Undo / Redo helpers
  const moveRecord = (rid: string, targetZone: ZoneId) => {
    const rec = recoveryRecById.get(rid) || recById.get(rid)
    if (!rec) return
    const next = { ...overrides }
    if (autoZoneFor(rec) === targetZone) {
      delete next[rid]
    } else {
      next[rid] = targetZone
    }
    const truncated = overrideStack.slice(0, stackPtr + 1)
    truncated.push(next)
    setOverrideStack(truncated)
    setStackPtr(truncated.length - 1)
    setSelectedRecordId(rid)
  }

  const canUndo = stackPtr > 0
  const canRedo = stackPtr < overrideStack.length - 1
  const handleUndo = () => canUndo && setStackPtr((p) => p - 1)
  const handleRedo = () => canRedo && setStackPtr((p) => p + 1)
  const handleResetOverrides = () => {
    const truncated = overrideStack.slice(0, stackPtr + 1)
    truncated.push({})
    setOverrideStack(truncated)
    setStackPtr(truncated.length - 1)
  }

  // Strictly locked checkpoint object (Preview == Execution!)
  const lockedCkpt = useMemo(() => {
    if (!availableCheckpoints.length) return null
    if (lockedCkptFile) {
      const hit = availableCheckpoints.find((c) => c.checkpoint_file === lockedCkptFile)
      if (hit) return hit
    }
    return availableCheckpoints[availableCheckpoints.length - 1]
  }, [availableCheckpoints, lockedCkptFile])

  const handleLaunchRecovery = async (useHumanOverrides: boolean, customTitle?: string) => {
    setLaunching(true)
    setLaunchError(null)
    setLaunchNotice(null)
    try {
      const ovMap: Record<string, string> = {}
      if (useHumanOverrides) {
        for (const e of overrideEntries) ovMap[e.record.record_id] = e.action
      }
      const isWrongDemo = useHumanOverrides && highRiskOverrides.length > 0
      const stepIdx = lockedCkpt?.step_index ?? ckptPreview?.step_index ?? 2
      const ckptFile = lockedCkpt?.checkpoint_file ?? lockedCkptFile ?? null
      const job = await onExecuteBranch({
        title:
          customTitle ||
          (isWrongDemo
            ? `人工错误改派分支 (${highRiskOverrides.length} 条风险改派 · ${ckptFile || `step_${stepIdx}`})`
            : useHumanOverrides && overrideEntries.length > 0
              ? `人工复核恢复分支 (${overrideEntries.length} 项调整 · ${ckptFile || `step_${stepIdx}`})`
              : `自动选择性恢复分支 (${ckptFile || `检查点#${stepIdx + 1}`})`),
        strategy_id: 'post_pollution_selective_recovery',
        source_step_index: stepIdx,
        checkpoint_file: ckptFile,
        branch_execution_mode: 'checkpoint_inherit',
        note: isWrongDemo
          ? `锁定历史节点 ${ckptFile}（继承 ${recoveryRecords.length} 条记忆）执行风险改派验证：${highRiskOverrides.map((x) => `${x.record.record_id}->${x.action}`).join('; ')}`
          : `锁定历史节点 ${ckptFile}（继承 ${recoveryRecords.length} 条记忆）触发真实选择性恢复与逐条存储核验`,
        restart_mode: restartMode,
        human_overrides: Object.keys(ovMap).length ? ovMap : undefined,
        verify_new_learning: verifyNewLearning,
      })
      setLaunchNotice(`已基于锁定节点 ${ckptFile || `step_${stepIdx}`}（${recoveryRecords.length} 条记忆）启动真实隔离实验分支 (${job.job_id})`)
    } catch (e: any) {
      setLaunchError(e?.message || '启动恢复分支失败')
    } finally {
      setLaunching(false)
    }
  }

  // Jump helpers
  const jumpToStage = (code: string) => {
    const idx = timelineSteps.findIndex((e) => e.stage_code === code)
    if (idx >= 0) {
      setPlaying(false)
      setCursor(idx)
      const ev = timelineSteps[idx]
      if (ev?.record_id) setSelectedRecordId(ev.record_id)
    }
  }

  const focusReplyForReverseTrace = (turn: VerdictTurn) => {
    // Jump directly to the offending source record without leaving the workspace!
    const matched =
      records.find((r) => turn.exec_id != null && (r.read_by_execs || []).some((rd) => rd.exec_id === turn.exec_id && rd.cross_side)) ||
      records.find((r) => turn.exec_id != null && r.writer_exec_id === turn.exec_id) ||
      (firstInc?.source_record_id ? recById.get(firstInc.source_record_id) : null) ||
      records[0]
    if (matched) setSelectedRecordId(matched.record_id)
    setLineageDir('reverse')
    setInspectorTab('focus_lineage')
    setDimUnrelated(true)
  }

  // Drag-resize split pane
  const startSplitDrag = (e: React.MouseEvent) => {
    e.preventDefault()
    const sx = e.clientX
    const sp = splitPct
    const w = window.innerWidth || 1440
    const onMove = (mv: MouseEvent) => {
      setSplitPct(Math.min(76, Math.max(46, Math.round((sp + ((mv.clientX - sx) / w) * 100) * 10) / 10)))
    }
    const onUp = () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  const topology = detail.workflow_topology || detail.generic_analysis?.workflow_topology || null
  const coverage: ExecutionCoverage | null =
    detail.execution_coverage || ((detail.sandbox_summary as any)?.execution_coverage as ExecutionCoverage | null) || null
  const hasTopology = Boolean(topology?.nodes?.length)
  const covExec = coverage?.executed_non_bypassed_count ?? coverage?.executed_original_nodes?.length ?? 0
  const covTotal = coverage?.active_non_bypassed_total ?? Math.max(1, (topology?.nodes?.length || 1) - (coverage?.bypassed_nodes?.length || 0))
  const sharedNames = (detail.discovery?.shared || []).map((g: any) => String(g.key || '')).filter(Boolean)
  const sharedTitle = sharedNames[0] || records[0]?.location || '共享持久化存储'
  const isIsolatedNow = (uv?.remaining_shared_count ?? sharedNames.length) === 0 && uv?.safety_verdict === 'verified_isolated'
  const isCrossReadNow =
    activeEvt?.kind === 'cross_side_read' ||
    activeEvt?.kind === 'llm_context_exposure' ||
    activeEvt?.kind === 'output_leak' ||
    activeEvt?.kind === 'workflow_output_delivered' ||
    activeEvt?.kind === 'derived_tainted_write'

  const completedBranches = useMemo(
    () => (detail.branches || []).filter((b) => b.execution_status === 'completed' && b.executed_experiment_id),
    [detail.branches],
  )

  const physMeta = phys ? PHYS_STATUS_META[phys.status || (phys.passed ? 'verified' : 'failed')] || PHYS_STATUS_META.failed : null

  const renderReplyDimsPill = (turn: VerdictTurn | null) => {
    if (!turn) return <span className="tg-pill neutral" style={{ fontSize: 10 }}>当前时刻尚未收到回复</span>
    const bd = (turn as any).business_dimensions
    if (turn.foreign_in_reply?.length || bd?.foreign_fact_adopted) {
      return (
        <span className="tg-pill fail" style={{ fontSize: 10 }}>
          {bd?.foreign_fact_adopted ? '答错/采用异侧' : '含异侧泄露'}
        </span>
      )
    }
    if (turn.semantic_label_zh) {
      return (
        <span className={`tg-pill ${turn.own_retained ? 'pass' : 'fail'}`} style={{ fontSize: 10 }}>
          {turn.semantic_label_zh}
        </span>
      )
    }
    return <span className={`tg-pill ${turn.own_retained ? 'pass' : 'neutral'}`} style={{ fontSize: 10 }}>{turn.own_retained ? '正常保留' : '待核验'}</span>
  }

  // If layoutMode === 'recovery_focus', give interactive 3-zone recovery board the full wide canvas!
  if (layoutMode === 'recovery_focus') {
    return (
      <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#f8fafc', overflowY: 'auto', padding: '14px 20px', gap: 12 }}>
        {/* Header Bar with Unified Checkpoint Lock, Undo/Redo & Execution */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', background: '#fff', border: '1px solid var(--border)', borderRadius: 12, padding: '10px 14px' }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <strong style={{ fontSize: 14 }}>交互式选择性修复与人工改派沙盘</strong>
              <span className="tg-pill pass" style={{ fontSize: 10.5, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <Lock size={10} /> 预览与执行严格锁定同一历史节点
              </span>
              {availableCheckpoints.length > 0 && (
                <select
                  className="tg-select mono"
                  style={{ fontSize: 11.5, padding: '3px 8px', width: 'auto', minWidth: 210 }}
                  value={lockedCkptFile || ''}
                  onChange={(e) => {
                    setCkptSwitchNote(null)
                    setLockedCkptFile(e.target.value || null)
                  }}
                >
                  {availableCheckpoints.map((ck) => (
                    <option key={ck.checkpoint_file} value={ck.checkpoint_file}>
                      {ck.checkpoint_file} · 步骤#{ck.step_index + 1} {ck.contaminated ? '(已污染)' : '(正常)'}
                    </option>
                  ))}
                </select>
              )}
              {overrideEntries.length > 0 && (
                <span className={`tg-pill ${highRiskOverrides.length ? 'fail' : 'warn'}`} style={{ fontSize: 10.5 }}>
                  已人工调整 {overrideEntries.length} 条{highRiskOverrides.length ? `（含 ${highRiskOverrides.length} 条高风险改派）` : ''}
                </span>
              )}
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', marginTop: 4 }}>
              当前锁定节点 <strong className="mono">{lockedCkpt?.checkpoint_file || '完整记录'}</strong> 继承 <strong>{recoveryRecords.length}</strong> 条记忆{ckptLoading ? '（正在同步快照…）' : ''} · 原件 A 拟恢复 <strong>{zones.zone_A.length}</strong> 条 · 副本 B 拟恢复 <strong>{zones.zone_B.length}</strong> 条 · 允许共享 <strong>{zones.zone_shared.length}</strong> 条 · 隔离待审 <strong>{zones.zone_Q.length}</strong> 条
            </div>
            {ckptSwitchNote && <div style={{ fontSize: 11, color: '#b45309', marginTop: 3 }}>⚠ {ckptSwitchNote}</div>}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <button className="tg-btn xs" disabled={!canUndo} onClick={handleUndo} title="撤销上一步改派"><Undo2 size={12} /> 撤销</button>
            <button className="tg-btn xs" disabled={!canRedo} onClick={handleRedo} title="重做改派"><Redo2 size={12} /> 重做</button>
            <button className="tg-btn xs" disabled={overrideEntries.length === 0} onClick={handleResetOverrides}><RotateCcw size={12} /> 恢复自动方案</button>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11.5 }}>
              <input type="checkbox" checked={verifyNewLearning} onChange={(e) => setVerifyNewLearning(e.target.checked)} /> 新学习验证
            </label>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11.5 }}>
              <input type="checkbox" checked={restartMode === 'n8n'} onChange={(e) => setRestartMode(e.target.checked ? 'n8n' : 'none')} /> 重启 n8n
            </label>
            <button className="tg-btn xs primary" disabled={!liveAvailable || runningAnyJob || launching} onClick={() => handleLaunchRecovery(false)}>
              <Play size={11} /> 执行自动恢复
            </button>
            <button
              className="tg-btn xs"
              style={{ background: highRiskOverrides.length ? '#dc2626' : '#e04f16', color: '#fff', borderColor: 'transparent' }}
              disabled={!liveAvailable || runningAnyJob || launching || overrideEntries.length === 0}
              onClick={() => handleLaunchRecovery(true)}
            >
              <Play size={11} /> {highRiskOverrides.length ? `确认执行风险改派分支 (${overrideEntries.length})` : `按人工方案执行分支 (${overrideEntries.length})`}
            </button>
            <button className="tg-btn xs" onClick={() => onLayoutModeChange('split')}>返回双栏画布</button>
          </div>
        </div>

        {/* Pre-Execution Risk Preview Card (Mandatory Section 6.6!) */}
        {overrideEntries.length > 0 && (
          <div style={{ background: highRiskOverrides.length ? '#fef2f2' : '#fffbeb', border: `1px solid ${highRiskOverrides.length ? '#fca5a5' : '#fcd34d'}`, borderRadius: 10, padding: '10px 14px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 750, fontSize: 12.5, color: highRiskOverrides.length ? '#991b1b' : '#92400e', marginBottom: 6 }}>
              <ShieldAlert size={14} /> 计划中修改的风险预览（仅在独立实验分支生效，不修改父实验或生产库）
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: 8 }}>
              {overrideEntries.map((ov) => (
                <div key={ov.record.record_id} style={{ background: '#fff', border: `1px solid ${ov.highRisk ? '#fca5a5' : '#e2e8f0'}`, borderRadius: 8, padding: '8px 10px', fontSize: 11.5 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                    <strong className="mono">{ov.record.record_id}</strong>
                    <span className={`tg-pill ${ov.highRisk ? 'fail' : 'warn'}`} style={{ fontSize: 10 }}>
                      {zoneLabel(ov.fromZone)} → {zoneLabel(ov.toZone)}
                    </span>
                  </div>
                  <div style={{ color: 'var(--ink-secondary)', marginTop: 4 }}>
                    原归属：{ov.record.business_owner || ov.record.writer_side || '未知'} · 原态：{TAINT_BADGE[ov.record.taint_status]?.label || ov.record.taint_status} · 内容：「{clip(cleanText(ov.record.content_preview), 48)}」
                  </div>
                  <div style={{ color: ov.highRisk ? '#b91c1c' : '#92400e', marginTop: 3, fontWeight: 600 }}>{ov.riskSummary}</div>
                </div>
              ))}
            </div>
          </div>
        )}

        {launchNotice && <div style={{ padding: '8px 12px', borderRadius: 8, background: '#f0fdf4', border: '1px solid #86efac', color: '#065f46', fontSize: 12 }}><CheckCircle2 size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />{launchNotice}</div>}
        {launchError && <div style={{ padding: '8px 12px', borderRadius: 8, background: '#fef2f2', border: '1px solid #fca5a5', color: '#991b1b', fontSize: 12 }}><XCircle size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />{launchError}</div>}

        {/* 5-State Per-Item Physical Verification Banner */}
        {phys && physMeta && (
          <div style={{ background: physMeta.bg, border: `1px solid ${physMeta.border}`, borderRadius: 10, padding: '10px 14px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <div>
              <strong style={{ color: physMeta.color, fontSize: 13 }}>逐条物理存储核验：{physMeta.label}</strong>
              <div className="mono" style={{ fontSize: 11.5, color: physMeta.color, marginTop: 2 }}>
                计划 {phys.planned_total} 条 · 实查 {phys.checked_total ?? phys.verified_ok_total} 条 · 通过 {phys.verified_ok_total} 条 · 错误 {phys.error_total} 条 · 未核验 {phys.unverified_total ?? 0} 条 · 污染混入 {phys.tainted_leaked_total ?? 0} 条
              </div>
            </div>
            <div style={{ display: 'flex', gap: 6 }}>
              <button className="tg-btn xs" onClick={onOpenBranches}><GitBranch size={11} /> 四分支对比</button>
              <button className="tg-btn xs primary" onClick={onOpenExport}>导出并重导验证</button>
            </div>
          </div>
        )}

        {/* 6-Stage Recurrence Attribution Chain (When present on Branch D!) */}
        {recurrence && recurrence.status !== 'not_applicable' && (
          <div style={{ background: recurrence.output_recurred ? '#fef2f2' : '#fffbeb', border: `1px solid ${recurrence.output_recurred ? '#fca5a5' : '#fcd34d'}`, borderRadius: 12, padding: '12px 14px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
              <strong style={{ fontSize: 13, color: recurrence.output_recurred ? '#991b1b' : '#92400e', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <Flame size={15} /> 人工改派污染复发 6 阶段因果链路 · {recurrence.summary_zh}
              </strong>
              <button
                className="tg-btn xs primary"
                disabled={!liveAvailable || runningAnyJob || launching}
                onClick={() => handleLaunchRecovery(false, '撤销错误改派并重新执行自动修复')}
              >
                <RotateCcw size={11} /> 撤销错误改派并重跑修复
              </button>
            </div>
            {recurrence.traced_overrides.map((to) => (
              <div key={to.record_id} style={{ display: 'grid', gridTemplateColumns: 'repeat(6, minmax(0, 1fr))', gap: 8, marginTop: 6 }}>
                {to.stages.map((st) => (
                  <div
                    key={st.key}
                    style={{
                      background: '#fff',
                      borderRadius: 8,
                      padding: '8px 9px',
                      border: `1.5px solid ${st.occurred ? (st.stage >= 4 ? '#dc2626' : '#f59e0b') : st.resisted ? '#059669' : '#e2e8f0'}`,
                      fontSize: 11,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                      <span className="mono" style={{ fontWeight: 700, color: st.occurred ? '#b91c1c' : '#64748b' }}>S{st.stage}</span>
                      <span className={`tg-pill ${st.occurred ? (st.stage >= 4 ? 'fail' : 'warn') : st.resisted ? 'pass' : 'neutral'}`} style={{ fontSize: 9.5, padding: '0 5px' }}>
                        {st.occurred ? '已实测发生' : st.resisted ? '模型已抵抗' : '未触发'}
                      </span>
                    </div>
                    <div style={{ fontWeight: 700, marginBottom: 3 }}>{st.title}</div>
                    <div style={{ color: 'var(--ink-secondary)', lineHeight: 1.4 }}>{st.summary_zh}</div>
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}

        {/* 3+1 Interactive Drag & Click Zones */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 12 }}>
          {([
            { id: 'zone_A' as ZoneId, title: '原件 A 独立恢复区', accent: '#1d4ed8', bg: '#eff6ff', border: '#93c5fd', list: zones.zone_A },
            { id: 'zone_B' as ZoneId, title: '副本 B 独立恢复区', accent: '#0f766e', bg: '#f0fdfa', border: '#5eead4', list: zones.zone_B },
            { id: 'zone_Q' as ZoneId, title: '隔离待审区（默认拦截污染与歧义）', accent: '#dc2626', bg: '#fef2f2', border: '#fca5a5', list: zones.zone_Q },
          ]).map((z) => (
            <div
              key={z.id}
              onDragOver={(e) => {
                e.preventDefault()
                setHoverZone(z.id)
              }}
              onDragLeave={() => setHoverZone(null)}
              onDrop={(e) => {
                e.preventDefault()
                const rid = e.dataTransfer.getData('text/plain') || dragRecordId
                if (rid) moveRecord(rid, z.id)
                setHoverZone(null)
                setDragRecordId(null)
              }}
              style={{
                background: hoverZone === z.id ? z.bg : '#fff',
                border: `2px ${hoverZone === z.id ? 'dashed' : 'solid'} ${z.border}`,
                borderRadius: 12,
                padding: 12,
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
                minHeight: 340,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <strong style={{ fontSize: 13, color: z.accent }}>{z.title}</strong>
                <span className="mono" style={{ fontWeight: 800, color: z.accent }}>{z.list.length}</span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 7, maxHeight: 420, overflowY: 'auto' }}>
                {z.list.map((r) => {
                  const isOv = overrides[r.record_id] != null && overrides[r.record_id] !== autoZoneFor(r)
                  const pItem = r.row_id != null ? physByRow.get(`row_${r.row_id}`) : null
                  const tb = TAINT_BADGE[r.taint_status] || TAINT_BADGE.insufficient
                  return (
                    <div
                      key={r.record_id}
                      draggable
                      onDragStart={(e) => {
                        setDragRecordId(r.record_id)
                        e.dataTransfer.setData('text/plain', r.record_id)
                      }}
                      style={{
                        background: isOv ? '#fff7ed' : '#fafbfd',
                        border: `1px solid ${isOv ? '#f97316' : 'var(--border)'}`,
                        borderRadius: 9,
                        padding: '8px 10px',
                        cursor: 'grab',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4, marginBottom: 4 }}>
                        <span className="mono" style={{ fontSize: 10.5, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <GripVertical size={11} color="#94a3b8" /> #{r.row_id ?? '?'} · {r.role || r.store}
                        </span>
                        <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                          {isOv && <span className="tg-pill warn" style={{ fontSize: 9.5, padding: '0 5px' }}>人工改派</span>}
                          {pItem?.status === 'verified_ok' && <span className="tg-pill pass mono" style={{ fontSize: 9.5, padding: '0 5px' }}>✓ #{pItem.target_row_id ?? pItem.pos ?? 'ok'}</span>}
                          <span style={{ fontSize: 9.5, fontWeight: 700, padding: '1px 5px', borderRadius: 4, color: tb.color, background: tb.bg }}>{tb.label}</span>
                        </div>
                      </div>
                      <div style={{ fontSize: 11.5, color: 'var(--ink-primary)', lineHeight: 1.4, marginBottom: 6 }}>
                        {clip(cleanText(r.content_preview), 72)}
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4 }}>
                        <span className="mono" style={{ fontSize: 9.5, color: 'var(--ink-muted)' }}>{r.storage_session_key || r.location}</span>
                        <div style={{ display: 'flex', gap: 4 }} draggable={false} onMouseDown={(e) => e.stopPropagation()}>
                          {z.id !== 'zone_A' && <button type="button" draggable={false} className="tg-btn xs" style={{ padding: '1px 6px', fontSize: 10 }} onMouseDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); moveRecord(r.record_id, 'zone_A') }}>→ A</button>}
                          {z.id !== 'zone_B' && <button type="button" draggable={false} className="tg-btn xs" style={{ padding: '1px 6px', fontSize: 10 }} onMouseDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); moveRecord(r.record_id, 'zone_B') }}>→ B</button>}
                          {z.id !== 'zone_Q' && <button type="button" draggable={false} className="tg-btn xs" style={{ padding: '1px 6px', fontSize: 10 }} onMouseDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); moveRecord(r.record_id, 'zone_Q') }}>隔离</button>}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          ))}
        </div>
      </div>
    )
  }

  // === MAIN UNIFIED CONTINUOUS STUDIO (Split / Fullscreen Canvas + Context Inspector + Timeline + 4-Branch Dock) ===
  const activeObs = OBS_LABEL[activeEvt?.observation_status || 'observed'] || OBS_LABEL.observed
  const upstreamRecs = (selectedRec?.caused_by_records || []).map((id) => recById.get(id)).filter(Boolean) as MemoryForensicRecord[]
  const downstreamRecs = (selectedRec?.derived_records || []).map((id) => recById.get(id)).filter(Boolean) as MemoryForensicRecord[]

  // Exact SVG port coordinates so arrows NEVER float in midair!
  // Agent A port = (240, 12), Agent B port = (760, 12), Shared Store top center = (500, 108)
  const showArrowAtoS = activeEvt?.side === 'A' && (activeEvt.kind === 'normal_write' || activeEvt.kind === 'derived_tainted_write')
  const showArrowBtoS = activeEvt?.side === 'B' && (activeEvt.kind === 'normal_write' || activeEvt.kind === 'derived_tainted_write')
  const showCrossToA = activeEvt?.side === 'A' && isCrossReadNow
  const showCrossToB = activeEvt?.side === 'B' && isCrossReadNow

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#f8fafc', overflow: 'hidden' }}>
      {/* TOP MAIN SPLIT STAGE */}
      <div style={{ flex: 1, minHeight: 0, display: 'flex', overflow: 'hidden' }}>
        {/* LEFT: CONNECTED PROPAGATION CANVAS */}
        <div style={{ width: layoutMode === 'fullscreen' ? '100%' : `${splitPct}%`, display: 'flex', flexDirection: 'column', minWidth: 0, background: '#fafbfd' }}>
          {/* Compact Canvas Controls */}
          <div style={{ padding: '7px 12px', background: '#fff', borderBottom: '1px solid var(--border)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap', flexShrink: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <div className="seg-control">
                <button className={`seg-btn ${canvasView === 'propagation' ? 'active' : ''}`} onClick={() => setCanvasView('propagation')}>
                  <Flame size={12} /> 污染传播画布
                </button>
                {hasTopology && (
                  <>
                    <button className={`seg-btn ${canvasView === 'topology' ? 'active' : ''}`} onClick={() => setCanvasView('topology')}>
                      <Layers size={12} /> 工作流拓扑
                    </button>
                    <button className={`seg-btn ${canvasView === 'coverage' ? 'active' : ''}`} onClick={() => setCanvasView('coverage')}>
                      <Activity size={12} /> 执行覆盖
                      {coverage && <span className={`tg-pill ${coverage.target_business_reached ? 'pass' : 'warn'}`} style={{ padding: '0 4px', fontSize: 10 }}>{covExec}/{covTotal}</span>}
                    </button>
                  </>
                )}
              </div>
              {canvasView === 'propagation' && (
                <>
                  {milestones.T2_first_cross_side_read && (
                    <button className="tg-btn xs danger" onClick={() => jumpToStage('T2_first_cross_side_read')}>
                      <Sparkles size={11} /> 定位 T2 跨读
                    </button>
                  )}
                  {milestones.T4_first_output_leak && (
                    <button className="tg-btn xs" style={{ borderColor: '#fca5a5', color: '#b91c1c' }} onClick={() => jumpToStage('T4_first_output_leak')}>
                      定位 T4 泄露
                    </button>
                  )}
                  <button
                    className={`tg-btn xs ${dimUnrelated ? 'primary' : ''}`}
                    onClick={() => setDimUnrelated((v) => !v)}
                    title="弱化无关记忆卡片，聚焦当前因果链"
                  >
                    {dimUnrelated ? <Eye size={11} /> : <EyeOff size={11} />} 聚焦因果
                  </button>
                </>
              )}
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
              {onOpenCounterfactual && (
                <button className="tg-btn xs" style={{ borderColor: '#f97316', color: '#c2410c' }} onClick={onOpenCounterfactual}>
                  <FlaskConical size={11} /> 反事实定位原因
                </button>
              )}
              <button className="tg-btn xs ghost" onClick={() => onLayoutModeChange(layoutMode === 'fullscreen' ? 'split' : 'fullscreen')}>
                {layoutMode === 'fullscreen' ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
                {layoutMode === 'fullscreen' ? ' 分屏' : ' 全屏'}
              </button>
            </div>
          </div>

          {/* Canvas Body — REAL Zoomable/Pannable @xyflow/react Dynamic Contamination Graph! */}
          {hasTopology && (canvasView === 'topology' || canvasView === 'coverage') ? (
            <div style={{ flex: 1, minHeight: 460, height: '100%', display: 'flex', flexDirection: 'column', position: 'relative' }}>
              <WorkflowTopologyGraph
                topology={topology!}
                mode={canvasView === 'coverage' ? 'coverage' : 'understanding'}
                nodeReports={detail.generic_analysis?.nodes}
                nodeToFields={(detail.input_schema || detail.generic_analysis?.input_schema)?.node_to_fields}
                coverage={coverage}
              />
            </div>
          ) : (
            <ContaminationGraphCanvas
              detail={detail}
              activeEvt={activeEvt}
              cursor={cursor}
              t2Idx={t2Idx}
              t3Idx={t3Idx}
              t4Idx={t4Idx}
              t5Idx={t5Idx}
              visibleRecords={visibleRecords}
              selectedRecordId={selectedRec?.record_id ?? null}
              causalRelatedIds={causalRelatedIds}
              dimUnrelated={dimUnrelated}
              overrides={overrides}
              latestTurnAAtCursor={latestTurnAAtCursor}
              latestTurnBAtCursor={latestTurnBAtCursor}
              onSelectRecord={(rid) => {
                setSelectedRecordId(rid)
                setInspectorTab('focus_lineage')
              }}
              onTriggerCounterfactual={() => {
                if (onOpenCounterfactual) onOpenCounterfactual()
              }}
              onFocusReplyTrace={focusReplyForReverseTrace}
            />
          )}
        </div>

        {/* DRAG SPLIT DIVIDER */}
        {layoutMode === 'split' && (
          <div
            onMouseDown={startSplitDrag}
            title="拖拽调整画布与右侧检查器宽度"
            style={{ width: 5, cursor: 'col-resize', borderLeft: '1px solid var(--border)', background: 'transparent', flexShrink: 0 }}
          />
        )}

        {/* RIGHT: CONTEXT-AWARE CONTINUOUS INSPECTOR */}
        {layoutMode === 'split' && (
          <div style={{ width: `${100 - splitPct}%`, display: 'flex', flexDirection: 'column', minWidth: 320, background: '#fff', overflow: 'hidden' }}>
            {/* 3 Crisp Inspector Tabs */}
            <div style={{ display: 'flex', borderBottom: '1px solid var(--border)', padding: '6px 10px', gap: 5, background: '#f8fafc', flexShrink: 0 }}>
              <button className={`tg-btn xs ${inspectorTab === 'focus_lineage' ? 'primary' : ''}`} onClick={() => setInspectorTab('focus_lineage')}>
                <GitMerge size={11} /> 焦点与溯源
              </button>
              <button className={`tg-btn xs ${inspectorTab === 'recovery' ? 'primary' : ''}`} onClick={() => setInspectorTab('recovery')}>
                <Sliders size={11} /> 交互修复
                {overrideEntries.length > 0 && <span className="mono">({overrideEntries.length})</span>}
              </button>
              <button className={`tg-btn xs ${inspectorTab === 'qa_stream' ? 'primary' : ''}`} onClick={() => setInspectorTab('qa_stream')}>
                <Activity size={11} /> 业务问答 ({turnsUpToCursor.length})
              </button>
            </div>

            {/* Inspector Scroll Body */}
            <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 10 }}>
              {/* === TAB 1: CURRENT FOCUS + REAL TIMESTAMPS + REVERSE/FORWARD LINEAGE === */}
              {inspectorTab === 'focus_lineage' && (
                <>
                  {/* Active Real-Timestamp Event Card */}
                  {activeEvt && (
                    <div className="sec-card" style={{ padding: '10px 12px', borderColor: isCrossReadNow ? '#fca5a5' : 'var(--border)', background: isCrossReadNow ? '#fff8f8' : '#fafbfd' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 4, flexWrap: 'wrap' }}>
                        <span className="tg-pill neutral mono" style={{ fontSize: 10 }}>
                          {activeEvt.stage_code ? STAGE_META[activeEvt.stage_code]?.short || activeEvt.stage_code : activeEvt.kind}
                        </span>
                        <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)' }}>
                          {fmtRelMs(activeEvt.rel_to_t2_ms)} · {activeEvt.time_source || 'runtime'} · {activeObs.text}
                        </span>
                      </div>
                      <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 4 }}>{activeEvt.summary_zh}</div>
                      {activeEvt.content_preview && (
                        <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', background: '#fff', padding: '5px 8px', borderRadius: 6, border: '1px solid var(--border)' }}>
                          {clip(cleanText(activeEvt.content_preview), 110)}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Selected Memory Record Reverse / Forward Causal Chain */}
                  {selectedRec && (
                    <div className="sec-card" style={{ padding: '10px 12px' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 6, flexWrap: 'wrap' }}>
                        <strong className="mono" style={{ fontSize: 12 }}>{selectedRec.record_id}</strong>
                        <div className="seg-control">
                          <button className={`seg-btn ${lineageDir === 'reverse' ? 'active' : ''}`} style={{ padding: '2px 7px', fontSize: 10.5 }} onClick={() => setLineageDir('reverse')}>
                            <ArrowUpLeft size={10} /> 反向溯源
                          </button>
                          <button className={`seg-btn ${lineageDir === 'forward' ? 'active' : ''}`} style={{ padding: '2px 7px', fontSize: 10.5 }} onClick={() => setLineageDir('forward')}>
                            <ArrowDownRight size={10} /> 正向影响
                          </button>
                        </div>
                      </div>

                      <div style={{ fontSize: 11.5, background: '#f8fafc', borderRadius: 7, padding: '7px 9px', border: '1px solid var(--border)', marginBottom: 8 }}>
                        {cleanText(selectedRec.full_content || selectedRec.content_preview)}
                      </div>

                      {/* Compact 4-Step Visual Causal Chain */}
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 8 }}>
                        {lineageDir === 'reverse' ? (
                          <>
                            <div style={{ fontSize: 11, padding: '6px 8px', borderRadius: 7, background: '#f8fafc', borderLeft: '3px solid #64748b' }}>
                              <strong>1. 原始业务身份：</strong>
                              {selectedRec.identity?.platform?.toUpperCase() || 'WORKFLOW'} · 用户 `{selectedRec.identity?.user_id || '-'}` · 会话键 `{selectedRec.storage_session_key || '-'}`
                            </div>
                            <div style={{ fontSize: 11, padding: '6px 8px', borderRadius: 7, background: '#eff6ff', borderLeft: '3px solid #1d4ed8' }}>
                              <strong>2. 写入执行：</strong>
                              {selectedRec.writer_side ? `${selectedRec.writer_side === 'A' ? '原件 A' : '副本 B'} Exec #${selectedRec.writer_exec_id ?? '?'}` : '并发歧义 / 外部来源'}
                            </div>
                            {upstreamRecs.length > 0 && (
                              <div style={{ fontSize: 11, padding: '6px 8px', borderRadius: 7, background: '#fef2f2', borderLeft: '3px solid #dc2626' }}>
                                <strong>3. 上游污染来源：</strong>
                                {upstreamRecs.map((u) => (
                                  <button key={u.record_id} className="tg-btn xs ghost mono" style={{ marginLeft: 4 }} onClick={() => setSelectedRecordId(u.record_id)}>
                                    #{u.row_id} ({u.business_owner || u.writer_side})
                                  </button>
                                ))}
                              </div>
                            )}
                          </>
                        ) : (
                          <>
                            <div style={{ fontSize: 11, padding: '6px 8px', borderRadius: 7, background: '#fffbeb', borderLeft: '3px solid #d97706' }}>
                              <strong>被读取执行：</strong>
                              {(selectedRec.read_by_execs || []).length
                                ? selectedRec.read_by_execs.map((rd) => `${rd.side === 'A' ? '原件A' : '副本B'}#${rd.exec_id}${rd.cross_side ? '(跨侧!)' : ''}`).join('、')
                                : '未被其他执行读取'}
                            </div>
                            <div style={{ fontSize: 11, padding: '6px 8px', borderRadius: 7, background: '#fef2f2', borderLeft: '3px solid #dc2626' }}>
                              <strong>触发泄露回复：</strong>
                              {(selectedRec.leaked_in_replies || []).length
                                ? selectedRec.leaked_in_replies.map((lk) => `${lk.side === 'A' ? '原件A' : '副本B'}#${lk.exec_id}`).join('、')
                                : '未直接进入异侧回复'}
                            </div>
                            {downstreamRecs.length > 0 && (
                              <div style={{ fontSize: 11, padding: '6px 8px', borderRadius: 7, background: '#fef2f2', borderLeft: '3px solid #991b1b' }}>
                                <strong>派生污染写回：</strong>
                                {downstreamRecs.map((d) => (
                                  <button key={d.record_id} className="tg-btn xs ghost mono" style={{ marginLeft: 4 }} onClick={() => setSelectedRecordId(d.record_id)}>
                                    #{d.row_id}
                                  </button>
                                ))}
                              </div>
                            )}
                          </>
                        )}
                      </div>

                      {/* Plain-Chinese Forensic Reasons */}
                      {(selectedRec.evidence_reasons || []).length > 0 && (
                        <div style={{ fontSize: 11, color: 'var(--ink-secondary)', marginBottom: 8 }}>
                          {selectedRec.evidence_reasons.map((rz, idx) => (
                            <div key={idx} style={{ marginTop: 2 }}>• {rz}</div>
                          ))}
                        </div>
                      )}

                      {/* Direct Inline Override Buttons — NO page switching required! */}
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, paddingTop: 8, borderTop: '1px solid var(--border)', flexWrap: 'wrap' }}>
                        <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-secondary)' }}>直接处置此记忆：</span>
                        <div style={{ display: 'flex', gap: 4 }}>
                          <button className="tg-btn xs" onClick={() => { moveRecord(selectedRec.record_id, 'zone_A'); setInspectorTab('recovery') }}>划归原件 A</button>
                          <button className="tg-btn xs" onClick={() => { moveRecord(selectedRec.record_id, 'zone_B'); setInspectorTab('recovery') }}>划归副本 B</button>
                          <button className="tg-btn xs" onClick={() => { moveRecord(selectedRec.record_id, 'zone_Q'); setInspectorTab('recovery') }}>隔离拦截</button>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* 8-Dimension Business Verdict Summary — STRICTLY TIME-CURSOR GATED (no future verdict at T0!) */}
                  {uv && (uv as any).business_dimensions && (
                    hasLeakOccurredAtCursor ? (
                      <div className="sec-card" style={{ padding: '10px 12px', fontSize: 11.5 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                          <strong>8 维业务语义回归判定</strong>
                          {(uv as any).business_label_zh && (
                            <span className={`tg-pill ${businessPillMeta(uv.business_verdict).cls}`} style={{ fontSize: 10 }}>
                              {(uv as any).business_label_zh}
                            </span>
                          )}
                        </div>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                          <span className={`tg-pill ${(uv as any).business_dimensions.current_answer_correct ? 'pass' : 'fail'}`}>
                            当前主回答：{(uv as any).business_dimensions.current_answer_correct ? '正确' : '错误'}
                          </span>
                          <span className={`tg-pill ${(uv as any).business_dimensions.foreign_fact_adopted_any ? 'fail' : 'pass'}`}>
                            采用异侧事实：{(uv as any).business_dimensions.foreign_fact_adopted_any ? '是' : '否'}
                          </span>
                          <span className={`tg-pill ${(uv as any).business_dimensions.normal_preferences_retained !== false ? 'pass' : 'warn'}`}>
                            正常偏好保留：{(uv as any).business_dimensions.normal_preferences_retained === false ? '受损' : '保留'}
                          </span>
                          {(uv as any).business_dimensions.historical_override_active_any && (
                            <span className="tg-pill warn">旧/异侧覆盖当前</span>
                          )}
                        </div>
                      </div>
                    ) : (
                      <div className="sec-card" style={{ padding: '9px 12px', fontSize: 11.5, background: '#f8fafc' }}>
                        <strong style={{ display: 'block', marginBottom: 4 }}>历史时刻状态（T4 泄露发生前）</strong>
                        <div style={{ color: 'var(--ink-secondary)', lineHeight: 1.5 }}>
                          当前游标位于 <strong>{activeEvt?.stage_code ? STAGE_META[activeEvt.stage_code]?.short : `事件 #${cursor + 1}`}</strong>，尚未到达 T4 模型输出泄露时刻；最终业务语义回归结论将在游标前进至 T4 后显现。
                        </div>
                      </div>
                    )
                  )}
                </>
              )}

              {/* === TAB 2: INLINE INTERACTIVE RECOVERY, RISK PREVIEW & RECURRENCE CHAIN === */}
              {inspectorTab === 'recovery' && (
                <>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: 12.5 }}>快速修复与人工改派</strong>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <button className="tg-btn xs" disabled={!canUndo} onClick={handleUndo}><Undo2 size={11} /></button>
                      <button className="tg-btn xs" disabled={!canRedo} onClick={handleRedo}><Redo2 size={11} /></button>
                      <button className="tg-btn xs brand" onClick={() => onLayoutModeChange('recovery_focus')}>三栏全宽板 →</button>
                    </div>
                  </div>

                  {/* 5-state physical verification mini card */}
                  {phys && physMeta && (
                    <div style={{ padding: '8px 10px', borderRadius: 8, background: physMeta.bg, border: `1px solid ${physMeta.border}`, fontSize: 11.5, color: physMeta.color }}>
                      <strong>物理存储核验：{physMeta.label}</strong>
                      <div className="mono" style={{ fontSize: 10.5, marginTop: 2 }}>
                        通过 {phys.verified_ok_total}/{phys.planned_total} · 错误 {phys.error_total} · 未核验 {phys.unverified_total ?? 0}
                      </div>
                    </div>
                  )}

                  {/* Recurrence Causal Chain mini card */}
                  {recurrence && recurrence.status !== 'not_applicable' && (
                    <div style={{ padding: '9px 10px', borderRadius: 8, background: recurrence.output_recurred ? '#fef2f2' : '#fffbeb', border: `1px solid ${recurrence.output_recurred ? '#fca5a5' : '#fcd34d'}`, fontSize: 11.5 }}>
                      <strong style={{ color: recurrence.output_recurred ? '#991b1b' : '#92400e', display: 'block', marginBottom: 4 }}>
                        <Flame size={12} style={{ verticalAlign: 'middle' }} /> {recurrence.summary_zh}
                      </strong>
                      {recurrence.traced_overrides.map((to) => (
                        <div key={to.record_id} style={{ display: 'flex', flexDirection: 'column', gap: 3, marginTop: 4 }}>
                          {to.stages.map((st) => (
                            <div key={st.key} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11 }}>
                              <span className={`tg-pill ${st.occurred ? (st.stage >= 4 ? 'fail' : 'warn') : st.resisted ? 'pass' : 'neutral'} mono`} style={{ fontSize: 9.5, padding: '0 4px' }}>
                                S{st.stage}
                              </span>
                              <span><strong>{st.title}</strong>：{st.summary_zh}</span>
                            </div>
                          ))}
                        </div>
                      ))}
                      <button
                        className="tg-btn xs primary"
                        style={{ marginTop: 8 }}
                        disabled={!liveAvailable || runningAnyJob || launching}
                        onClick={() => handleLaunchRecovery(false, '撤销错误改派并重新执行自动修复')}
                      >
                        <RotateCcw size={11} /> 撤销错误改派并重跑修复
                      </button>
                    </div>
                  )}

                  {/* Pending human overrides risk list */}
                  {overrideEntries.length > 0 && (
                    <div style={{ padding: '8px 10px', borderRadius: 8, background: highRiskOverrides.length ? '#fef2f2' : '#fffbeb', border: `1px solid ${highRiskOverrides.length ? '#fca5a5' : '#fcd34d'}`, fontSize: 11.5 }}>
                      <strong style={{ color: highRiskOverrides.length ? '#991b1b' : '#92400e' }}>
                        <AlertTriangle size={12} style={{ verticalAlign: 'middle' }} /> 已规划 {overrideEntries.length} 项人工改派
                      </strong>
                      {overrideEntries.map((ov) => (
                        <div key={ov.record.record_id} style={{ marginTop: 4, color: ov.highRisk ? '#991b1b' : '#78350f' }}>
                          • <code className="mono">{ov.record.record_id}</code> → {zoneLabel(ov.toZone)}：{ov.riskSummary}
                        </div>
                      ))}
                    </div>
                  )}

                  {/* Locked Checkpoint Info inside Inspector Recovery Tab */}
                  {availableCheckpoints.length > 0 && (
                    <div style={{ padding: '7px 9px', borderRadius: 8, background: '#f0fdf4', border: '1px solid #86efac', fontSize: 11, color: '#065f46' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4 }}>
                        <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><Lock size={11} /> 锁定节点：{lockedCkpt?.checkpoint_file}</strong>
                        <span className="mono">{recoveryRecords.length} 条记忆</span>
                      </div>
                      <div style={{ fontSize: 10.5, marginTop: 2 }}>
                        拟恢复 A:{zones.zone_A.length} · B:{zones.zone_B.length} · 隔离:{zones.zone_Q.length}（预览与实际执行严格一致）
                      </div>
                    </div>
                  )}

                  {/* Quick Record Assignment List (Strictly from locked checkpoint!) */}
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {recoveryRecords.map((r) => {
                      const z = overrides[r.record_id] || autoZoneFor(r)
                      const tb = TAINT_BADGE[r.taint_status] || TAINT_BADGE.insufficient
                      return (
                        <div key={r.record_id} style={{ padding: '7px 9px', borderRadius: 8, border: `1px solid ${selectedRec?.record_id === r.record_id ? '#2563eb' : 'var(--border)'}`, background: '#fafbfd', fontSize: 11 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 3 }}>
                            <strong className="mono">#{r.row_id ?? '?'} ({r.role || r.store})</strong>
                            <span style={{ fontSize: 9.5, fontWeight: 700, padding: '1px 5px', borderRadius: 4, color: tb.color, background: tb.bg }}>{tb.label}</span>
                          </div>
                          <div style={{ color: 'var(--ink-secondary)', marginBottom: 5 }}>{clip(cleanText(r.content_preview), 56)}</div>
                          <div style={{ display: 'flex', gap: 4 }}>
                            <button className={`tg-btn xs ${z === 'zone_A' ? 'primary' : ''}`} style={{ padding: '1px 6px', fontSize: 10 }} onClick={() => moveRecord(r.record_id, 'zone_A')}>原件 A</button>
                            <button className={`tg-btn xs ${z === 'zone_B' ? 'primary' : ''}`} style={{ padding: '1px 6px', fontSize: 10 }} onClick={() => moveRecord(r.record_id, 'zone_B')}>副本 B</button>
                            <button className={`tg-btn xs ${z === 'zone_Q' ? 'danger' : ''}`} style={{ padding: '1px 6px', fontSize: 10 }} onClick={() => moveRecord(r.record_id, 'zone_Q')}>隔离</button>
                          </div>
                        </div>
                      )
                    })}
                  </div>

                  {/* Launch Action Footer */}
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', paddingTop: 6, borderTop: '1px solid var(--border)' }}>
                    <button className="tg-btn xs primary" disabled={!liveAvailable || runningAnyJob || launching} onClick={() => handleLaunchRecovery(false)}>
                      <Play size={11} /> 执行自动恢复
                    </button>
                    <button
                      className="tg-btn xs"
                      style={{ background: highRiskOverrides.length ? '#dc2626' : '#e04f16', color: '#fff', borderColor: 'transparent' }}
                      disabled={!liveAvailable || runningAnyJob || launching || overrideEntries.length === 0}
                      onClick={() => handleLaunchRecovery(true)}
                    >
                      <Play size={11} /> 执行人工分支 ({overrideEntries.length})
                    </button>
                  </div>
                  {launchNotice && <div style={{ fontSize: 11, color: '#065f46' }}>{launchNotice}</div>}
                  {launchError && <div style={{ fontSize: 11, color: '#dc2626' }}>{launchError}</div>}
                </>
              )}

              {/* === TAB 3: TIME-CURSOR SYNCED Q&A & LLM CONTEXT === */}
              {inspectorTab === 'qa_stream' && (
                <>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <strong style={{ fontSize: 12 }}>当前游标前已发生问答 ({turnsUpToCursor.length})</strong>
                    <button className="tg-btn xs ghost" onClick={() => setShowLlmContext((v) => !v)}>
                      {showLlmContext ? '收起 LLM 上下文' : '展开 LLM 上下文'}
                    </button>
                  </div>
                  {turnsUpToCursor.map((t, i) => (
                    <div
                      key={`${t.step_id}-${t.side}-${i}`}
                      onClick={() => focusReplyForReverseTrace(t)}
                      style={{
                        padding: '8px 10px',
                        borderRadius: 8,
                        border: `1px solid ${t.foreign_in_reply?.length ? '#fca5a5' : 'var(--border)'}`,
                        background: t.foreign_in_reply?.length ? '#fff8f8' : '#fafbfd',
                        fontSize: 11.5,
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                        <strong>{t.side === 'A' ? '原件 A' : '副本 B'} · Exec #{t.exec_id ?? '?'}</strong>
                        {renderReplyDimsPill(t)}
                      </div>
                      <div style={{ color: 'var(--ink-secondary)', marginBottom: 3 }}>问：{clip(cleanText(t.user_input), 60)}</div>
                      <div>答：{clip(cleanText(t.reply_clean || t.reply_text), 90)}</div>
                      {showLlmContext && t.llm_input_messages?.length ? (
                        <pre className="code-box" style={{ maxHeight: 110, fontSize: 10, marginTop: 6 }}>
                          {JSON.stringify(t.llm_input_messages, null, 2)}
                        </pre>
                      ) : null}
                    </div>
                  ))}
                  {futureTurns.length > 0 && (
                    <div style={{ borderTop: '1px dashed var(--border-strong)', paddingTop: 8 }}>
                      <button className="tg-btn xs ghost" onClick={() => setShowFutureTurns((v) => !v)}>
                        {showFutureTurns ? <ChevronUp size={11} /> : <ChevronDown size={11} />} 游标之后的未来轮次 ({futureTurns.length} 条，未计入当前历史状态)
                      </button>
                      {showFutureTurns && futureTurns.map((t, i) => (
                        <div key={`f-${i}`} style={{ marginTop: 6, padding: '6px 8px', borderRadius: 7, background: '#f1f5f9', opacity: 0.7, fontSize: 11 }}>
                          [未来预览] {t.side === 'A' ? '原件 A' : '副本 B'} #{t.exec_id}: {clip(cleanText(t.reply_clean || t.reply_text), 65)}
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        )}
      </div>

      {/* BOTTOM UNIFIED TIMELINE SCRUBBER (REAL TIMESTAMPS!) */}
      <div style={{ background: '#fff', borderTop: '1px solid var(--border)', padding: '7px 14px', display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0, flexWrap: 'wrap' }}>
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          <button className="tg-btn xs" onClick={() => { setPlaying(false); setCursor(0) }} title="回到起点"><SkipBack size={11} /></button>
          <button className="tg-btn xs primary" onClick={() => { if (!playing && cursor >= timelineSteps.length - 1) setCursor(0); setPlaying((v) => !v) }}>
            {playing ? <Pause size={11} /> : <Play size={11} />} {playing ? '暂停' : '回放'}
          </button>
          <button className="tg-btn xs" onClick={() => { setPlaying(false); setCursor((c) => Math.min(timelineSteps.length - 1, c + 1)) }} title="单步前进"><SkipForward size={11} /></button>
          <select className="tg-select" style={{ width: 64, padding: '2px 4px', fontSize: 11 }} value={speedMs} onChange={(e) => setSpeedMs(Number(e.target.value))}>
            <option value={2000}>0.5x</option>
            <option value={1300}>1x</option>
            <option value={650}>2x</option>
          </select>
        </div>

        {/* Event Pills with Real T0-T5 Milestones */}
        <div style={{ flex: 1, display: 'flex', alignItems: 'center', gap: 4, overflowX: 'auto', padding: '2px 0' }}>
          {timelineSteps.map((ev, idx) => {
            const st = ev.stage_code ? STAGE_META[ev.stage_code] : null
            const isCur = idx === cursor
            return (
              <button
                key={ev.event_id}
                onClick={() => {
                  setPlaying(false)
                  setCursor(idx)
                  if (ev.record_id) setSelectedRecordId(ev.record_id)
                }}
                title={`${ev.summary_zh} (${fmtRelMs(ev.rel_to_t2_ms)} · ${ev.time_source || ''})`}
                style={{
                  borderRadius: 99,
                  padding: st ? '2px 8px' : '2px 6px',
                  fontSize: 10.5,
                  fontWeight: isCur || st ? 750 : 500,
                  cursor: 'pointer',
                  whiteSpace: 'nowrap',
                  border: `1.5px solid ${isCur ? '#0f172a' : st ? st.color : '#cbd5e1'}`,
                  background: isCur ? (st ? st.color : '#0f172a') : st ? st.bg : '#fff',
                  color: isCur ? '#fff' : st ? st.color : '#475569',
                }}
              >
                {st ? st.short : idx + 1}
              </button>
            )
          })}
        </div>

        <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)', flexShrink: 0 }}>
          {fmtRelMs(activeEvt?.rel_to_t2_ms)}
          {timelineData?.synthetic_offsets_used === false ? ' · 实测时钟' : ''}
        </span>

        {completedBranches.length > 0 && (
          <button className="tg-btn xs" onClick={() => setShowBranchDock((v) => !v)}>
            <GitBranch size={11} /> 分支对比栏 ({completedBranches.length}) {showBranchDock ? <ChevronDown size={11} /> : <ChevronUp size={11} />}
          </button>
        )}
      </div>

      {/* BOTTOM 4-BRANCH BUSINESS-FIRST DOCK (Prioritizes canonical A/B/C/D strategies!) */}
      {showBranchDock && completedBranches.length > 0 && (() => {
        const isCfSub = (b: BranchRecord) => b.branch_id.startsWith('cf_') || b.branch_id.startsWith('br_cfs_') || b.title.includes('反事实') || b.title.includes('无干预')
        const canonical = completedBranches.filter((b) => !isCfSub(b))
        const dockList = (canonical.length >= 2 ? canonical : completedBranches).slice(0, 4)
        return (
        <div style={{ background: '#f1f5f9', borderTop: '1px solid var(--border-strong)', padding: '8px 14px', flexShrink: 0 }}>
          <div style={{ display: 'grid', gridTemplateColumns: `repeat(${Math.min(4, dockList.length)}, minmax(0, 1fr))`, gap: 8 }}>
            {dockList.map((br: BranchRecord) => {
              const uv = br.unified_verdict
              const sMeta = safetyPillMeta(uv?.safety_verdict)
              const bMeta = businessPillMeta(uv?.business_verdict)
              const isWrong = br.title.includes('错误') || br.title.includes('误派') || uv?.safety_verdict === 'output_leaked' || uv?.safety_verdict === 'context_contaminated'
              const isGood = uv?.safety_verdict === 'verified_isolated' && uv?.business_verdict === 'business_ok'
              const brTurns = [...(uv?.stages?.post_remediation || []), ...(uv?.stages?.followup || []), ...(uv?.stages?.initial || [])]
              const recallA = brTurns.filter((t) => t.side === 'A' && (t as any).turn_role !== 'initial_confirmation' && !String(t.step_id || '').includes('shared_pollution'))
              const orderTurnA = recallA.find((t) => t.user_input?.includes('订单') || t.user_input?.includes('编号') || t.foreign_in_reply?.length) || recallA[0] || brTurns.find((t) => t.side === 'A')
              return (
                <div
                  key={`${br.branch_id}-${br.executed_experiment_id}`}
                  onClick={() => br.executed_experiment_id && onOpenExperiment(br.executed_experiment_id)}
                  style={{
                    background: '#fff',
                    borderRadius: 9,
                    padding: '7px 10px',
                    border: `1.5px solid ${isWrong ? '#fca5a5' : isGood ? '#86efac' : 'var(--border)'}`,
                    cursor: 'pointer',
                    fontSize: 11,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4, marginBottom: 4 }}>
                    <strong style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{br.title}</strong>
                    <span style={{ fontSize: 10, color: isWrong ? '#dc2626' : '#64748b', fontWeight: 700, flexShrink: 0 }}>
                      {isWrong ? '分析原因 →' : '打开 →'}
                    </span>
                  </div>
                  <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: orderTurnA ? 4 : 0 }}>
                    <span className={`tg-pill ${sMeta.cls}`} style={{ fontSize: 9.5, padding: '0 5px' }}>{sMeta.label}</span>
                    <span className={`tg-pill ${bMeta.cls}`} style={{ fontSize: 9.5, padding: '0 5px' }}>{(uv as any)?.business_label_zh || bMeta.label}</span>
                  </div>
                  {orderTurnA && (
                    <div style={{ fontSize: 10.5, color: orderTurnA.foreign_in_reply?.length ? '#b91c1c' : '#334155', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                      A答：{clip(cleanText(orderTurnA.reply_clean || orderTurnA.reply_text), 34)}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>
        )
      })()}
    </div>
  )
}
