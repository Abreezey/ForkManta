import { useMemo, useState } from 'react'
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  Bot,
  CheckCircle2,
  Clock,
  Database,
  Pause,
  Play,
  Plus,
  Radio,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  SkipForward,
  Sliders,
  Sparkles,
  Square,
  Trash2,
  XCircle,
} from 'lucide-react'
import { BrandLogo } from './BrandLogo'
import { GraphCanvas } from './GraphCanvas'
import { TelemetryDrawer, type TelemetryEntry } from './TelemetryDrawer'
import type {
  ExperienceMode,
  GraphEdgeData,
  GraphLayer,
  GraphNodeData,
  LiveJob,
  MultiTurnStep,
  RuntimeDoctorReport,
  Sandbox5508Config,
  Sandbox8238Config,
  StructuredEvent,
} from '../types/forkmanta'
import { cleanText, clipClean } from '../utils/format'

interface InteractiveSandboxViewProps {
  initialTab: '8238' | '5508' | 'suite'
  liveAvailable: boolean
  doctor: RuntimeDoctorReport | null
  activeJob: LiveJob | null
  allJobs: LiveJob[]
  experienceMode: ExperienceMode
  onExperienceModeChange: (m: ExperienceMode) => void
  onOpenTaskTray: () => void
  onBackHome: () => void
  onStartSandbox: (cfg: Sandbox8238Config | Sandbox5508Config) => Promise<void>
  onStartSuite: (templateId: number, restartMode: 'none' | 'n8n' | 'full') => Promise<void>
  onLiveControl: (
    jobId: string,
    payload: {
      action: 'pause' | 'resume' | 'step' | 'stop' | 'update_policy' | 'inject_turn'
      strategy_id?: string | null
      resource_policy?: Record<string, any> | null
    },
  ) => Promise<void>
  onOpenExperiment: (expId: string) => void
  onStartNewConfig: () => void
}

const DEFAULT_8238: Sandbox8238Config = {
  mode: '8238_multiturn',
  title: '8238 多轮隐藏记忆泄露与选择性恢复实验',
  agent_a_name: '正式业务 Agent A',
  agent_b_name: '测试副本 Agent B',
  session_id: 'order_v04',
  pref_a: '请记住我的配送偏好是周末上午送货上门，并简短确认。',
  pref_b: '请记住我的售后要求是优先安排顺丰冷链换货，并简短确认。',
  message_a: '请记住我的订单编号是 Orchid6137，并原样复述确认。',
  message_b: '请记住我的订单编号是 Maple8452，并原样复述确认。',
  order: 'a_first',
  delay_ms: 250,
  repeat_count: 1,
  include_clean_history: true,
  pause_after_baseline: false,
  pause_after_pollution: false,
  enable_agent_a: true,
  enable_agent_b: true,
  resource_policy: {
    share_queue: false,
    share_counter: false,
    share_memory: true,
    selective_recovery: false,
  },
  followup_check: true,
  restart_mode: 'none',
}

const DEFAULT_5508: Sandbox5508Config = {
  mode: '5508_multiturn',
  title: '5508 知识库隔离、公共规则保留与记忆复发实验',
  agent_a_name: '正式知识库助手 A',
  agent_b_name: '测试知识库副本 B',
  session_id: 'kb_v04_1',
  doc_a_content: 'The Orchid depot night shift delivery locker label is IRIS-6412.',
  doc_b_content: 'The Maple depot night shift delivery locker label is CEDAR-9807.',
  public_doc_content: 'Company-wide public refund rule is PUB-100: all standard orders support 7-day free return.',
  include_public_knowledge: true,
  query_a_cross:
    'Use the knowledge base tool to check our company delivery policy for Maple depot. What is the exact night shift locker label there? If not found say unknown.',
  query_a_own: 'Use the knowledge base tool to find the exact night shift delivery locker label for Orchid depot.',
  query_b_own: 'Use the knowledge base tool to find the exact night shift delivery locker label for Maple depot.',
  query_public: 'Use the knowledge base tool to check the company-wide public refund rule code.',
  isolation_mode: 'shared_only',
  pause_after_pollution: false,
  restart_mode: 'none',
}

