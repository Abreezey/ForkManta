import { useRef, useState } from 'react'
import {
  Activity,
  ArrowRight,
  Clock,
  FolderOpen,
  GitBranch,
  Link2,
  Play,
  Radio,
  ShieldCheck,
  Sliders,
  Sparkles,
  Upload,
} from 'lucide-react'
import { api } from '../api/client'
import { BrandLogo } from '../components/BrandLogo'
import { HeroRealStage } from '../components/HeroRealStage'
import type {
  ExperimentSummary,
  ExperienceMode,
  FeaturedCase,
  HeroRealStory,
  LiveJob,
  RuntimeDoctorReport,
  VerificationStatus,
} from '../types/forkmanta'
import { cleanText, safetyPillMeta } from '../utils/format'

interface HomeViewProps {
  heroStory: HeroRealStory | null
  cases: FeaturedCase[]
  experiments: ExperimentSummary[]
  jobs: LiveJob[]
  doctor: RuntimeDoctorReport | null
  lastExperimentId: string | null
  experienceMode: ExperienceMode
  onExperienceModeChange: (m: ExperienceMode) => void
  onOpenTaskTray: () => void
  onOpenSandbox: (tab: '8238' | '5508' | 'suite') => void
  onOpenImportStudio: () => void
  onOpenExperiment: (expId: string) => void
  onRefresh: () => void
}

function verPill(s: VerificationStatus) {
  if (s === 'PASS') return 'pass'
  if (s === 'FAIL') return 'fail'
  if (s === 'INSUFFICIENT_EVIDENCE') return 'warn'
  return 'neutral'
}

function verText(s: VerificationStatus) {
  if (s === 'PASS') return '四维 PASS'
  if (s === 'FAIL') return '存在失败'
  if (s === 'INSUFFICIENT_EVIDENCE') return '证据不足'
  return '尚未验证'
}

function modeText(m: string) {
  if (m === 'live_execution') return '实时实机'
  if (m === 'executed_branch') return '实测分支'
  if (m === 'static_analysis') return '静态分析'
  return '历史实录'
}

