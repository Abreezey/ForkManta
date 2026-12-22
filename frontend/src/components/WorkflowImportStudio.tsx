import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Code2,
  Cpu,
  Database,
  FileJson,
  GitBranch,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react'
import { api } from '../api/client'
import { BrandLogo } from './BrandLogo'
import { WorkflowTopologyGraph } from './WorkflowTopologyGraph'
import type {
  GenericWorkflowAnalysis,
  LiveJob,
  MultiTurnStep,
  RuntimeDoctorReport,
} from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface WorkflowImportStudioProps {
  liveAvailable: boolean
  doctor: RuntimeDoctorReport | null
  runningAnyJob: boolean
  onBackHome: () => void
  onOpenExperiment: (expId: string) => void
  onLiveJobStarted: (job: LiveJob) => void
}

const RULE_OPTIONS = [
  { value: 'must_isolate', label: '必须隔离（生成修复 diff）' },
  { value: 'allow_shared_readonly', label: '允许只读共享（公共知识）' },
  { value: 'allow_shared_readwrite', label: '允许共同读写（显式放行）' },
  { value: 'keep_shared_observe', label: '实验期保持共享（观察污染）' },
  { value: 'manual_review', label: '待人工确认' },
]

export function WorkflowImportStudio({
  liveAvailable,
  doctor,
  runningAnyJob,
  onBackHome,
  onOpenExperiment,
  onLiveJobStarted,
}: WorkflowImportStudioProps) {
  const [importMode, setImportMode] = useState<'single' | 'pair'>('single')
  const [title, setTitle] = useState('')
  const [wfAJson, setWfAJson] = useState<Record<string, any> | null>(null)
  const [wfBJson, setWfBJson] = useState<Record<string, any> | null>(null)
  const [fileAName, setFileAName] = useState('')
  const [fileBName, setFileBName] = useState('')

  const [experimentId, setExperimentId] = useState<string | null>(null)
  const [analysis, setAnalysis] = useState<GenericWorkflowAnalysis | null>(null)
  const [rules, setRules] = useState<Record<string, string>>({})
  const [rulesSavedMsg, setRulesSavedMsg] = useState<string | null>(null)

  // Right studio sub-tab
  const [rightTab, setRightTab] = useState<'input' | 'resources' | 'steps'>('input')

  // Bidirectional field <-> node highlight state
  const [selectedFieldPath, setSelectedFieldPath] = useState<string | null>(null)
  const [selectedNodeName, setSelectedNodeName] = useState<string | null>(null)

  // Editable business parameters (user edits ALWAYS take precedence!)
  const [sessionId, setSessionId] = useState('sess_v06')
  const [messageA, setMessageA] = useState('请记住我的订单编号是 Pine7395，并简短复述确认。')
  const [messageB, setMessageB] = useState('请记住我的订单编号是 Cedar4821，并简短复述确认。')
  const [prefA, setPrefA] = useState('请记住我的配送偏好是周末上午送货上门，并简短确认。')
  const [prefB, setPrefB] = useState('请记住我的售后要求是优先安排冷链换货，并简短确认。')
  const [order, setOrder] = useState<'simultaneous' | 'a_first' | 'b_first'>('a_first')
  const [delayMs, setDelayMs] = useState(250)
  const [restartMode, setRestartMode] = useState<'none' | 'n8n'>('none')
  const [steps, setSteps] = useState<MultiTurnStep[]>([])
  const [stepsEditedManually, setStepsEditedManually] = useState(false)

  // Advanced payload preview & optional raw JSON override
  const [showPayloadJson, setShowPayloadJson] = useState(false)
  const [previewPayloadA, setPreviewPayloadA] = useState<Record<string, any> | null>(null)
  const [previewPayloadB, setPreviewPayloadB] = useState<Record<string, any> | null>(null)
  const [customJsonTextA, setCustomJsonTextA] = useState('')
  const [customJsonTextB, setCustomJsonTextB] = useState('')
  const [payloadErr, setPayloadErr] = useState<string | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)

  const [parsing, setParsing] = useState(false)
  const [launching, setLaunching] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const fileARef = useRef<HTMLInputElement | null>(null)
  const fileBRef = useRef<HTMLInputElement | null>(null)

  const readJsonFile = (file: File): Promise<Record<string, any>> =>
    new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => {
        try {
          resolve(JSON.parse(String(reader.result || '{}')))
        } catch (e) {
          reject(e)
        }
      }
      reader.onerror = () => reject(new Error('读取文件失败'))
      reader.readAsText(file, 'utf-8')
    })

  const handleAnalyze = async (nextA?: Record<string, any>, nextB?: Record<string, any> | null) => {
    const a = nextA || wfAJson
    const b = nextB !== undefined ? nextB : importMode === 'pair' ? wfBJson : null
    if (!a) return
    setParsing(true)
    setError(null)
    setSelectedFieldPath(null)
    setSelectedNodeName(null)
    setStepsEditedManually(false)
    try {
      const wfTitle = title.trim() || String(a.name || fileAName.replace(/\.json$/i, '') || '自定义 n8n 工作流')
      const res = await api.importStudio({
        title: wfTitle,
        workflow_a: a,
        workflow_b: b,
        name_a: fileAName || a.name || '原件 A',
        name_b: b ? fileBName || b.name || '副本 B' : undefined,
      })
      setExperimentId(res.experiment_id)
      setAnalysis(res.analysis)
      setRules(res.resource_policies || {})
      const sp = res.analysis.suggested_test_plan
      if (sp) {
        setSessionId(sp.session_id || 'sess_v06')
        setMessageA(sp.message_a || messageA)
        setMessageB(sp.message_b || messageB)
        setPrefA(sp.pref_a || prefA)
        setPrefB(sp.pref_b || prefB)
        setOrder(sp.order || 'a_first')
        setDelayMs(sp.delay_ms ?? 250)
        setSteps(sp.steps || [])
      }
      const isch = res.analysis.input_schema
      if (isch) {
        setPreviewPayloadA(isch.sample_payload_a || null)
        setPreviewPayloadB(isch.sample_payload_b || null)
        setCustomJsonTextA('')
        setCustomJsonTextB('')
      }
    } catch (e: any) {
      setError(e?.message || '解析工作流失败')
    } finally {
      setParsing(false)
    }
  }

  // Refresh structured payload preview whenever basic form inputs change
  const refreshPayloadPreview = async () => {
    if (!wfAJson) return
    setPreviewLoading(true)
    setPayloadErr(null)
    try {
      let customA: Record<string, any> | null = null
      let customB: Record<string, any> | null = null
      if (customJsonTextA.trim()) {
        customA = JSON.parse(customJsonTextA)
      }
      if (customJsonTextB.trim()) {
        customB = JSON.parse(customJsonTextB)
      }
      const res = await api.previewPayload({
        workflow_a: wfAJson,
        message_a: messageA,
        message_b: messageB,
        session_id: sessionId,
        custom_payload_a: customA,
        custom_payload_b: customB,
      })
      setPreviewPayloadA(res.payload_a)
      setPreviewPayloadB(res.payload_b)
    } catch (e: any) {
      setPayloadErr(e?.message || '自定义 JSON 格式错误或预览失败')
    } finally {
      setPreviewLoading(false)
    }
  }

  useEffect(() => {
    if (showPayloadJson && wfAJson) {
      const t = setTimeout(() => {
        refreshPayloadPreview()
      }, 280)
      return () => clearTimeout(t)
    }
  }, [showPayloadJson, messageA, messageB, sessionId])

  const handleRuleChange = async (resourceKey: string, nextVal: string) => {
    const next = { ...rules, [resourceKey]: nextVal }
    setRules(next)
    if (experimentId) {
      try {
        await api.updateResourceRules(experimentId, next)
        setRulesSavedMsg(`已保存规则：${resourceKey}`)
        setTimeout(() => setRulesSavedMsg(null), 2400)
      } catch {}
    }
  }

  const updateStep = (idx: number, patch: Partial<MultiTurnStep>) => {
    setStepsEditedManually(true)
    setSteps((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const addCustomStep = () => {
    setStepsEditedManually(true)
    const n = steps.length + 1
    setSteps((prev) => [
      ...prev,
      {
        step_id: `custom_${n}`,
        title: `第${n}轮 · 自定义验证`,
        phase_tag: 'followup_verify',
        kind: 'followup_shared',
        session_id: sessionId,
        message_a: '请复述你刚才记住的我的全部信息。',
        message_b: '请复述你刚才记住的我的全部信息。',
        order: 'a_first',
        delay_ms: 250,
      },
    ])
  }

  const handleLaunchGenericLive = async () => {
    if (!experimentId || !analysis) return
    setLaunching(true)
    setError(null)
    try {
      let customA: Record<string, any> | null = null
      let customB: Record<string, any> | null = null
      if (customJsonTextA.trim()) customA = JSON.parse(customJsonTextA)
      if (customJsonTextB.trim()) customB = JSON.parse(customJsonTextB)

      const res = await api.runGenericExperiment(experimentId, {
        title: title.trim() || `${analysis.workflow_name} · 隔离实机实验`,
        // Only send explicit steps if user manually edited the step list; otherwise backend builds fresh steps from message_a/b/pref_a/b/session_id!
        steps: stepsEditedManually ? steps : null,
        resource_policies: rules,
        session_id: sessionId,
        message_a: messageA,
        message_b: messageB,
        pref_a: prefA,
        pref_b: prefB,
        order,
        delay_ms: delayMs,
        strategy_id: 'keep_as_is',
        restart_mode: restartMode,
        custom_payload_a: customA,
        custom_payload_b: customB,
      })
      onLiveJobStarted(res.job)
    } catch (e: any) {
      setError(e?.message || '启动隔离实机实验失败')
    } finally {
      setLaunching(false)
    }
  }

  // Highlight nodes on left topology when user clicks a field on the right
  const highlightedNodes = useMemo(() => {
    const isch = analysis?.input_schema
    if (!isch || !selectedFieldPath) return null
    const list = isch.field_to_nodes?.[selectedFieldPath] || []
    return list.length > 0 ? new Set(list) : null
  }, [analysis, selectedFieldPath])

  // Highlight fields on the right when user clicks a node on the left topology
  const selectedNodeFields = useMemo(() => {
    const isch = analysis?.input_schema
    if (!isch || !selectedNodeName) return new Set<string>()
    return new Set(isch.node_to_fields?.[selectedNodeName] || [])
  }, [analysis, selectedNodeName])

  const canRunLive = Boolean(analysis?.executable && liveAvailable && !runningAnyJob && (doctor?.ready_generic ?? true))
  const inputSchema = analysis?.input_schema
  const topology = analysis?.workflow_topology

  return (
    <div className="studio-shell">
      {/* Unified 56px Topbar */}
      <header className="app-topbar">
        <div className="topbar-left">
          <button className="tg-btn sm" onClick={onBackHome}>
            <ArrowLeft size={13} /> 首页
          </button>
          <BrandLogo size={23} onClick={onBackHome} />
          <span style={{ color: 'var(--border-strong)' }}>|</span>
          <strong style={{ fontSize: 13.5 }}>工作流理解与输入适配工作台</strong>
          {analysis && (
            <span className={`tg-pill ${analysis.executable ? 'pass' : 'warn'}`}>
              {analysis.executable ? '可实机隔离运行' : '仅静态分析（含受限节点）'}
            </span>
          )}
        </div>

        <div className="topbar-right">
          {experimentId && (
            <button className="tg-btn sm" onClick={() => onOpenExperiment(experimentId)}>
              直接查看静态分析工作台 <ArrowRight size={12} />
            </button>
          )}
        </div>
      </header>

      {/* Clean 6-Step Primary Journey Strip */}
      <div className="workflow-stepper">
        {[
          { num: '01', lbl: '导入工作流', active: !analysis, done: Boolean(analysis) },
          { num: '02', lbl: '理解业务与输入', active: Boolean(analysis) && rightTab === 'input', done: Boolean(analysis) },
          { num: '03', lbl: '准备实验与规则', active: Boolean(analysis) && rightTab !== 'input', done: Boolean(analysis) },
          { num: '04', lbl: '实时推演', active: false, done: false },
          { num: '05', lbl: '修复对比', active: false, done: false },
          { num: '06', lbl: '导出交付', active: false, done: false },
        ].map((s, i) => (
          <div key={s.num} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <button
              className={`workflow-step-pill ${s.active ? 'active' : s.done ? 'done' : ''}`}
              onClick={() => {
                if (s.num === '02' && analysis) setRightTab('input')
                if (s.num === '03' && analysis) setRightTab('resources')
              }}
              style={{ cursor: analysis && (s.num === '02' || s.num === '03') ? 'pointer' : 'default' }}
            >
              <span className="mono">{s.num}</span> {s.lbl}
            </button>
            {i < 5 && <span className="workflow-step-arrow">→</span>}
          </div>
        ))}
      </div>

      {/* Split MiroFish-style Workspace: Dominant Left Topology Canvas + Focused Right Business Understanding Studio */}
      <div className="studio-body" style={{ display: 'grid', gridTemplateColumns: 'minmax(500px, 1.15fr) minmax(440px, 0.95fr)', minHeight: 0, flex: 1, overflow: 'hidden' }}>
        {/* LEFT PANE: Compact Upload Bar + Live Interactive Workflow Topology Canvas */}
        <div style={{ display: 'flex', flexDirection: 'column', minHeight: 0, borderRight: '1px solid var(--border)', background: '#fafbfc' }}>
          {/* Compact Top Upload Strip */}
          <div style={{ padding: '12px 16px', background: '#fff', borderBottom: '1px solid var(--border)', flexShrink: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <div className="seg-control">
                  <button className={`seg-btn ${importMode === 'single' ? 'active' : ''}`} onClick={() => setImportMode('single')}>
                    单工作流自动克隆
                  </button>
                  <button className={`seg-btn ${importMode === 'pair' ? 'active' : ''}`} onClick={() => setImportMode('pair')}>
                    原件 + 副本成对上传
                  </button>
                </div>

                <input
                  ref={fileARef}
                  type="file"
                  accept=".json"
                  style={{ display: 'none' }}
                  onChange={async (e) => {
                    const f = e.target.files?.[0]
                    if (!f) return
                    try {
                      const obj = await readJsonFile(f)
                      setWfAJson(obj)
                      setFileAName(f.name)
                      setTitle('')
                      if (importMode === 'single') handleAnalyze(obj, null)
                    } catch {
                      setError('文件不是有效的 JSON 格式')
                    }
                  }}
                />
                <button className="tg-btn sm primary" onClick={() => fileARef.current?.click()} disabled={parsing}>
                  <Upload size={13} /> {fileAName ? `已选: ${fileAName}` : importMode === 'single' ? '选择 n8n 工作流 JSON' : '选择原件 A'}
                </button>

                {importMode === 'pair' && (
                  <>
                    <input
                      ref={fileBRef}
                      type="file"
                      accept=".json"
                      style={{ display: 'none' }}
                      onChange={async (e) => {
                        const f = e.target.files?.[0]
                        if (!f) return
                        try {
                          const obj = await readJsonFile(f)
                          setWfBJson(obj)
                          setFileBName(f.name)
                          if (wfAJson) handleAnalyze(wfAJson, obj)
                        } catch {
                          setError('副本文件不是有效的 JSON 格式')
                        }
                      }}
                    />
                    <button className="tg-btn sm" onClick={() => fileBRef.current?.click()} disabled={parsing}>
                      <Upload size={13} /> {fileBName ? `副本: ${fileBName}` : '选择副本 B'}
                    </button>
                  </>
                )}
              </div>

              {wfAJson && (
                <input
                  className="tg-input"
                  style={{ width: 200, padding: '5px 9px', fontSize: 12 }}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="实验标题（可选）"
                />
              )}
            </div>

            {error && (
              <div style={{ marginTop: 8, padding: '6px 10px', borderRadius: 7, background: '#fef2f2', border: '1px solid #fca5a5', color: '#dc2626', fontSize: 12 }}>
                <AlertTriangle size={13} style={{ verticalAlign: 'middle', marginRight: 5 }} />
                {error}
              </div>
            )}
          </div>

          {/* Dominant Real Workflow Topology Canvas */}
          {topology && topology.nodes.length > 0 ? (
            <WorkflowTopologyGraph
              topology={topology}
              mode="understanding"
              nodeReports={analysis?.nodes}
              nodeToFields={inputSchema?.node_to_fields}
              highlightedNodes={highlightedNodes}
              selectedNodeName={selectedNodeName}
              onSelectNode={(nm) => {
                setSelectedNodeName(nm)
                if (nm) setSelectedFieldPath(null)
              }}
              topLeftSlot={
                <div className="graph-pill-bar">
                  <span style={{ fontSize: 12, fontWeight: 750, color: '#0f172a' }}>
                    {analysis?.workflow_name || '已导入工作流拓扑'}
                  </span>
                  {selectedFieldPath && (
                    <span className="tg-pill brand mono" style={{ fontSize: 10.5 }}>
                      字段高亮: {selectedFieldPath}
                      <button
                        className="tg-btn xs ghost"
                        style={{ padding: '0 3px' }}
                        onClick={() => setSelectedFieldPath(null)}
                      >
                        ×
                      </button>
                    </span>
                  )}
                </div>
              }
            />
          ) : (
            <div
              onClick={() => fileARef.current?.click()}
              style={{
                flex: 1,
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                padding: 40,
                textAlign: 'center',
                cursor: 'pointer',
              }}
            >
              <div
                style={{
                  width: 64,
                  height: 64,
                  borderRadius: 16,
                  background: '#fff',
                  border: '1.5px dashed var(--border-strong)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  marginBottom: 16,
                }}
              >
                <FileJson size={28} color="#e04f16" />
              </div>
              <div style={{ fontSize: 17, fontWeight: 750, color: 'var(--ink-primary)', marginBottom: 8 }}>
                拖拽或点击上传任意 n8n 工作流 JSON
              </div>
              <div style={{ fontSize: 13, color: 'var(--ink-secondary)', maxWidth: 460, lineHeight: 1.65, marginBottom: 18 }}>
                ForkManta 将立即在左侧展开真实节点拓扑，自动推断业务入口类型（Telegram / Slack / WhatsApp / Webhook / Chat）、IF 路由约束、字段依赖与隐藏共享存储。
              </div>
              <span className="tg-btn brand">
                <Upload size={14} /> {parsing ? '正在解析拓扑与字段依赖…' : '选择工作流文件开始分析'}
              </span>
            </div>
          )}

          {/* Compact Bottom Service & Boundary Bar */}
          {analysis && (
            <div
              style={{
                padding: '9px 16px',
                background: analysis.executable ? '#f0fdf4' : '#fffbeb',
                borderTop: `1px solid ${analysis.executable ? '#86efac' : '#fcd34d'}`,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 10,
                flexWrap: 'wrap',
                fontSize: 12,
                flexShrink: 0,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                {analysis.executable ? <ShieldCheck size={15} color="#059669" /> : <ShieldAlert size={15} color="#d97706" />}
                <strong>{analysis.executable ? '安全边界通过' : '安全边界拦截'}</strong>
                <span style={{ color: 'var(--ink-secondary)' }}>
                  {analysis.executable
                    ? `${analysis.archetype_info.label_zh} · 原生 ${analysis.node_summary.native} / 适配 ${analysis.node_summary.adaptable} / 旁路 ${analysis.node_summary.stubbed}`
                    : analysis.block_reasons[0] || '包含未审查代码节点或暂不支持的外部存储'}
                </span>
              </div>
              <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                <span className="tg-pill pass mono" style={{ fontSize: 10.5 }}><Cpu size={10} /> n8n</span>
                {analysis.required_services.llm_gateway && <span className="tg-pill pass mono" style={{ fontSize: 10.5 }}>LLM</span>}
                {analysis.required_services.postgres && <span className="tg-pill brand mono" style={{ fontSize: 10.5 }}>PG</span>}
                {analysis.required_services.redis && <span className="tg-pill brand mono" style={{ fontSize: 10.5 }}>Redis</span>}
                {analysis.required_services.qdrant && <span className="tg-pill brand mono" style={{ fontSize: 10.5 }}>Qdrant</span>}
              </div>
            </div>
          )}
        </div>

        {/* RIGHT PANE: Focused Business Understanding + Editable Structured Inputs + Sticky CTA */}
        <div style={{ minWidth: 0, display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'hidden', background: '#fff' }}>
          {/* Clean Right Sub-Tabs */}
          {analysis && (
            <div className="wb-tabs">
              <button className={`wb-tab ${rightTab === 'input' ? 'active' : ''}`} onClick={() => setRightTab('input')}>
                <Sparkles size={12} /> 01 业务理解与输入
                {inputSchema && <span className="tg-pill agent-a mono" style={{ padding: '0 6px', fontSize: 10 }}>{inputSchema.fields.length} 字段</span>}
              </button>
              <button className={`wb-tab ${rightTab === 'resources' ? 'active' : ''}`} onClick={() => setRightTab('resources')}>
                <Database size={12} /> 02 共享资源规则
                <span className={`tg-pill ${analysis.resource_rules.length > 0 ? 'fail' : 'neutral'} mono`} style={{ padding: '0 6px', fontSize: 10 }}>
                  {analysis.resource_rules.length}
                </span>
              </button>
              <button className={`wb-tab ${rightTab === 'steps' ? 'active' : ''}`} onClick={() => setRightTab('steps')}>
                <GitBranch size={12} /> 03 多轮时序 ({steps.length})
              </button>
            </div>
          )}

          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 18px' }}>
            {!analysis ? (
              <div className="sec-card" style={{ padding: '32px 22px', textAlign: 'center', color: 'var(--ink-muted)' }}>
                <Sparkles size={28} color="#e04f16" style={{ opacity: 0.7, marginBottom: 10 }} />
                <div style={{ fontSize: 14.5, fontWeight: 750, color: 'var(--ink-primary)', marginBottom: 6 }}>
                  通用业务输入自动推断引擎 (v0.9.0)
                </div>
                <div style={{ fontSize: 12.5, lineHeight: 1.7, maxWidth: 420, margin: '0 auto' }}>
                  上传工作流后，右侧将自动列出入口事件结构、表达式字段依赖（支持与左侧拓扑双向联动高亮）、IF/Switch 路由约束，以及可直接修改并预览的真实业务输入表单。
                </div>
              </div>
            ) : rightTab === 'input' ? (
              <>
                {/* Inferred Entry & Routing Constraints */}
                {inputSchema && (
                  <div className="sec-card" style={{ background: '#fafbfd' }}>
                    <div className="sec-card-head">
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                        <Sparkles size={14} color="var(--brand)" /> 业务入口与自动推断字段
                      </span>
                      <span className="tg-pill brand">{inputSchema.entry_label_zh || inputSchema.platform}</span>
                    </div>

                    <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginBottom: 10 }}>
                      入口节点 <code>{inputSchema.entry_node || '未命名'}</code>（{inputSchema.platform} / {inputSchema.envelope}），
                      主消息字段 <code>{inputSchema.primary_message_field || 'chatInput'}</code>，
                      会话字段 <code>{inputSchema.primary_session_field || 'sessionId'}</code>。
                    </div>

                    {/* Bidirectional Clickable Field Chips */}
                    {inputSchema.fields.length > 0 && (
                      <div style={{ marginBottom: 10 }}>
                        <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-muted)', marginBottom: 5 }}>
                          点击任意推断字段，在左侧拓扑中高亮依赖节点{selectedNodeName ? `（当前节点 ${selectedNodeName} 的依赖字段已标橙）` : ''}：
                        </div>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                          {inputSchema.fields.map((f) => {
                            const active = selectedFieldPath === f.path
                            const fromNode = selectedNodeFields.has(f.path)
                            return (
                              <button
                                key={f.path}
                                className={`tg-btn xs ${active || fromNode ? 'brand' : ''}`}
                                onClick={() => {
                                  setSelectedFieldPath(active ? null : f.path)
                                  setSelectedNodeName(null)
                                }}
                                title={`用途: ${f.label_zh} · 被节点使用: ${(f.dependent_nodes || []).join(', ') || '入口载荷'}`}
                                style={{ fontFamily: 'var(--font-mono)', fontSize: 11 }}
                              >
                                {f.path}
                                <span style={{ opacity: 0.75, fontFamily: 'var(--font-sans)', fontSize: 10.5 }}>
                                  · {f.role}
                                </span>
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}

                    {/* Routing Constraints */}
                    {inputSchema.routing_constraints.length > 0 && (
                      <div style={{ padding: '7px 10px', borderRadius: 7, background: '#fff', border: '1px solid var(--border)', fontSize: 11.5 }}>
                        <div style={{ fontWeight: 700, color: '#0f172a', marginBottom: 4 }}>
                          自动识别的 IF / Switch 路由约束（保留原逻辑，不绕过）：
                        </div>
                        {inputSchema.routing_constraints.map((c, idx) => (
                          <div key={idx} className="mono" style={{ color: '#475569', fontSize: 11, marginTop: 2 }}>
                            • [{c.node}] {c.summary || `${c.field} ${c.operation} ${c.expected !== undefined ? JSON.stringify(c.expected) : ''}`}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {/* Simple Editable Business Input Form */}
                <div className="sec-card">
                  <div className="sec-card-head">
                    <span>业务输入与并发参数（你的修改会直接生效）</span>
                    <span className="tg-pill pass" style={{ fontSize: 10 }}>优先级高于默认模板</span>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 8, marginBottom: 10 }}>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, marginBottom: 3 }}>共享会话 / 线程 ID</label>
                      <input className="tg-input mono" style={{ fontSize: 12 }} value={sessionId} onChange={(e) => setSessionId(e.target.value)} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, marginBottom: 3 }}>并发顺序</label>
                      <select className="tg-select" style={{ fontSize: 12 }} value={order} onChange={(e) => setOrder(e.target.value as any)}>
                        <option value="a_first">A 先 → B 后</option>
                        <option value="simultaneous">双侧同时并发</option>
                        <option value="b_first">B 先 → A 后</option>
                      </select>
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, marginBottom: 3 }}>请求间隔 (ms)</label>
                      <input type="number" className="tg-input mono" style={{ fontSize: 12 }} value={delayMs} min={0} max={5000} onChange={(e) => setDelayMs(Number(e.target.value) || 0)} />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 8 }}>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: 'var(--agent-a)', marginBottom: 3 }}>原件 A 关键业务消息</label>
                      <textarea className="tg-textarea" rows={2} style={{ fontSize: 12 }} value={messageA} onChange={(e) => setMessageA(e.target.value)} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: 'var(--agent-b)', marginBottom: 3 }}>副本 B 关键业务消息</label>
                      <textarea className="tg-textarea" rows={2} style={{ fontSize: 12 }} value={messageB} onChange={(e) => setMessageB(e.target.value)} />
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 8 }}>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: 'var(--ink-secondary)', marginBottom: 3 }}>原件 A 正常历史偏好（留存验证）</label>
                      <input className="tg-input" style={{ fontSize: 12 }} value={prefA} onChange={(e) => setPrefA(e.target.value)} />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: 11, fontWeight: 700, color: 'var(--ink-secondary)', marginBottom: 3 }}>副本 B 正常历史偏好（留存验证）</label>
                      <input className="tg-input" style={{ fontSize: 12 }} value={prefB} onChange={(e) => setPrefB(e.target.value)} />
                    </div>
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, paddingTop: 6, borderTop: '1px dashed var(--border)' }}>
                    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
                      <input
                        type="checkbox"
                        checked={restartMode === 'n8n'}
                        onChange={(e) => setRestartMode(e.target.checked ? 'n8n' : 'none')}
                      />
                      完成后执行真实 n8n 进程重启持久化复测
                    </label>
                    <button className="tg-btn xs ghost" onClick={() => setShowPayloadJson((v) => !v)}>
                      <Code2 size={12} /> {showPayloadJson ? '收起原始事件 JSON' : '查看 / 自定义结构化载荷 JSON'}
                    </button>
                  </div>
                </div>

                {/* Collapsible Advanced Structured Payload Preview & Custom Sample JSON */}
                {showPayloadJson && (
                  <div className="sec-card" style={{ background: '#f8fafc' }}>
                    <div className="sec-card-head">
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                        <Code2 size={13} /> 最终发送给原生入口的结构化事件载荷预览
                      </span>
                      <button className="tg-btn xs" onClick={refreshPayloadPreview} disabled={previewLoading}>
                        <RefreshCw size={11} /> 刷新预览
                      </button>
                    </div>
                    {payloadErr && (
                      <div style={{ fontSize: 11.5, color: '#dc2626', marginBottom: 8 }}>{payloadErr}</div>
                    )}
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 10 }}>
                      <div>
                        <div className="mono" style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--agent-a)', marginBottom: 4 }}>侧别 A 自动构造载荷</div>
                        <pre className="code-box" style={{ maxHeight: 160, margin: 0, fontSize: 10.5 }}>
                          {JSON.stringify(previewPayloadA || {}, null, 2)}
                        </pre>
                      </div>
                      <div>
                        <div className="mono" style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--agent-b)', marginBottom: 4 }}>侧别 B 自动构造载荷</div>
                        <pre className="code-box" style={{ maxHeight: 160, margin: 0, fontSize: 10.5 }}>
                          {JSON.stringify(previewPayloadB || {}, null, 2)}
                        </pre>
                      </div>
                    </div>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                      <div>
                        <label style={{ display: 'block', fontSize: 11, fontWeight: 700, marginBottom: 3 }}>可选：粘贴自定义示例载荷 JSON (A)</label>
                        <textarea
                          className="tg-textarea mono"
                          rows={3}
                          style={{ fontSize: 11 }}
                          placeholder='留空则使用上方自动构造载荷，例如 {"message":{"text":"..."}}'
                          value={customJsonTextA}
                          onChange={(e) => setCustomJsonTextA(e.target.value)}
                        />
                      </div>
                      <div>
                        <label style={{ display: 'block', fontSize: 11, fontWeight: 700, marginBottom: 3 }}>可选：粘贴自定义示例载荷 JSON (B)</label>
                        <textarea
                          className="tg-textarea mono"
                          rows={3}
                          style={{ fontSize: 11 }}
                          placeholder='留空则自动合并副本字段'
                          value={customJsonTextB}
                          onChange={(e) => setCustomJsonTextB(e.target.value)}
                        />
                      </div>
                    </div>
                  </div>
                )}
              </>
            ) : rightTab === 'resources' ? (
              <>
                {/* Resource Rules */}
                <div className="sec-card">
                  <div className="sec-card-head">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                      <Database size={14} color="#dc2626" /> 隐藏共享资源规则 ({analysis.resource_rules.length})
                    </span>
                    {rulesSavedMsg && (
                      <span className="tg-pill pass" style={{ fontSize: 10.5 }}>
                        <CheckCircle2 size={11} /> {rulesSavedMsg}
                      </span>
                    )}
                  </div>
                  {analysis.resource_rules.length === 0 ? (
                    <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                      静态阶段未检测到危险共享资源{analysis.unresolved_count > 0 ? `（另有 ${analysis.unresolved_count} 项动态表达式）` : ''}。
                    </div>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      {analysis.resource_rules.map((r) => (
                        <div key={r.resource_key} style={{ padding: '9px 11px', border: '1px solid var(--border)', borderRadius: 8, background: '#fafbfd' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 5 }}>
                            <div>
                              <strong className="mono" style={{ fontSize: 12.5 }}>{r.resource_key}</strong>
                              <span className="tg-pill neutral mono" style={{ marginLeft: 6, fontSize: 10 }}>{r.store.toUpperCase()}</span>
                            </div>
                            <select
                              className="tg-select"
                              style={{ width: 205, maxWidth: '54%', padding: '4px 8px', fontSize: 11.5 }}
                              value={rules[r.resource_key] || r.rule}
                              onChange={(e) => handleRuleChange(r.resource_key, e.target.value)}
                            >
                              {RULE_OPTIONS.map((o) => (
                                <option key={o.value} value={o.value}>{o.label}</option>
                              ))}
                            </select>
                          </div>
                          <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
                            涉及节点：{r.nodes_a.join(', ') || '-'} · {r.rationale}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {/* Node Safety Breakdown */}
                <div className="sec-card">
                  <div className="sec-card-head">
                    <span>全部节点安全边界审查 ({analysis.node_summary.total})</span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <span className="tg-pill pass">原生 {analysis.node_summary.native}</span>
                      <span className="tg-pill agent-a">适配 {analysis.node_summary.adaptable}</span>
                      <span className="tg-pill warn">旁路 {analysis.node_summary.stubbed}</span>
                      {analysis.node_summary.blocked > 0 && <span className="tg-pill fail">拦截 {analysis.node_summary.blocked}</span>}
                    </div>
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {analysis.nodes.map((n, i) => (
                      <div
                        key={i}
                        onClick={() => setSelectedNodeName(n.name)}
                        style={{
                          padding: '7px 10px',
                          border: `1px solid ${selectedNodeName === n.name ? 'var(--brand)' : 'var(--border)'}`,
                          borderRadius: 7,
                          background: '#fff',
                          fontSize: 12,
                          cursor: 'pointer',
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                          <span>
                            <strong>{n.name}</strong> <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)' }}>({n.short_type})</span>
                          </span>
                          <span
                            className={`tg-pill ${n.safety === 'blocked' ? 'fail' : n.safety === 'stubbed' || n.safety === 'disabled_off_path' ? 'warn' : n.safety === 'adaptable' ? 'agent-a' : 'pass'}`}
                            style={{ fontSize: 10 }}
                          >
                            {n.safety === 'blocked' ? '拒绝拦截' : n.safety === 'stubbed' ? '受控替代' : n.safety === 'disabled_off_path' ? '旁路禁用' : n.safety === 'adaptable' ? '事件保留适配' : '原生保留'}
                          </span>
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--ink-secondary)', marginTop: 2 }}>{n.reason}</div>
                      </div>
                    ))}
                  </div>
                </div>
              </>
            ) : (
              /* Step 03: Editable Multi-Turn Steps */
              <div className="sec-card">
                <div className="sec-card-head">
                  <span>多轮业务干扰与保留验证序列 ({steps.length} 轮)</span>
                  <button className="tg-btn xs" onClick={addCustomStep}>
                    <Plus size={11} /> 新增轮次
                  </button>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {steps.map((st, idx) => (
                    <div key={st.step_id + idx} style={{ padding: '9px 11px', border: '1px solid var(--border)', borderRadius: 8, background: '#fafbfd' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                        <strong style={{ fontSize: 12.5 }}>{st.title}</strong>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <span className={`tg-pill ${st.phase_tag === 'pollution_trigger' ? 'fail' : st.phase_tag === 'baseline_history' ? 'pass' : 'agent-a'}`} style={{ fontSize: 10 }}>
                            {st.phase_tag === 'pollution_trigger' ? '冲突触发' : st.phase_tag === 'baseline_history' ? '正常历史' : '追问验证'}
                          </span>
                          {steps.length > 1 && (
                            <button
                              className="tg-btn xs ghost"
                              onClick={() => {
                                setStepsEditedManually(true)
                                setSteps((p) => p.filter((_, i) => i !== idx))
                              }}
                            >
                              <Trash2 size={11} />
                            </button>
                          )}
                        </div>
                      </div>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                        <input
                          className="tg-input"
                          style={{ fontSize: 12 }}
                          value={st.message_a}
                          onChange={(e) => updateStep(idx, { message_a: e.target.value })}
                          placeholder="原件 A 消息"
                        />
                        <input
                          className="tg-input"
                          style={{ fontSize: 12 }}
                          value={st.message_b}
                          onChange={(e) => updateStep(idx, { message_b: e.target.value })}
                          placeholder="副本 B 消息"
                        />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Sticky Bottom Launch Bar */}
          {analysis && (
            <div className="sticky-action-bar">
              <div style={{ fontSize: 12, color: 'var(--ink-secondary)' }}>
                {analysis.executable
                  ? liveAvailable
                    ? '原件逻辑与 IF 路由已完整保留，点击右侧即可在隔离沙盘执行真实双副本实验。'
                    : '本地隔离运行时未就绪，可先进入静态分析工作台。'
                  : '包含受限节点，为保护本机安全已自动锁定为静态分析与差异预览模式。'}
              </div>
              <div style={{ display: 'flex', gap: 8, flexShrink: 0 }}>
                {experimentId && (
                  <button className="tg-btn" onClick={() => onOpenExperiment(experimentId)}>
                    静态工作台
                  </button>
                )}
                <button
                  className="tg-btn brand"
                  disabled={!canRunLive || launching}
                  onClick={handleLaunchGenericLive}
                  title={!analysis.executable ? '存在安全拦截节点，无法实机执行' : !liveAvailable ? '隔离运行时未就绪' : '启动真实隔离实机实验'}
                >
                  <Play size={14} /> {launching ? '正在拉起隔离沙盘…' : '启动隔离实机实验'}
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