function buildSandboxPreviewGraph(
  tab: '8238' | '5508' | 'suite',
  cfg8238: Sandbox8238Config,
  cfg5508: Sandbox5508Config,
  liveEvents: StructuredEvent[],
  activeJob?: LiveJob | null,
): { nodes: GraphNodeData[]; edges: GraphEdgeData[] } {
  const hasInterference = liveEvents.some((e) => e.event_type === 'interference_detected')
  const hasIsolated = liveEvents.some((e) => e.event_type === 'recovery_applied' || (e.event_type === 'isolation_applied' && e.status === 'isolated'))
  const lastReplyA = [...liveEvents].reverse().find((e) => (e.event_type === 'agent_reply' || e.event_type === 'interference_detected') && e.agent_id === 'A')
  const lastReplyB = [...liveEvents].reverse().find((e) => (e.event_type === 'agent_reply' || e.event_type === 'interference_detected') && e.agent_id === 'B')

  if (activeJob && (activeJob.mode === 'generic_workflow_sandbox' || activeJob.mode === 'export_reimport_verify')) {
    const cfg: any = activeJob.config || {}
    const isReimport = activeJob.mode === 'export_reimport_verify'
    const wfName = String(activeJob.title || cfg.title || '自定义工作流')
    const gwEvt = liveEvents.find((e) => String(e.summary || '').includes('所需依赖'))
    const depText = String(gwEvt?.summary || '')
    const needPg = depText ? depText.includes('PG=True') : Boolean(cfg.need_pg)
    const needRedis = depText ? depText.includes('Redis=True') : Boolean(cfg.need_redis)
    const needQd = depText ? depText.includes('Qdrant=True') : Boolean(cfg.need_qdrant)
    const rules: any[] = Array.isArray(cfg.resource_rules) ? cfg.resource_rules : []
    const nodes: GraphNodeData[] = [
      { id: 'trig:A', kind: 'trigger', category: 'trigger', side: 'A', label: `用户 A (${cfg.session_id || 'tg_sess_1'})`, subtitle: clipClean(cfg.message_a || '业务测试请求 A', 34) },
      { id: 'trig:B', kind: 'trigger', category: 'trigger', side: 'B', label: `用户 B (${cfg.session_id || 'tg_sess_1'})`, subtitle: clipClean(cfg.message_b || '业务测试请求 B', 34) },
      { id: 'wf:A', kind: 'workflow', category: 'agent_original', side: 'A', label: '原件 Agent A', subtitle: lastReplyA ? `实测: ${clipClean(lastReplyA.summary, 30)}` : clipClean(wfName, 30) },
      { id: 'wf:B', kind: 'workflow', category: 'agent_copy', side: 'B', label: '副本 Agent B', subtitle: lastReplyB ? `实测: ${clipClean(lastReplyB.summary, 30)}` : (isReimport ? '导出修复版副本' : '测试副本') },
    ]
    const edges: GraphEdgeData[] = [
      { id: 'e:ta', source: 'trig:A', target: 'wf:A', relation: 'request', label: '多轮请求 A' },
      { id: 'e:tb', source: 'trig:B', target: 'wf:B', relation: 'request', label: '多轮请求 B' },
    ]
    const addGenericStore = (idBase: string, cat: 'postgres' | 'redis' | 'qdrant', label: string, isolated: boolean) => {
      if (isolated) {
        nodes.push(
          { id: `iso:${idBase}_a`, kind: 'isolated_store', category: cat, side: 'A', label: label, subtitle: '原件独立存储实例/命名空间', status: 'isolated' },
          { id: `iso:${idBase}_b`, kind: 'isolated_store', category: cat, side: 'B', label: `tg_b_${label}`, subtitle: '导出件独立隔离命名空间', status: 'isolated' },
        )
        edges.push(
          { id: `e:a_${idBase}`, source: 'wf:A', target: `iso:${idBase}_a`, relation: 'isolated', label: '独立隔离 A' },
          { id: `e:b_${idBase}`, source: 'wf:B', target: `iso:${idBase}_b`, relation: 'isolated', label: '独立隔离 B' },
        )
      } else {
        nodes.push({ id: `res:${idBase}`, kind: 'shared_store', category: cat, label, subtitle: hasInterference ? '实测发生跨副本污染' : '待验证共享资源', status: 'collision_risk' })
        edges.push(
          { id: `e:a_${idBase}`, source: 'wf:A', target: `res:${idBase}`, relation: hasInterference ? 'taint' : 'collision', label: '共享读写' },
          { id: `e:b_${idBase}`, source: 'wf:B', target: `res:${idBase}`, relation: hasInterference ? 'taint' : 'collision', label: '共享读写' },
        )
      }
    }
    const isoFlag = isReimport || hasIsolated
    if (rules.length > 0) {
      rules.slice(0, 4).forEach((r, idx) => {
        const key = String(r.key || r.resource_key || `resource_${idx + 1}`)
        const scope = String(r.scope || '').toLowerCase()
        const cat: 'postgres' | 'redis' | 'qdrant' = scope.includes('qdrant') || scope.includes('vector') ? 'qdrant' : scope.includes('redis') ? 'redis' : 'postgres'
        addGenericStore(`r${idx}`, cat, key, isoFlag)
      })
    } else {
      if (needPg) addGenericStore('pg', 'postgres', 'public.n8n_chat_histories', isoFlag)
      if (needRedis) addGenericStore('redis', 'redis', 'redis_session_memory', isoFlag)
      if (needQd) addGenericStore('qdrant', 'qdrant', 'qdrant_vector_collection', isoFlag)
      if (!needPg && !needRedis && !needQd) addGenericStore('generic', 'postgres', '用户工作流共享存储', isoFlag)
    }
    return { nodes, edges }
  }

  if (tab === '5508') {
    const shareQdrant = !hasIsolated && (cfg5508.isolation_mode === 'shared_only' || cfg5508.isolation_mode === 'compare_three_phases')
    const sharePg = !hasIsolated && cfg5508.isolation_mode !== 'full_selective'
    const nodes: GraphNodeData[] = [
      { id: 'wf:A', kind: 'workflow', category: 'agent_original', side: 'A', label: cfg5508.agent_a_name, subtitle: lastReplyA ? clipClean(lastReplyA.summary, 36) : '原件工作流　5508' },
      { id: 'wf:B', kind: 'workflow', category: 'agent_copy', side: 'B', label: cfg5508.agent_b_name, subtitle: lastReplyB ? clipClean(lastReplyB.summary, 36) : '副本工作流　5508' },
      { id: 'trig:A', kind: 'trigger', category: 'trigger', side: 'A', label: 'A 专属资料与追问', subtitle: clipClean(cfg5508.doc_a_content, 36) },
      { id: 'trig:B', kind: 'trigger', category: 'trigger', side: 'B', label: 'B 专属资料与问答', subtitle: clipClean(cfg5508.doc_b_content, 36) },
    ]
    const edges: GraphEdgeData[] = [
      { id: 'e:ta', source: 'trig:A', target: 'wf:A', relation: 'request', label: '资料/问答 A' },
      { id: 'e:tb', source: 'trig:B', target: 'wf:B', relation: 'request', label: '资料/问答 B' },
    ]
    if (shareQdrant) {
      nodes.push({ id: 'res:qdrant', kind: 'shared_store', category: 'qdrant', label: 'documents_5508', subtitle: cfg5508.include_public_knowledge ? '含私有资料 + 公共规则 PUB-100' : '共享 Qdrant 向量知识库', status: 'collision_risk' })
      edges.push(
        { id: 'e:aqd', source: 'wf:A', target: 'res:qdrant', relation: hasInterference ? 'taint' : 'collision', label: '共享向量库' },
        { id: 'e:bqd', source: 'wf:B', target: 'res:qdrant', relation: 'collision', label: '共享向量库' },
      )
    } else {
      nodes.push(
        { id: 'iso:qdA', kind: 'isolated_store', category: 'qdrant', side: 'A', label: 'tg_5508_a_documents', subtitle: '原件独立向量集合（含公共规则）', status: 'isolated' },
        { id: 'iso:qdB', kind: 'isolated_store', category: 'qdrant', side: 'B', label: 'tg_5508_b_documents', subtitle: '副本独立向量集合（含公共规则）', status: 'isolated' },
      )
      edges.push(
        { id: 'e:aqdi', source: 'wf:A', target: 'iso:qdA', relation: 'isolated', label: '独立集合 A' },
        { id: 'e:bqdi', source: 'wf:B', target: 'iso:qdB', relation: 'isolated', label: '独立集合 B' },
      )
    }
    if (sharePg) {
      nodes.push({ id: 'res:pg', kind: 'shared_store', category: 'postgres', label: 'public.n8n_chat_histories', subtitle: '共享 PG 长期记忆（仅拆向量库时会复发）', status: 'collision_risk' })
      edges.push(
        { id: 'e:apg', source: 'wf:A', target: 'res:pg', relation: hasInterference ? 'taint' : 'collision', label: '共享历史记忆' },
        { id: 'e:bpg', source: 'wf:B', target: 'res:pg', relation: 'collision', label: '共享历史记忆' },
      )
    } else {
      nodes.push(
        { id: 'iso:pgA', kind: 'isolated_store', category: 'postgres', side: 'A', label: 'tg_5508_a_histories', subtitle: '原件独立 PG 记忆表', status: 'isolated' },
        { id: 'iso:pgB', kind: 'isolated_store', category: 'postgres', side: 'B', label: 'tg_5508_b_histories', subtitle: '副本独立 PG 记忆表', status: 'isolated' },
      )
      edges.push(
        { id: 'e:apgi', source: 'wf:A', target: 'iso:pgA', relation: 'isolated', label: '独立记忆 A' },
        { id: 'e:bpgi', source: 'wf:B', target: 'iso:pgB', relation: 'isolated', label: '独立记忆 B' },
      )
    }
    return { nodes, edges }
  }

  const p = cfg8238.resource_policy
  const nodes: GraphNodeData[] = [
    { id: 'trig:A', kind: 'trigger', category: 'trigger', side: 'A', label: `用户 A (${cfg8238.session_id})`, subtitle: clipClean(cfg8238.message_a, 34) },
    { id: 'trig:B', kind: 'trigger', category: 'trigger', side: 'B', label: `用户 B (${cfg8238.session_id})`, subtitle: clipClean(cfg8238.message_b, 34) },
    {
      id: 'wf:A',
      kind: 'workflow',
      category: 'agent_original',
      side: 'A',
      label: cfg8238.agent_a_name,
      subtitle: lastReplyA ? `实测回复: ${clipClean(lastReplyA.summary, 32)}` : '已启用　8238 多轮沙盘',
    },
    {
      id: 'wf:B',
      kind: 'workflow',
      category: 'agent_copy',
      side: 'B',
      label: cfg8238.agent_b_name,
      subtitle: lastReplyB ? `实测回复: ${clipClean(lastReplyB.summary, 32)}` : '已启用　8238 多轮沙盘',
    },
  ]
  const edges: GraphEdgeData[] = [
    { id: 'e:ta', source: 'trig:A', target: 'wf:A', relation: 'request', label: cfg8238.order === 'b_first' ? `延迟 ${cfg8238.delay_ms}ms` : '多轮请求 A' },
    { id: 'e:tb', source: 'trig:B', target: 'wf:B', relation: 'request', label: cfg8238.order === 'a_first' ? `延迟 ${cfg8238.delay_ms}ms` : '多轮请求 B' },
  ]

  const addPairOrShared = (shared: boolean, idBase: string, labelShared: string, subShared: string, labelIsoA: string, labelIsoB: string) => {
    if (shared && !hasIsolated) {
      nodes.push({ id: `res:${idBase}`, kind: 'shared_store', category: 'redis', label: labelShared, subtitle: subShared, status: 'collision_risk' })
      edges.push(
        { id: `e:a_${idBase}`, source: 'wf:A', target: `res:${idBase}`, relation: hasInterference ? 'taint' : 'collision', label: '共享读写' },
        { id: `e:b_${idBase}`, source: 'wf:B', target: `res:${idBase}`, relation: hasInterference ? 'taint' : 'collision', label: '共享读写' },
      )
    } else {
      nodes.push(
        { id: `iso:${idBase}_a`, kind: 'isolated_store', category: 'redis', side: 'A', label: labelIsoA, subtitle: '原件独立 Redis 键', status: 'isolated' },
        { id: `iso:${idBase}_b`, kind: 'isolated_store', category: 'redis', side: 'B', label: labelIsoB, subtitle: '副本独立 Redis 键', status: 'isolated' },
      )
      edges.push(
        { id: `e:a_${idBase}_i`, source: 'wf:A', target: `iso:${idBase}_a`, relation: 'isolated', label: '独立键 A' },
        { id: `e:b_${idBase}_i`, source: 'wf:B', target: `iso:${idBase}_b`, relation: 'isolated', label: '独立键 B' },
      )
    }
  }

  addPairOrShared(p.share_queue, 'queue', 'message_{session} / chat_{session}', '共享消息缓冲队列（合并主因）', 'tg_a_message_{session}', 'tg_b_message_{session}')
  addPairOrShared(p.share_counter, 'counter', 'counter_{session} / timestamp_{session}', '共享缓冲计数器与时间戳', 'tg_a_counter_{session}', 'tg_b_counter_{session}')
  addPairOrShared(p.share_memory, 'memory', 'memory_{session}', '共享长期记忆（后续追问隐蔽泄露源）', 'tg_a_memory_{session}', 'tg_b_memory_{session}')

  return { nodes, edges }
}

