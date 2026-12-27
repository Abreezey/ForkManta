import { useRef, useState } from 'react'
import { ChevronRight, Search, Upload, RefreshCw, ArrowRight } from 'lucide-react'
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
import { cleanText, experimentTitle, safetyPillMeta } from '../utils/format'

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
  if (s === 'PASS') return '独立核验通过'
  if (s === 'FAIL') return '独立核验失败'
  if (s === 'INSUFFICIENT_EVIDENCE') return '独立核验证据不足'
  return '未独立核验'
}

function modeText(m: string) {
  if (m === 'live_execution') return '实机实验'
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

  const [library, setLibrary] = useState<'cases' | 'archive' | 'inspect' | 'replay'>('cases')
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
    setSelectedN8nIds([])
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

  const recent = experiments.find(item => item.id === lastExperimentId)
  const ready = doctor?.ready_generic || doctor?.ready_8238
  return (
    <div className="library">
      <header className="library-header">
        <div className="bound">
          <BrandLogo size={24}/>
          <span className="environment" title={doctor?.summary}>{!doctor ? '正在检查环境' : ready ? '本机可运行实验' : '离线回放'}</span>
          <div className="seg-control">
            {(['demo','pro'] as const).map(m => <button key={m} className={'seg-btn ' + (experienceMode === m ? 'active' : '')}
              onClick={() => onExperienceModeChange(m)}>{m === 'demo' ? '简明' : '专业'}</button>)}
          </div>
          <button className="link-action" onClick={() => onOpenSandbox('8238')}>多轮沙盘</button>
          <button className="link-action" onClick={onOpenTaskTray}>任务{runningJobs.length ? ' ('+runningJobs.length+')' : ''}</button>
        </div>
      </header>
      <div className="welcome">
        <div className="bound">
          <div>
            <h1>工作流隔离实验室</h1>
            <p>检查 n8n 工作流与副本之间的数据串读。</p>
            <div className="button-row">
              <button className="tg-btn primary" onClick={onOpenImportStudio}>导入工作流 <ArrowRight size={16}/></button>
              {recent && <button className="link-action" title={recent.title} onClick={() => onOpenExperiment(recent.id)}>继续上次实验 <ChevronRight size={16}/></button>}
            </div>
          </div>
          <img src="/manta-glass.webp" alt="" />
        </div>
      </div>
      <main className="bound library-main">
        <div className="library-tools">
          <div className="seg-control">
            {([['cases','内置案例'],['archive','实验记录'],['inspect','静态检查'],['replay','过程回放']] as const).map(([key,name]) =>
              <button key={key} aria-pressed={library === key} className={'seg-btn ' + (library === key ? 'active' : '')}
                onClick={() => setLibrary(key)}>{name}</button>)}
          </div>
          {library === 'archive' && <div className="button-row">
            <label className="find"><Search size={15}/><input placeholder="搜索实验或模板编号" value={archiveQuery} onChange={e => setArchiveQuery(e.target.value)}/></label>
            <select className="tg-select" aria-label="筛选实验" value={archiveFilter} onChange={e => setArchiveFilter(e.target.value as typeof archiveFilter)}>
              <option value="all">所有记录</option><option value="live">实机执行</option><option value="leaked">存在污染</option><option value="pass">核验通过</option>
            </select>
            <button className="link-action" aria-label="刷新" onClick={onRefresh}><RefreshCw size={16}/></button>
          </div>}
        </div>
        {library === 'cases' && <div className="collection">
          {cases.map(c => <article className="entry" key={c.case_key}>
            <button className="open-entry" disabled={!c.experiment_id} onClick={() => c.experiment_id && onOpenExperiment(c.experiment_id)}>
              <span title={cleanText(c.subtitle)}><strong>{cleanText(c.title)}</strong></span>
              <span className="entry-status">{c.summary ? safetyPillMeta(c.summary.safety_verdict).label : c.experiment_id ? '历史实录' : '暂无记录'}</span>
              <ChevronRight size={18}/>
            </button>
            {c.live_template_id && <button className="tg-btn sm" onClick={() => onOpenSandbox(c.live_template_id === 5508 ? '5508' : '8238')}>新建试跑</button>}
          </article>)}
          {!cases.length && <p className="empty">暂无可用案例</p>}
        </div>}
        {library === 'archive' && <div className="collection">
          {filteredExps.map(e => <button key={e.id} className="open-entry" onClick={() => onOpenExperiment(e.id)}>
            <span><strong title={e.title}>{experimentTitle(e.title)}</strong><small>{modeText(e.reality_mode)}　{e.id}</small></span>
            <span className="entry-status">{safetyPillMeta(e.safety_verdict).label}</span>
            <span className={'tg-pill ' + verPill(e.overall_status)}>{verText(e.overall_status)}</span><ChevronRight size={17}/>
          </button>)}
          {!filteredExps.length && <p className="empty">没有符合条件的实验记录</p>}
        </div>}
        {library === 'replay' && <HeroRealStage story={heroStory} onOpenExperiment={onOpenExperiment} onOpenInteractive8238={() => onOpenSandbox('8238')}/>}
        {library === 'inspect' && <div className="collection inspect">
          <div className="seg-control">
            <button className={'seg-btn ' + (consoleTab === 'import' ? 'active' : '')} onClick={() => setConsoleTab('import')}>本地文件</button>
            <button className={'seg-btn ' + (consoleTab === 'n8n' ? 'active' : '')} onClick={() => setConsoleTab('n8n')}>连接 n8n</button>
          </div>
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
                  if (picked.length) setFiles((prev) => [...prev, ...picked]); e.target.value = ''
                }}
              />
              <Upload size={22} color="#64748b" style={{ marginBottom: 8 }} />
              <div style={{ fontWeight: 650, fontSize: 13.5 }}>选择或拖入工作流 JSON</div>
              <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 4 }}>
                仅检查配置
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
                {importing ? '正在静态解析…' : '查看资源依赖'}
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
                  只读导入所选 ({selectedN8nIds.length})
                </button>
              </div>
            )}
          </>
        )}
        </div>}
      </main>
    </div>
  )
}