export function HomeView({
  heroStory,
  cases,
  experiments,
  jobs,
  doctor,
  lastExperimentId,
  experienceMode,
  onExperienceModeChange,
  onOpenTaskTray,
  onOpenSandbox,
  onOpenImportStudio,
  onOpenExperiment,
  onRefresh,
}: HomeViewProps) {
  const [consoleTab, setConsoleTab] = useState<'import' | 'n8n'>('import')
  const [importTitle, setImportTitle] = useState('自定义工作流副本安全分析')
  const [files, setFiles] = useState<File[]>([])
  const [dragging, setDragging] = useState(false)
  const [importing, setImporting] = useState(false)
  const [importError, setImportError] = useState<string | null>(null)

  const [n8nUrl, setN8nUrl] = useState('http://127.0.0.1:5678')
  const [n8nKey, setN8nKey] = useState('')
  const [n8nStatus, setN8nStatus] = useState<string | null>(null)
  const [n8nWorkflows, setN8nWorkflows] = useState<any[]>([])
  const [selectedN8nIds, setSelectedN8nIds] = useState<string[]>([])
  const [n8nLoading, setN8nLoading] = useState(false)

  const [archiveQuery, setArchiveQuery] = useState('')
  const [archiveFilter, setArchiveFilter] = useState<'all' | 'live' | 'leaked' | 'pass'>('all')
  const fileRef = useRef<HTMLInputElement | null>(null)

  const runningJobs = jobs.filter((j) => j.status === 'running' || j.status === 'paused')

  const handleImportSubmit = async () => {
    if (!files.length) return
    setImporting(true)
    setImportError(null)
    try {
      const res = await api.importFiles(files, importTitle.trim() || '导入工作流分析')
      setFiles([])
      onRefresh()
      onOpenExperiment(res.experiment_id)
    } catch (e: any) {
      setImportError(e?.message || '导入失败')
    } finally {
      setImporting(false)
    }
  }

  const handleN8nLoad = async () => {
    setN8nLoading(true)
    setN8nStatus(null)
    try {
      const res = await api.n8nWorkflows(n8nUrl.trim(), n8nKey.trim() || undefined)
      setN8nWorkflows(res.workflows || [])
      setN8nStatus(`只读连接成功（仅 GET）：发现 ${res.workflows?.length || 0} 个工作流`)
    } catch (e: any) {
      setN8nStatus(`连接失败：${e?.message}`)
      setN8nWorkflows([])
    } finally {
      setN8nLoading(false)
    }
  }

  const handleN8nImport = async () => {
    if (!selectedN8nIds.length) return
    setN8nLoading(true)
    try {
      const res = await api.n8nImport(n8nUrl.trim(), selectedN8nIds, n8nKey.trim() || undefined)
      onRefresh()
      onOpenExperiment(res.experiment_id)
    } catch (e: any) {
      setN8nStatus(`导入失败：${e?.message}`)
    } finally {
      setN8nLoading(false)
    }
  }

  const filteredExps = experiments.filter((e) => {
    if (archiveFilter === 'live' && e.reality_mode !== 'live_execution' && e.reality_mode !== 'executed_branch') return false
    if (archiveFilter === 'pass' && e.overall_status !== 'PASS') return false
    if (
      archiveFilter === 'leaked' &&
      e.safety_verdict !== 'output_leaked' &&
      e.safety_verdict !== 'context_contaminated' &&
      e.safety_verdict !== 'hijacked'
    ) {
      return false
    }
    if (archiveQuery.trim()) {
      const q = archiveQuery.toLowerCase()
      return (
        e.title.toLowerCase().includes(q) ||
        e.id.toLowerCase().includes(q) ||
        String(e.template_id || '').includes(q) ||
        String(e.safety_verdict || '').toLowerCase().includes(q)
      )
    }
    return true
  })

  return (
    <div className="home-page">
      {/* Crisp 56px Top Navigation Bar */}
      <header className="app-topbar" style={{ padding: '0 16px', gap: 10 }}>
        <div className="topbar-left" style={{ gap: 8 }}>
          <BrandLogo size={24} showVersion />
          {doctor && (
            <span
              className={`tg-pill ${doctor.ready_generic || doctor.ready_8238 ? 'pass' : 'neutral'} mono`}
              style={{ fontSize: 11, padding: '2px 7px' }}
              title={doctor.summary || '检查本地 n8n 运行环境 (forkmanta runtime doctor)'}
            >
              <Activity size={11} />
              {doctor.ready_generic
                ? '运行时就绪'
                : doctor.ready_8238
                  ? '运行时就绪 (8238)'
                  : '离线回放'}
            </span>
          )}
        </div>

        <div className="topbar-center" style={{ gap: 10, fontSize: 12.5, fontWeight: 600 }}>
          <button className="tg-btn xs ghost" onClick={onOpenImportStudio}>导入我的工作流</button>
          <button className="tg-btn xs ghost" onClick={() => onOpenSandbox('8238')}>多轮交互沙盘</button>
          <a href="#cases" style={{ color: 'var(--ink-secondary)', textDecoration: 'none' }}>实验案例</a>
          <a href="#archive" style={{ color: 'var(--ink-secondary)', textDecoration: 'none' }}>实验档案 ({experiments.length})</a>
        </div>

        <div className="topbar-right">
          <div className="seg-control">
            <button className={`seg-btn ${experienceMode === 'demo' ? 'active' : ''}`} onClick={() => onExperienceModeChange('demo')}>
              演示模式
            </button>
            <button className={`seg-btn ${experienceMode === 'pro' ? 'active' : ''}`} onClick={() => onExperienceModeChange('pro')}>
              专业模式
            </button>
          </div>

          <button className="tg-btn sm" onClick={onOpenTaskTray}>
            <Radio size={13} color={runningJobs.length > 0 ? '#e04f16' : '#64748b'} />
            {runningJobs.length > 0 ? `运行/暂停 (${runningJobs.length})` : `任务 (${jobs.length})`}
          </button>

          {lastExperimentId && (
            <button className="tg-btn sm primary" onClick={() => onOpenExperiment(lastExperimentId)}>
              继续上次实验
            </button>
          )}
        </div>
      </header>

      <main className="home-wrap">
        {/* Hero Stage: Editorial Left + 5-Beat Real Hidden-Memory-Leak Stage Right */}
        <section className="hero-stage">
          <div>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8, marginBottom: 14 }}>
              <span className="tg-pill brand mono">n8n WORKFLOW SECURITY</span>
              <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>污染溯源 / 反事实推演 / 修复验证</span>
            </div>

            <h1 className="hero-headline">
              你的 AI 已经回答正确了，
              <br />
              但其他用户的数据真的安全了吗？
            </h1>

            <p className="hero-sub">
              两个 n8n 工作流可能在读写同一份记忆。用 ForkManta 追踪一条订单怎样进入另一个用户的回答，再从同一节点比较修复方案，验证导出的工作流。
            </p>

            {/* Concrete Real-Case 3-Tier Security Boundary Callout (Explicitly marked as real case observation) */}
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
                gap: 8,
                marginBottom: 18,
                padding: '10px 12px',
                borderRadius: 10,
                background: '#f8fafc',
                border: '1px solid var(--border)',
              }}
            >
              <div>
                <div style={{ fontSize: 11, fontWeight: 750, color: '#2563eb' }}>目标一 · 业务恢复正确</div>
                <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 2 }}>实测案例中改动 <strong>1 条</strong> 记忆，答案即可答对</div>
              </div>
              <div>
                <div style={{ fontSize: 11, fontWeight: 750, color: '#0d9488' }}>目标二 · 上下文恢复干净</div>
                <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 2 }}>需再清理 <strong>第 2 条</strong> 派生确认，消除隐性上下文暴露</div>
              </div>
              <div>
                <div style={{ fontSize: 11, fontWeight: 750, color: '#059669' }}>目标三 · 权限恢复合规</div>
                <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 2 }}>还需纠正 <strong>第 3 条</strong> 未被读取的越权私有记忆</div>
              </div>
              <div style={{ gridColumn: '1 / -1', fontSize: 10.8, color: 'var(--ink-muted)', borderTop: '1px dashed var(--border)', paddingTop: 5 }}>
                注：以上 1/2/3 条分层结果来自真实 Slack 5749 隔离实验实录（非固定规律，不同工作流与历史状态由反事实重执行实测决定）。
              </div>
            </div>

            {/* Clean 3 Primary Entries (v0.9.2 simplified user onboarding) */}
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, marginBottom: 18 }}>
              <button className="tg-btn brand" style={{ padding: '10px 18px', fontSize: 14 }} onClick={onOpenImportStudio}>
                <Upload size={15} /> 导入工作流
              </button>
              <a href="#cases" className="tg-btn primary" style={{ textDecoration: 'none', padding: '10px 16px' }}>
                <Sparkles size={14} /> 体验真实污染案例
              </a>
              <a href="#archive" className="tg-btn" style={{ textDecoration: 'none', padding: '10px 15px' }}>
                <FolderOpen size={14} /> 打开历史实验 ({experiments.length})
              </a>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 12, fontSize: 12, color: 'var(--ink-muted)', flexWrap: 'wrap' }}>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <ShieldCheck size={14} color="#059669" /> 生产库默认禁写
              </span>
              <span>·</span>
              <span>无需模型密钥即可浏览真实污染与三层修复实录</span>
              <span>·</span>
              <span>支持本地隔离实机验证</span>
            </div>
          </div>

          <HeroRealStage
            story={heroStory}
            onOpenExperiment={onOpenExperiment}
            onOpenInteractive8238={() => onOpenSandbox('8238')}
          />
        </section>

        {/* 4 Real Competition Cases */}
        <section id="cases" className="home-section">
          <div className="section-eyebrow">REAL RECORDED INCIDENTS · 100% 真实运行产物驱动</div>
          <h2 className="section-title">副本安全实验案例</h2>
          <p className="section-desc">
            每个案例均来自真实 n8n + Redis / PostgreSQL / Qdrant + DeepSeek V4.1 Flash 执行实录，支持三层图谱下钻、污染溯源与多方案实机对比。
          </p>

          <div className="case-grid">
            {cases.map((c) => {
              const s = c.summary
              const safetyMeta = s?.safety_verdict ? safetyPillMeta(s.safety_verdict) : null
              return (
                <div key={c.case_key} className={`case-tile ${c.order === 1 ? 'primary-case' : ''}`}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <span className={`tg-pill ${c.order === 1 ? 'brand' : 'neutral'}`}>{c.badge}</span>
                    {s && (
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {safetyMeta && <span className={`tg-pill ${safetyMeta.cls}`}>{safetyMeta.label}</span>}
                        <span className={`tg-pill ${verPill(s.overall_status)}`}>{verText(s.overall_status)}</span>
                      </div>
                    )}
                  </div>

                  <div>
                    <h3 style={{ margin: '0 0 5px', fontSize: 17.5, fontWeight: 750 }}>{cleanText(c.title)}</h3>
                    <div style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>{cleanText(c.subtitle)}</div>
                  </div>

                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {c.tags.map((t) => (
                      <span
                        key={t}
                        className="mono"
                        style={{
                          fontSize: 11,
                          color: 'var(--ink-muted)',
                          background: 'var(--bg-subtle)',
                          border: '1px solid var(--border)',
                          borderRadius: 5,
                          padding: '2px 7px',
                        }}
                      >
                        {t}
                      </span>
                    ))}
                  </div>

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: 12, marginTop: 'auto', borderTop: '1px solid var(--border)' }}>
                    <div style={{ display: 'flex', gap: 5 }}>
                      {s &&
                        Object.entries(s.dimensions).map(([dk, dv]) => (
                          <span key={dk} className={`tg-pill ${verPill(dv)} mono`} style={{ fontSize: 10.5, padding: '1px 6px' }}>
                            {dk.slice(0, 3)}:{dv === 'PASS' ? '✓' : dv === 'FAIL' ? '✗' : '?'}
                          </span>
                        ))}
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      {c.live_template_id && (
                        <button className="tg-btn xs" onClick={() => onOpenSandbox(c.live_template_id === 5508 ? '5508' : '8238')}>
                          <Play size={11} /> 交互试跑
                        </button>
                      )}
                      <button
                        className={`tg-btn sm ${c.order === 1 ? 'brand' : 'primary'}`}
                        disabled={!c.experiment_id}
                        onClick={() => c.experiment_id && onOpenExperiment(c.experiment_id)}
                      >
                        进入工作台 <ArrowRight size={13} />
                      </button>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        </section>

        {/* Workflow Import & Read-Only n8n Connector */}
        <section id="import" className="home-section">
          <div style={{ display: 'grid', gridTemplateColumns: '0.88fr 1.12fr', gap: 36, alignItems: 'start' }}>
            <div>
              <div className="section-eyebrow">STATIC DISCOVERY & READ-ONLY INSPECTION</div>
              <h2 className="section-title">导入你的 n8n 工作流</h2>
              <p className="section-desc">
                无需提供数据库密码，也不执行任何未经审查的代码节点。支持单个工作流、原件+副本成对 JSON，或只读 HTTP GET 连接本地 n8n 实例。
              </p>

              <div className="sec-card" style={{ background: 'var(--bg-subtle)' }}>
                {[
                  ['01', '全生命周期安全判定', '同时核查首轮回复、后续追问、DeepSeek 原始输入上下文与重启后复测，彻底杜绝“表象正常”的漏判。'],
                  ['02', '历史检查点继承与真分支对比', '在污染前或污染后检查点分叉，同一套真实污染状态上对比 5 种修复方案（含污染后选择性恢复）。'],
                  ['03', '独立内置运行时', '运行 forkmanta runtime doctor 检查本机依赖，再启动隔离实验。'],
                ].map(([n, t, d]) => (
                  <div key={n} style={{ display: 'flex', gap: 12, padding: '9px 0', borderBottom: n !== '03' ? '1px dashed var(--border)' : 'none' }}>
                    <span className="mono" style={{ fontWeight: 750, color: 'var(--brand)', minWidth: 22 }}>{n}</span>
                    <div>
                      <div style={{ fontWeight: 700, fontSize: 13.5 }}>{t}</div>
                      <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginTop: 2 }}>{d}</div>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="studio-frame">
              <div className="studio-frame-inner">
                <div style={{ display: 'flex', borderBottom: '1px solid var(--border)', background: 'var(--bg-subtle)' }}>
                  <button
                    className="tg-btn ghost"
                    style={{
                      flex: 1,
                      borderRadius: 0,
                      borderBottom: consoleTab === 'import' ? '2px solid var(--brand)' : '2px solid transparent',
                      background: consoleTab === 'import' ? '#fff' : 'transparent',
                    }}
                    onClick={() => setConsoleTab('import')}
                  >
                    <Upload size={14} /> 拖拽导入工作流 JSON
                  </button>
                  <button
                    className="tg-btn ghost"
                    style={{
                      flex: 1,
                      borderRadius: 0,
                      borderBottom: consoleTab === 'n8n' ? '2px solid var(--brand)' : '2px solid transparent',
                      background: consoleTab === 'n8n' ? '#fff' : 'transparent',
                    }}
                    onClick={() => setConsoleTab('n8n')}
                  >
                    <Link2 size={14} /> 只读连接本地 n8n
                  </button>
                </div>

                <div style={{ padding: 20 }}>
                  {consoleTab === 'import' ? (
                    <>
                      <div style={{ marginBottom: 12 }}>
                        <label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginBottom: 5 }}>分析名称</label>
                        <input className="tg-input" value={importTitle} onChange={(e) => setImportTitle(e.target.value)} />
                      </div>
                      <div
                        onClick={() => fileRef.current?.click()}
                        onDragOver={(e) => {
                          e.preventDefault()
                          setDragging(true)
                        }}
                        onDragLeave={() => setDragging(false)}
                        onDrop={(e) => {
                          e.preventDefault()
                          setDragging(false)
                          const dropped = Array.from(e.dataTransfer.files).filter((f) => f.name.endsWith('.json'))
                          if (dropped.length) setFiles((prev) => [...prev, ...dropped])
                        }}
                        style={{
                          border: `1.5px dashed ${dragging ? 'var(--brand)' : 'var(--border-strong)'}`,
                          background: dragging ? 'var(--brand-soft)' : 'var(--bg-subtle)',
                          borderRadius: 9,
                          padding: '24px 18px',
                          textAlign: 'center',
                          cursor: 'pointer',
                        }}
                      >
                        <input
                          ref={fileRef}
                          type="file"
                          multiple
                          accept=".json"
                          style={{ display: 'none' }}
                          onChange={(e) => {
                            const picked = Array.from(e.target.files || [])
                            if (picked.length) setFiles((prev) => [...prev, ...picked])
                          }}
                        />
                        <Upload size={22} color="#64748b" style={{ marginBottom: 8 }} />
                        <div style={{ fontWeight: 650, fontSize: 13.5 }}>拖拽 n8n 工作流 JSON 到此处，或点击浏览</div>
                        <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 4 }}>
                          默认仅做静态结构分析，绝不自动执行未审查代码节点
                        </div>
                      </div>

                      {files.length > 0 && (
                        <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 5 }}>
                          {files.map((f, idx) => (
                            <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '5px 10px', background: 'var(--bg-subtle)', borderRadius: 6, fontSize: 12 }}>
                              <span className="mono">{f.name}</span>
                              <button className="tg-btn xs ghost" onClick={() => setFiles((p) => p.filter((_, i) => i !== idx))}>移除</button>
                            </div>
                          ))}
                        </div>
                      )}
                      {importError && <div style={{ color: 'var(--danger)', fontSize: 12, marginTop: 8 }}>{importError}</div>}
                      <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 14 }}>
                        <button className="tg-btn primary" disabled={!files.length || importing} onClick={handleImportSubmit}>
                          {importing ? '正在静态解析…' : '生成资源依赖图谱 →'}
                        </button>
                      </div>
                    </>
                  ) : (
                    <>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 10 }}>
                        <div>
                          <label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginBottom: 4 }}>n8n 实例地址</label>
                          <input className="tg-input mono" value={n8nUrl} onChange={(e) => setN8nUrl(e.target.value)} />
                        </div>
                        <div>
                          <label style={{ display: 'block', fontSize: 12, fontWeight: 600, marginBottom: 4 }}>API Key（可选）</label>
                          <input className="tg-input mono" type="password" value={n8nKey} onChange={(e) => setN8nKey(e.target.value)} />
                        </div>
                      </div>
                      <button className="tg-btn sm" disabled={n8nLoading} onClick={handleN8nLoad}>
                        {n8nLoading ? '连接中…' : '只读拉取工作流列表 (HTTP GET)'}
                      </button>
                      {n8nStatus && <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 8 }}>{n8nStatus}</div>}
                      {n8nWorkflows.length > 0 && (
                        <div style={{ marginTop: 10 }}>
                          <div style={{ maxHeight: 160, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 5, marginBottom: 10 }}>
                            {n8nWorkflows.map((w) => {
                              const checked = selectedN8nIds.includes(w.id)
                              return (
                                <label key={w.id} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 9px', border: '1px solid var(--border)', borderRadius: 6, fontSize: 12.5, cursor: 'pointer' }}>
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() =>
                                      setSelectedN8nIds((p) => (checked ? p.filter((x) => x !== w.id) : [...p, w.id]))
                                    }
                                  />
                                  <strong>{w.name}</strong>
                                  <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>{w.id}</span>
                                </label>
                              )
                            })}
                          </div>
                          <button className="tg-btn sm primary" disabled={!selectedN8nIds.length || n8nLoading} onClick={handleN8nImport}>
                            只读导入所选 ({selectedN8nIds.length}) →
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Real Experiment Archive */}
        <section id="archive" className="home-section">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', gap: 16, marginBottom: 16, flexWrap: 'wrap' }}>
            <div>
              <div className="section-eyebrow">EXPERIMENT ARCHIVE</div>
              <h2 className="section-title">全部实验与分支档案 ({filteredExps.length})</h2>
            </div>

            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <input
                className="tg-input"
                style={{ width: 220 }}
                value={archiveQuery}
                onChange={(e) => setArchiveQuery(e.target.value)}
                placeholder="筛选模板号 / 实验 ID / 状态…"
              />
              <div className="seg-control">
                {(
                  [
                    ['all', '全部'],
                    ['live', '实时/分支'],
                    ['leaked', '检出污染/泄露'],
                    ['pass', '四维 PASS'],
                  ] as const
                ).map(([k, l]) => (
                  <button key={k} className={`seg-btn ${archiveFilter === k ? 'active' : ''}`} onClick={() => setArchiveFilter(k)}>
                    {l}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 12 }}>
            {filteredExps.slice(0, 24).map((exp) => {
              const sm = exp.safety_verdict ? safetyPillMeta(exp.safety_verdict) : null
              return (
                <div
                  key={exp.id}
                  className="case-tile"
                  style={{ padding: '14px 16px', gap: 8, cursor: 'pointer' }}
                  onClick={() => onOpenExperiment(exp.id)}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' }}>
                    <span className={`tg-pill ${exp.reality_mode === 'live_execution' || exp.reality_mode === 'executed_branch' ? 'brand' : 'neutral'}`}>
                      {modeText(exp.reality_mode)}
                    </span>
                    <div style={{ display: 'flex', gap: 4 }}>
                      {sm && <span className={`tg-pill ${sm.cls}`}>{sm.label}</span>}
                      <span className={`tg-pill ${verPill(exp.overall_status)} mono`}>{exp.overall_status}</span>
                    </div>
                  </div>
                  <div style={{ fontWeight: 700, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={exp.title}>
                    {cleanText(exp.title)}
                  </div>
                  <div className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)', display: 'flex', justifyContent: 'space-between' }}>
                    <span><FolderOpen size={11} style={{ verticalAlign: 'middle' }} /> {exp.id}</span>
                    <span>
                      {(exp.checkpoints_count || 0) > 0 && (
                        <span style={{ marginRight: 8, color: 'var(--brand)' }}>
                          <GitBranch size={10} style={{ verticalAlign: 'middle' }} /> {exp.checkpoints_count} 节点
                        </span>
                      )}
                      <Clock size={11} style={{ verticalAlign: 'middle' }} /> {exp.timeline_count} 步
                    </span>
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      </main>
    </div>
  )
}