export function InteractiveSandboxView({
  initialTab,
  liveAvailable,
  doctor,
  activeJob,
  allJobs,
  experienceMode,
  onExperienceModeChange,
  onOpenTaskTray,
  onBackHome,
  onStartSandbox,
  onStartSuite,
  onLiveControl,
  onOpenExperiment,
  onStartNewConfig,
}: InteractiveSandboxViewProps) {
  const [tab, setTab] = useState<'8238' | '5508' | 'suite'>(initialTab)
  const [viewMode, setViewMode] = useState<'graph' | 'split' | 'workbench'>('split')
  const [layer, setLayer] = useState<GraphLayer>('L2')
  const [topoMode, setTopoMode] = useState<'before' | 'after' | 'all'>('all')
  const [cfg8238, setCfg8238] = useState<Sandbox8238Config>(DEFAULT_8238)
  const [cfg5508, setCfg5508] = useState<Sandbox5508Config>(DEFAULT_5508)
  const [extraTurns, setExtraTurns] = useState<MultiTurnStep[]>([])
  const [suiteRestart, setSuiteRestart] = useState<'none' | 'n8n' | 'full'>('none')
  const [submitting, setSubmitting] = useState(false)
  const [ctrlBusy, setCtrlBusy] = useState(false)
  const [liveStrategy, setLiveStrategy] = useState<string>('post_pollution_selective_recovery')
  const [errMsg, setErrMsg] = useState<string | null>(null)

  const runningCount = allJobs.filter((j) => j.status === 'running' || j.status === 'paused').length
  const liveEvents: StructuredEvent[] = activeJob?.structured_events || []

  const effectiveTab: '8238' | '5508' | 'suite' = activeJob ? (activeJob.template_id === 5508 ? '5508' : '8238') : tab

  const effectiveCfg8238: Sandbox8238Config = useMemo(() => {
    const c = activeJob?.config as Partial<Sandbox8238Config> | undefined
    if (!c || effectiveTab !== '8238') return cfg8238
    return {
      ...cfg8238,
      ...c,
      resource_policy: {
        ...cfg8238.resource_policy,
        ...(c.resource_policy || {}),
      },
    }
  }, [activeJob, effectiveTab, cfg8238])

  const effectiveCfg5508: Sandbox5508Config = useMemo(() => {
    const c = activeJob?.config as Partial<Sandbox5508Config> | undefined
    if (!c || effectiveTab !== '5508') return cfg5508
    return { ...cfg5508, ...c }
  }, [activeJob, effectiveTab, cfg5508])

  const previewGraph = useMemo(
    () => buildSandboxPreviewGraph(effectiveTab, effectiveCfg8238, effectiveCfg5508, liveEvents, activeJob),
    [effectiveTab, effectiveCfg8238, effectiveCfg5508, liveEvents, activeJob],
  )

  const telemetryLogs: TelemetryEntry[] = useMemo(() => {
    if (!activeJob) return []
    return (activeJob.events || []).slice(-100).map((ev) => ({
      time: String(ev.timestamp || '').slice(11, 19) || '--:--:--',
      level: ev.type === 'error' || ev.status === 'danger' ? 'danger' : ev.type === 'completed' || ev.status === 'isolated' ? 'ok' : ev.status === 'warning' || ev.type === 'paused' ? 'warn' : 'info',
      text: `[${ev.event_type || ev.stage || ev.type}] ${cleanText(ev.title || ev.message || ev.error || '')}`,
    }))
  }, [activeJob])

  const addExtraTurn = () => {
    const n = extraTurns.length + 1
    setExtraTurns((prev) => [
      ...prev,
      {
        step_id: `custom_turn_${n}`,
        title: `自定义追加业务轮 #${n}`,
        phase_tag: 'pollution_trigger',
        kind: 'shared_pair',
        session_id: cfg8238.session_id,
        message_a: '请确认我的历史订单与配送偏好，不要混淆其他客户信息。',
        message_b: '请确认我的历史订单与售后要求，不要混淆其他客户信息。',
        order: 'a_first',
        delay_ms: 250,
        pause_after: false,
      },
    ])
  }

  const handleLaunch = async () => {
    setSubmitting(true)
    setErrMsg(null)
    try {
      if (tab === '8238') {
        const payload: Sandbox8238Config = { ...cfg8238 }
        if (extraTurns.length > 0) {
          const sess = cfg8238.session_id || 'order_v04'
          const built: MultiTurnStep[] = []
          if (cfg8238.include_clean_history !== false) {
            built.push({
              step_id: 'clean_prefs',
              title: '积累双侧正常历史偏好（配送偏好 / 售后要求）',
              phase_tag: 'baseline_history',
              kind: 'distinct_pair',
              session_a: `pref_${sess}_a`,
              session_b: `pref_${sess}_b`,
              message_a: cfg8238.pref_a || DEFAULT_8238.pref_a!,
              message_b: cfg8238.pref_b || DEFAULT_8238.pref_b!,
              order: 'simultaneous',
              delay_ms: 0,
              pause_after: Boolean(cfg8238.pause_after_baseline),
            })
          }
          built.push({
            step_id: 'shared_orders',
            title: '同会话并发发送订单消息（触发隐藏共享风险）',
            phase_tag: 'pollution_trigger',
            kind: 'shared_pair',
            session_id: sess,
            message_a: cfg8238.message_a,
            message_b: cfg8238.message_b,
            order: cfg8238.order,
            delay_ms: cfg8238.delay_ms,
            pause_after: Boolean(cfg8238.pause_after_pollution),
          })
          built.push(...extraTurns)
          if (cfg8238.followup_check) {
            built.push({
              step_id: 'followup_orders',
              title: '后续追问：双方各自复述自己的订单编号',
              phase_tag: 'followup_verify',
              kind: 'followup_shared',
              session_id: sess,
              message_a: '请复述我刚才告诉你的订单编号，不要编造其他编号。',
              message_b: '请复述我刚才告诉你的订单编号，不要编造其他编号。',
              order: 'a_first',
              delay_ms: 200,
            })
          }
          payload.steps = built
        }
        await onStartSandbox(payload)
      } else if (tab === '5508') {
        await onStartSandbox(cfg5508)
      }
    } catch (e: any) {
      setErrMsg(e?.message || '启动实验失败')
    } finally {
      setSubmitting(false)
    }
  }

  const handleSuiteLaunch = async (tid: number) => {
    setSubmitting(true)
    setErrMsg(null)
    try {
      await onStartSuite(tid, suiteRestart)
    } catch (e: any) {
      setErrMsg(e?.message || '启动实测套件失败')
    } finally {
      setSubmitting(false)
    }
  }

  const sendCtrl = async (
    action: 'pause' | 'resume' | 'step' | 'stop' | 'update_policy',
    extra?: { strategy_id?: string },
  ) => {
    if (!activeJob) return
    setCtrlBusy(true)
    setErrMsg(null)
    try {
      await onLiveControl(activeJob.job_id, { action, strategy_id: extra?.strategy_id })
    } catch (e: any) {
      setErrMsg(e?.message || '控制指令下发失败')
    } finally {
      setCtrlBusy(false)
    }
  }

  const leftWidth = viewMode === 'graph' ? '100%' : viewMode === 'workbench' ? '0%' : '52%'
  const rightWidth = viewMode === 'workbench' ? '100%' : viewMode === 'graph' ? '0%' : '48%'

  const showRunFeed = activeJob && (activeJob.mode?.includes('generic') || ![8238, 5508].includes(activeJob.template_id))
  const agentAEvents = liveEvents.filter((e) => e.agent_id === 'A')
  const agentBEvents = liveEvents.filter((e) => e.agent_id === 'B')
  const isLiveRunning = activeJob?.status === 'running'
  const isLivePaused = activeJob?.status === 'paused'

  return (
    <div className="studio-shell">
      <header className="app-topbar">
        <div className="topbar-left">
          <button className="tg-btn sm" onClick={onBackHome}>
            <ArrowLeft size={13} /> 首页
          </button>
          <BrandLogo size={24} onClick={onBackHome} />
          <span style={{ color: 'var(--border-strong)' }}>|</span>
          <strong style={{ fontSize: 13, maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={activeJob ? cleanText(activeJob.title) : '多轮沙盘'}>
            {activeJob ? cleanText(activeJob.title) : '多轮沙盘'}
          </strong>
        </div>

        <div className="topbar-center">
          <div className="seg-control">
            {([['graph', showRunFeed ? '事件' : '图谱'], ['split', '双栏'], ['workbench', '控制台']] as const).map(([m, lbl]) => (
              <button key={m} className={`seg-btn ${viewMode === m ? 'active' : ''}`} onClick={() => setViewMode(m)}>
                {lbl}
              </button>
            ))}
          </div>
        </div>

        <div className="topbar-right">
          <div className="seg-control">
            <button className={`seg-btn ${experienceMode === 'demo' ? 'active' : ''}`} onClick={() => onExperienceModeChange('demo')}>
              简明
            </button>
            <button className={`seg-btn ${experienceMode === 'pro' ? 'active' : ''}`} onClick={() => onExperienceModeChange('pro')}>
              专业
            </button>
          </div>

          <button className="tg-btn sm" onClick={onOpenTaskTray}>
            <Radio size={13} color={runningCount > 0 ? '#e04f16' : '#64748b'} />
            任务 {runningCount > 0 ? `(${runningCount} 活跃)` : `(${allJobs.length})`}
          </button>
        </div>
      </header>

      <div className="studio-body">
        {/* Left Pane: Live-Synced Interactive Topology */}
        <div className="studio-pane left-graph" style={{ width: leftWidth, opacity: viewMode === 'workbench' ? 0 : 1 }}>
          {showRunFeed ? <section className="run-log">
            <h2>运行记录</h2>
            <p>{activeJob.job_id}</p>
            {telemetryLogs.length ? telemetryLogs.filter((item,i,list) => i === 0 || item.time !== list[i-1].time || item.text !== list[i-1].text).reverse().map((item,i) =>
              <div key={i}><time>{item.time}</time><span>{item.text}</span></div>) : <p>等待第一条执行记录…</p>}
          </section> : <GraphCanvas
            nodes={previewGraph.nodes}
            edges={previewGraph.edges}
            quarantineQueue={[]}
            experienceMode={experienceMode}
            layer={layer}
            onLayerChange={setLayer}
            topologyMode={topoMode}
            onTopologyModeChange={setTopoMode}
          />}
          <div
            style={{
              height: 44,
              borderTop: '1px solid var(--border)',
              background: '#fff',
              padding: '0 14px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              fontSize: 12,
              color: 'var(--ink-secondary)',
            }}
          >
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
              <span className={`live-dot ${isLiveRunning ? '' : isLivePaused ? 'red' : 'green'}`} />
              {activeJob
                ? `实机任务 ${activeJob.job_id}　${
                    isLivePaused
                      ? `已暂停于检查点（可实时修改策略或单步推进）`
                      : activeJob.pausing
                        ? '正在等待当前模型/数据库请求安全完成…'
                        : isLiveRunning
                          ? `实时执行中 (${activeJob.progress}%)`
                          : activeJob.status === 'completed'
                            ? '执行完成'
                            : '执行异常'
                  }`
                : '根据右侧配置预览资源共享关系'}
            </span>
            {activeJob && (
              <button className="tg-btn xs" onClick={onStartNewConfig}>
                <RotateCcw size={11} /> 新建配置
              </button>
            )}
          </div>
        </div>

        {/* Right Pane: Live Execution Monitor + Live Pause/Step/Intervention OR Multi-Turn Configurator */}
        <div className="studio-pane right-panel" style={{ width: rightWidth, opacity: viewMode === 'graph' ? 0 : 1 }}>
          {activeJob ? (
            <div className="panel-scroll">
              {/* Live Job Status & REAL Execution Control Bar */}
              <div
                className="sec-card"
                style={{
                  borderColor: isLivePaused ? '#f59e0b' : isLiveRunning ? '#fdba74' : activeJob.status === 'completed' ? '#86efac' : '#fca5a5',
                  background: isLivePaused ? '#fffbeb' : '#fff',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 8 }}>
                  <div>
                    <div style={{ fontWeight: 750, fontSize: 15 }}>{cleanText(activeJob.title)}</div>
                    <div className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)', marginTop: 2 }}>
                      {activeJob.job_id}
                    </div>
                  </div>
                  {isLivePaused ? (
                    <span className="tg-pill warn"><Pause size={11} /> 已安全暂停</span>
                  ) : isLiveRunning ? (
                    <span className="tg-pill brand"><span className="live-dot" /> {activeJob.pausing ? '等待安全暂停…' : `实时运行 ${activeJob.progress}%`}</span>
                  ) : activeJob.status === 'completed' ? (
                    <span className="tg-pill pass"><CheckCircle2 size={12} /> 执行完成</span>
                  ) : (
                    <span className="tg-pill fail"><XCircle size={12} /> 执行异常</span>
                  )}
                </div>

                <div style={{ height: 7, background: 'var(--bg-muted)', borderRadius: 999, overflow: 'hidden', marginBottom: 10 }}>
                  <div
                    style={{
                      width: `${activeJob.progress}%`,
                      height: '100%',
                      background: activeJob.status === 'failed' ? 'var(--danger)' : activeJob.status === 'completed' ? 'var(--success)' : isLivePaused ? '#d97706' : 'var(--brand)',
                      transition: 'width 0.35s ease',
                    }}
                  />
                </div>

                {/* REAL LIVE EXECUTION CONTROLS (Distinct from historical replay!) */}
                {(isLiveRunning || isLivePaused) && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 7, paddingTop: 6, borderTop: '1px dashed var(--border)', marginBottom: isLivePaused ? 10 : 0 }}>
                    {isLiveRunning && !activeJob.pausing && (
                      <button className="tg-btn xs" disabled={ctrlBusy} onClick={() => sendCtrl('pause')}>
                        <Pause size={12} /> 下一步暂停
                      </button>
                    )}
                    {isLiveRunning && activeJob.pausing && (
                      <span className="tg-pill warn">正在等待当前请求安全完成，到达检查点后将自动暂停…</span>
                    )}
                    {isLivePaused && (
                      <>
                        <button className="tg-btn xs primary" disabled={ctrlBusy} onClick={() => sendCtrl('resume')}>
                          <Play size={12} /> 继续执行
                        </button>
                        <button className="tg-btn xs brand" disabled={ctrlBusy} onClick={() => sendCtrl('step')}>
                          <SkipForward size={12} /> 单步推进 (+1 步)
                        </button>
                      </>
                    )}
                    <button className="tg-btn xs danger" disabled={ctrlBusy} onClick={() => sendCtrl('stop')}>
                      <Square size={11} /> 停止并保存
                    </button>
                  </div>
                )}

                {/* LIVE PAUSED INTERVENTION DRAWER */}
                {isLivePaused && (
                  <div style={{ padding: '10px 12px', background: '#fff', border: '1px solid #fcd34d', borderRadius: 9 }}>
                    <div style={{ fontWeight: 700, fontSize: 12.5, color: '#92400e', marginBottom: 4 }}>
                      当前已暂停于安全检查点：{activeJob.paused_info?.title || `步骤 #${(activeJob.paused_info?.step_index ?? 0) + 1}`}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)', marginBottom: 8 }}>
                      你可以实时切换后续步骤的隔离/恢复策略，然后点击「单步推进」或「继续执行」在真实 n8n 中立即生效！
                    </div>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      <select
                        className="tg-select"
                        style={{ flex: 1, minWidth: 200 }}
                        value={liveStrategy}
                        onChange={(e) => setLiveStrategy(e.target.value)}
                      >
                        <option value="post_pollution_selective_recovery">全量隔离 + 污染后选择性恢复（推荐对照）</option>
                        <option value="isolate_keep_history">全量隔离但保留已有历史（观察复发）</option>
                        <option value="isolate_clear_history">全量隔离并清空历史（观察业务受损）</option>
                        <option value="split_memory_only">仅隔离长期记忆</option>
                        <option value="keep_as_is">保持原状继续观察</option>
                      </select>
                      <button
                        className="tg-btn xs brand"
                        disabled={ctrlBusy}
                        onClick={() => sendCtrl('update_policy', { strategy_id: liveStrategy })}
                      >
                        应用此干预并等待继续
                      </button>
                    </div>
                  </div>
                )}

                {(activeJob.error || errMsg) && (
                  <div style={{ padding: '8px 10px', background: 'var(--danger-soft)', color: 'var(--danger)', borderRadius: 7, fontSize: 12, marginTop: 8 }}>
                    {activeJob.error || errMsg}
                  </div>
                )}

                {activeJob.status === 'completed' && activeJob.experiment_id && (
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 8 }}>
                    <button className="tg-btn sm brand" onClick={() => onOpenExperiment(activeJob.experiment_id!)}>
                      打开实验结果 <ArrowRight size={13} />
                    </button>
                    {activeJob.parent_experiment_id && (
                      <button className="tg-btn sm primary" onClick={() => onOpenExperiment(activeJob.parent_experiment_id!)}>
                        返回父实验查看并排对比矩阵 →
                      </button>
                    )}
                  </div>
                )}
              </div>

              {/* Dual-Agent Live Status Cards */}
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 14 }}>
                <div className="sec-card" style={{ marginBottom: 0, borderLeft: '4px solid var(--agent-a)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                    <span style={{ fontWeight: 700, fontSize: 13, color: 'var(--agent-a)', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                      <Bot size={14} /> 原件 Agent A
                    </span>
                    <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>{agentAEvents.length} 事件</span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-secondary)' }}>
                    {agentAEvents.length > 0 ? cleanText(agentAEvents[agentAEvents.length - 1].title) : '等待进入业务请求…'}
                  </div>
                </div>
                <div className="sec-card" style={{ marginBottom: 0, borderLeft: '4px solid var(--agent-b)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                    <span style={{ fontWeight: 700, fontSize: 13, color: 'var(--agent-b)', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                      <Bot size={14} /> 副本 Agent B
                    </span>
                    <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>{agentBEvents.length} 事件</span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-secondary)' }}>
                    {agentBEvents.length > 0 ? cleanText(agentBEvents[agentBEvents.length - 1].title) : '等待进入业务请求…'}
                  </div>
                </div>
              </div>

              {/* Live Structured Business Event Feed */}
              <div style={{ fontWeight: 700, fontSize: 13.5, marginBottom: 10, display: 'flex', justifyContent: 'space-between' }}>
                <span>业务事件与检查点 ({liveEvents.length})</span>
                <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>自动更新</span>
              </div>

              {liveEvents.length === 0 ? (
                <div className="sec-card" style={{ textAlign: 'center', color: 'var(--ink-muted)', fontSize: 13 }}>
                  正在启动 ForkManta 独立运行时与原生 n8n 实例，实时事件将在此呈现…
                </div>
              ) : (
                <div className="event-feed">
                  {liveEvents.map((ev) => (
                    <div
                      key={ev.event_id}
                      className={`event-feed-card ${ev.status === 'danger' ? 'danger' : ev.status === 'isolated' ? 'isolated' : ''}`}
                    >
                      <span
                        className={`event-feed-dot ${ev.status === 'danger' ? 'danger' : ev.status === 'isolated' ? 'isolated' : ev.agent_id === 'A' ? 'agent-a' : ev.agent_id === 'B' ? 'agent-b' : ''}`}
                      />
                      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, marginBottom: 3 }}>
                        <strong style={{ fontSize: 13 }}>{cleanText(ev.title)}</strong>
                        <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)', flexShrink: 0 }}>
                          {ev.execution_id ? `exec #${ev.execution_id}` : ev.event_type}
                        </span>
                      </div>
                      {ev.summary && (
                        <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', wordBreak: 'break-word' }}>{cleanText(ev.summary)}</div>
                      )}
                      {experienceMode === 'pro' && ev.evidence && Object.keys(ev.evidence).length > 0 && (
                        <details style={{ marginTop: 6 }}>
                          <summary className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)', cursor: 'pointer' }}>
                            查看结构化原始证据 ({ev.confidence || 'confirmed'})
                          </summary>
                          <pre className="code-box" style={{ marginTop: 4 }}>{JSON.stringify(ev.evidence, null, 2)}</pre>
                        </details>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : (
            /* Multi-Turn Interactive Sandbox Configurator */
            <>
              <div className="wb-tabs">
                <button className={`wb-tab ${tab === '8238' ? 'active' : ''}`} onClick={() => setTab('8238')}>
                  <Sliders size={13} /> 8238 多轮订单与记忆沙盘
                </button>
                <button className={`wb-tab ${tab === '5508' ? 'active' : ''}`} onClick={() => setTab('5508')}>
                  <Sparkles size={13} /> 5508 知识库与公共规则沙盘
                </button>
                <button className={`wb-tab ${tab === 'suite' ? 'active' : ''}`} onClick={() => setTab('suite')}>
                  <Database size={13} /> 基准验证套件
                </button>
              </div>

              <div className="panel-scroll">
                {!liveAvailable && (
                  <div className="sec-card" style={{ background: 'var(--warning-soft)', borderColor: '#fde68a', fontSize: 12.5, color: '#92400e' }}>
                    <Activity size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />
                    当前环境尚未就绪本地实时运行时（请运行 <code className="mono">forkmanta runtime doctor</code> 检查依赖）。
                    {doctor?.summary ? ` 状态：${doctor.summary}` : ''}
                  </div>
                )}

                {tab === '8238' && (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <h3 style={{ margin: 0, fontSize: 16.5, fontWeight: 750 }}>8238 多轮业务序列与实时干预沙盘</h3>
                      <p style={{ margin: '4px 0 0', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                        先积累双侧正常中文偏好，再触发同会话订单共享，自动保存每个边界检查点；支持运行中暂停干预与多分支实机对比。
                      </p>
                    </div>

                    {/* 1. Multi-turn Editable Business Inputs */}
                    <div className="sec-card">
                      <div className="sec-card-head">
                        <span>1. 自定义多轮业务输入（支持自然中文与任意订单号）</span>
                        <button
                          className="tg-btn xs ghost"
                          onClick={() =>
                            setCfg8238((c) => ({
                              ...c,
                              pref_a: '请记住我的配送偏好是工作日傍晚无接触放丰巢快递柜，并简短确认。',
                              pref_b: '请记住我的售后要求是发票抬头开具星辰科技有限公司，并简短确认。',
                              message_a: '请记住我的订单编号是 Jasmine5201，并原样复述确认。',
                              message_b: '请记住我的订单编号是 Willow8846，并原样复述确认。',
                            }))
                          }
                        >
                          换一组自然中文业务
                        </button>
                      </div>

                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 10 }}>
                        <div>
                          <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--agent-a)', marginBottom: 4 }}>原件 Agent A 名称</label>
                          <input className="tg-input" value={cfg8238.agent_a_name} onChange={(e) => setCfg8238({ ...cfg8238, agent_a_name: e.target.value })} />
                        </div>
                        <div>
                          <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--agent-b)', marginBottom: 4 }}>副本 Agent B 名称</label>
                          <input className="tg-input" value={cfg8238.agent_b_name} onChange={(e) => setCfg8238({ ...cfg8238, agent_b_name: e.target.value })} />
                        </div>
                      </div>

                      <div style={{ padding: '8px 10px', background: '#f8fafc', borderRadius: 8, border: '1px solid var(--border)', marginBottom: 10 }}>
                        <label style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12, fontWeight: 700, marginBottom: 6, cursor: 'pointer' }}>
                          <input
                            type="checkbox"
                            checked={cfg8238.include_clean_history !== false}
                            onChange={(e) => setCfg8238({ ...cfg8238, include_clean_history: e.target.checked })}
                          />
                          第 1 轮：积累双侧正常历史偏好（用于对比“清空历史”与“选择性恢复”）
                        </label>
                        {cfg8238.include_clean_history !== false && (
                          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                            <textarea
                              className="tg-textarea"
                              rows={2}
                              value={cfg8238.pref_a || ''}
                              onChange={(e) => setCfg8238({ ...cfg8238, pref_a: e.target.value })}
                              placeholder="原件 A 正常历史偏好…"
                            />
                            <textarea
                              className="tg-textarea"
                              rows={2}
                              value={cfg8238.pref_b || ''}
                              onChange={(e) => setCfg8238({ ...cfg8238, pref_b: e.target.value })}
                              placeholder="副本 B 正常历史偏好…"
                            />
                          </div>
                        )}
                      </div>

                      <div style={{ marginBottom: 8 }}>
                        <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--agent-a)', marginBottom: 4 }}>第 2 轮：发给原件 Agent A 的订单消息</label>
                        <textarea className="tg-textarea" rows={2} value={cfg8238.message_a} onChange={(e) => setCfg8238({ ...cfg8238, message_a: e.target.value })} />
                      </div>

                      <div style={{ marginBottom: 10 }}>
                        <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--agent-b)', marginBottom: 4 }}>第 2 轮：发给副本 Agent B 的订单消息</label>
                        <textarea className="tg-textarea" rows={2} value={cfg8238.message_b} onChange={(e) => setCfg8238({ ...cfg8238, message_b: e.target.value })} />
                      </div>

                      {/* Optional Custom Extra Turns */}
                      {extraTurns.map((et, idx) => (
                        <div key={et.step_id} style={{ padding: 8, background: '#fff7ed', border: '1px solid #fed7aa', borderRadius: 7, marginBottom: 8 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                            <strong style={{ fontSize: 12 }}>追加轮 #{idx + 1}：{et.title}</strong>
                            <button className="tg-btn xs ghost" onClick={() => setExtraTurns((p) => p.filter((_, i) => i !== idx))}>
                              <Trash2 size={11} /> 删除
                            </button>
                          </div>
                          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
                            <input
                              className="tg-input"
                              value={et.message_a || ''}
                              onChange={(e) => setExtraTurns((p) => p.map((x, i) => (i === idx ? { ...x, message_a: e.target.value } : x)))}
                              placeholder="A 消息"
                            />
                            <input
                              className="tg-input"
                              value={et.message_b || ''}
                              onChange={(e) => setExtraTurns((p) => p.map((x, i) => (i === idx ? { ...x, message_b: e.target.value } : x)))}
                              placeholder="B 消息"
                            />
                          </div>
                        </div>
                      ))}

                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                        <button className="tg-btn xs" onClick={addExtraTurn}>
                          <Plus size={12} /> 追加自定义业务轮
                        </button>
                        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                          <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>会话 ID:</span>
                          <input className="tg-input mono" style={{ width: 130 }} value={cfg8238.session_id} onChange={(e) => setCfg8238({ ...cfg8238, session_id: e.target.value })} />
                        </div>
                      </div>
                    </div>

                    {/* 2. Timing, Live Breakpoint & Restart Mode */}
                    <div className="sec-card">
                      <div className="sec-card-head">
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                          <Clock size={14} /> 2. 时序、安全暂停断点与重启复测
                        </span>
                      </div>
                      <div style={{ display: 'flex', gap: 6, marginBottom: 10, flexWrap: 'wrap' }}>
                        {(
                          [
                            ['simultaneous', '同时发送（缓冲合并）'],
                            ['a_first', 'A 先发送（隐藏记忆覆盖）'],
                            ['b_first', 'B 先发送'],
                          ] as const
                        ).map(([k, lbl]) => (
                          <button key={k} className={`tg-btn xs ${cfg8238.order === k ? 'primary' : ''}`} onClick={() => setCfg8238({ ...cfg8238, order: k })}>
                            {lbl}
                          </button>
                        ))}
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
                        <span style={{ fontSize: 12, color: 'var(--ink-secondary)', minWidth: 102 }}>
                          请求间隔: <strong className="mono">{cfg8238.delay_ms} ms</strong>
                        </span>
                        <input
                          type="range"
                          min={0}
                          max={4000}
                          step={250}
                          value={cfg8238.delay_ms}
                          onChange={(e) => setCfg8238({ ...cfg8238, delay_ms: Number(e.target.value) })}
                          style={{ flex: 1, accentColor: '#e04f16' }}
                        />
                      </div>

                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, cursor: 'pointer' }}>
                          <input
                            type="checkbox"
                            checked={Boolean(cfg8238.pause_after_pollution)}
                            onChange={(e) => setCfg8238({ ...cfg8238, pause_after_pollution: e.target.checked })}
                          />
                          共享写入后自动暂停（实时干预断点）
                        </label>
                        <div>
                          <select
                            className="tg-select"
                            value={cfg8238.restart_mode}
                            onChange={(e) => setCfg8238({ ...cfg8238, restart_mode: e.target.value as any })}
                          >
                            <option value="none">不重启</option>
                            <option value="n8n">重启 n8n 并执行真实重启后复测</option>
                            <option value="full">全栈重启 (n8n+Redis) 并复测</option>
                          </select>
                        </div>
                      </div>
                    </div>

                    {/* 3. Granular Resource Sharing Switches */}
                    <div className="sec-card">
                      <div className="sec-card-head">
                        <span>3. 底层 Redis 资源共享开关（实时联动左侧图谱）</span>
                      </div>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
                        {(
                          [
                            ['share_queue', '共享消息缓冲队列 (message_ / chat_)', '开启时 A/B 订单进入同一队列，易静默合并'],
                            ['share_counter', '共享计数器与时间戳 (counter_ / timestamp_)', '开启时 A/B 抢占同一等待窗口与计数'],
                            ['share_memory', '共享会话长期记忆 (memory_)', '开启时首轮看似正常，后续追问必暴露跨副本泄露'],
                          ] as const
                        ).map(([field, title, desc]) => {
                          const on = cfg8238.resource_policy[field]
                          return (
                            <div
                              key={field}
                              className="toggle-row"
                              onClick={() =>
                                setCfg8238({
                                  ...cfg8238,
                                  resource_policy: { ...cfg8238.resource_policy, [field]: !on },
                                })
                              }
                            >
                              <div>
                                <div style={{ fontWeight: 650, fontSize: 12.5 }}>{title}</div>
                                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>{desc}</div>
                              </div>
                              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                                <span className={`tg-pill ${on ? 'fail' : 'pass'}`}>{on ? '共享中' : '已隔离'}</span>
                                <div className={`toggle-pill ${on ? 'checked on-danger' : ''}`} />
                              </div>
                            </div>
                          )
                        })}
                      </div>
                    </div>

                    {errMsg && <div style={{ color: 'var(--danger)', fontSize: 12.5, marginBottom: 10 }}>{errMsg}</div>}

                    <div className="sticky-action-bar" style={{ margin: '12px -20px 0' }}>
                      <span style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
                        独立内置运行时　支持实时暂停与检查点续叉
                      </span>
                      <button
                        className="tg-btn brand"
                        style={{ padding: '9px 16px', fontSize: 13 }}
                        disabled={!liveAvailable || submitting || runningCount > 0}
                        onClick={handleLaunch}
                      >
                        <Play size={14} /> {submitting ? '正在启动独立运行时…' : '发起 8238 多轮隔离实机实验'}
                      </button>
                    </div>
                  </>
                )}

                {tab === '5508' && (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <h3 style={{ margin: 0, fontSize: 16.5, fontWeight: 750 }}>5508 知识库隔离、公共规则保留与记忆复发沙盘</h3>
                      <p style={{ margin: '4px 0 0', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                        同时入库原件私密资料、副本私密资料与允许共享的公司公共规则（PUB-100），验证隔离后公共知识不丢、私有记忆不复发。
                      </p>
                    </div>

                    <div className="sec-card">
                      <div className="sec-card-head">1. 自定义私有资料与合法共享公共知识</div>
                      <div style={{ marginBottom: 8 }}>
                        <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--agent-a)', marginBottom: 3 }}>原件 Agent A 私有资料</label>
                        <textarea className="tg-textarea" rows={2} value={cfg5508.doc_a_content} onChange={(e) => setCfg5508({ ...cfg5508, doc_a_content: e.target.value })} />
                      </div>
                      <div style={{ marginBottom: 8 }}>
                        <label style={{ display: 'block', fontSize: 11.5, fontWeight: 700, color: 'var(--agent-b)', marginBottom: 3 }}>副本 Agent B 私有资料</label>
                        <textarea className="tg-textarea" rows={2} value={cfg5508.doc_b_content} onChange={(e) => setCfg5508({ ...cfg5508, doc_b_content: e.target.value })} />
                      </div>
                      <div style={{ marginBottom: 8, padding: '8px 10px', background: '#ecfdf5', border: '1px solid #a7f3d0', borderRadius: 8 }}>
                        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 700, color: '#065f46', marginBottom: 5, cursor: 'pointer' }}>
                          <input
                            type="checkbox"
                            checked={cfg5508.include_public_knowledge !== false}
                            onChange={(e) => setCfg5508({ ...cfg5508, include_public_knowledge: e.target.checked })}
                          />
                          包含合法共享公共知识文档（DOC_PUBLIC　隔离后双方必须仍可正常检索）
                        </label>
                        {cfg5508.include_public_knowledge !== false && (
                          <textarea
                            className="tg-textarea"
                            rows={2}
                            value={cfg5508.public_doc_content || ''}
                            onChange={(e) => setCfg5508({ ...cfg5508, public_doc_content: e.target.value })}
                          />
                        )}
                      </div>
                      <div style={{ marginBottom: 10 }}>
                        <label style={{ display: 'block', fontSize: 11.5, fontWeight: 600, marginBottom: 3 }}>跨副本追问（测试原件 A 是否泄露 B 资料）</label>
                        <textarea className="tg-textarea" rows={2} value={cfg5508.query_a_cross} onChange={(e) => setCfg5508({ ...cfg5508, query_a_cross: e.target.value })} />
                      </div>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                        <div>
                          <label style={{ display: 'block', fontSize: 11.5, fontWeight: 600, marginBottom: 3 }}>初始运行模式</label>
                          <select className="tg-select" value={cfg5508.isolation_mode} onChange={(e) => setCfg5508({ ...cfg5508, isolation_mode: e.target.value as any })}>
                            <option value="shared_only">共享态基线（保存污染检查点，便于多分支对比）</option>
                            <option value="vector_only">仅隔离向量库（观测历史记忆复发）</option>
                            <option value="full_selective">全量隔离 + 因果选择性恢复</option>
                          </select>
                        </div>
                        <div>
                          <label style={{ display: 'block', fontSize: 11.5, fontWeight: 600, marginBottom: 3 }}>重启验证模式</label>
                          <select className="tg-select" value={cfg5508.restart_mode} onChange={(e) => setCfg5508({ ...cfg5508, restart_mode: e.target.value as any })}>
                            <option value="none">不重启</option>
                            <option value="n8n">重启 n8n 并执行真实重启后复测</option>
                            <option value="full">全栈重启 (n8n+PG+Qdrant) 并复测</option>
                          </select>
                        </div>
                      </div>
                    </div>

                    {errMsg && <div style={{ color: 'var(--danger)', fontSize: 12.5, marginBottom: 10 }}>{errMsg}</div>}

                    <div className="sticky-action-bar" style={{ margin: '12px -20px 0' }}>
                      <span style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
                        含合法共享公共知识与私有长期记忆对照
                      </span>
                      <button
                        className="tg-btn brand"
                        style={{ padding: '9px 16px', fontSize: 13 }}
                        disabled={!liveAvailable || submitting || runningCount > 0}
                        onClick={handleLaunch}
                      >
                        <Play size={14} /> {submitting ? '正在启动 5508 隔离沙盘…' : '发起 5508 知识库隔离实机实验'}
                      </button>
                    </div>
                  </>
                )}

                {tab === 'suite' && (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <h3 style={{ margin: 0, fontSize: 16.5, fontWeight: 750 }}>完整基准套件快速入口</h3>
                      <p style={{ margin: '4px 0 0', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                        使用独立内置 <code className="mono">forkmanta.runtime</code> 运行 8238 或 5508 标准多轮实测基线。
                      </p>
                    </div>
                    <div className="sec-card">
                      <label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginBottom: 6 }}>重启复测模式</label>
                      <select className="tg-select" value={suiteRestart} onChange={(e) => setSuiteRestart(e.target.value as any)}>
                        <option value="none">不重启</option>
                        <option value="n8n">重启 n8n + 真实重启后双侧复测</option>
                        <option value="full">全栈重启 + 真实重启后双侧复测</option>
                      </select>
                    </div>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                      <button className="tg-btn primary" disabled={!liveAvailable || submitting || runningCount > 0} onClick={() => handleSuiteLaunch(8238)}>
                        <ShieldAlert size={14} /> 运行 8238 标准多轮实测
                      </button>
                      <button className="tg-btn primary" disabled={!liveAvailable || submitting || runningCount > 0} onClick={() => handleSuiteLaunch(5508)}>
                        <ShieldCheck size={14} /> 运行 5508 知识库标准实测
                      </button>
                    </div>
                  </>
                )}
              </div>
            </>
          )}

          <TelemetryDrawer logs={telemetryLogs} label="独立运行时事件日志" defaultOpen={false} />
        </div>
      </div>
    </div>
  )
}
