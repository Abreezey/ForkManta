import { ArrowRight, CheckCircle2, Clock, Pause, Radio, X, XCircle } from 'lucide-react'
import type { LiveJob } from '../types/forkmanta'
import { cleanText } from '../utils/format'

interface TaskTrayProps {
  open: boolean
  jobs: LiveJob[]
  onClose: () => void
  onOpenLiveJob: (jobId: string) => void
  onOpenExperiment: (expId: string) => void
}

/** Isolated global background task & branch manager — never leaks progress into unrelated historical tabs. */
export function TaskTray({ open, jobs, onClose, onOpenLiveJob, onOpenExperiment }: TaskTrayProps) {
  if (!open) return null

  return (
    <div className="task-tray-popover">
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '11px 14px',
          borderBottom: '1px solid var(--border)',
          background: 'var(--bg-subtle)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontWeight: 700, fontSize: 13 }}>
          <Radio size={14} color="#e04f16" />
          隔离实机任务中心 ({jobs.length})
        </div>
        <button className="tg-btn xs ghost" onClick={onClose}>
          <X size={14} />
        </button>
      </div>

      <div style={{ overflowY: 'auto', padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
        {jobs.length === 0 ? (
          <div style={{ padding: 20, textAlign: 'center', fontSize: 12.5, color: 'var(--ink-muted)' }}>
            暂无实机运行任务。可在首页或沙盘中发起 8238 / 5508 实时交互实验。
          </div>
        ) : (
          jobs.map((j) => (
            <div
              key={j.job_id}
              style={{
                border: `1px solid ${j.status === 'running' ? '#fdba74' : 'var(--border)'}`,
                background: j.status === 'running' ? 'var(--brand-soft)' : '#fff',
                borderRadius: 9,
                padding: '10px 12px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 4 }}>
                <span style={{ fontWeight: 700, fontSize: 12.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {cleanText(j.title)}
                </span>
                {j.status === 'paused' ? (
                  <span className="tg-pill warn"><Pause size={11} /> 已暂停</span>
                ) : j.status === 'running' ? (
                  <span className="tg-pill brand"><span className="live-dot" /> {j.progress}%</span>
                ) : j.status === 'completed' ? (
                  <span className="tg-pill pass"><CheckCircle2 size={11} /> 已完成</span>
                ) : j.status === 'failed' ? (
                  <span className="tg-pill fail"><XCircle size={11} /> 失败</span>
                ) : (
                  <span className="tg-pill warn"><Clock size={11} /> 中断</span>
                )}
              </div>

              <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)', marginBottom: 7 }}>
                {j.job_id} {j.branch_id ? `· 分支 ${j.branch_id}` : ''} {j.restart_mode && j.restart_mode !== 'none' ? `· restart=${j.restart_mode}` : ''}
              </div>

              {j.status === 'running' && (
                <div style={{ height: 5, background: '#fed7aa', borderRadius: 999, overflow: 'hidden', marginBottom: 8 }}>
                  <div style={{ width: `${j.progress}%`, height: '100%', background: 'var(--brand)', transition: 'width 0.3s' }} />
                </div>
              )}

              {j.error && (
                <div style={{ fontSize: 11, color: 'var(--danger)', marginBottom: 6, wordBreak: 'break-word' }}>
                  {j.error}
                </div>
              )}

              <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                <button
                  className="tg-btn xs"
                  onClick={() => {
                    onOpenLiveJob(j.job_id)
                    onClose()
                  }}
                >
                  {j.status === 'running' || j.status === 'paused' ? '返回实时干预' : '查看事件流'}
                </button>
                {j.status === 'completed' && j.experiment_id && (
                  <button
                    className="tg-btn xs primary"
                    onClick={() => {
                      onOpenExperiment(j.experiment_id!)
                      onClose()
                    }}
                  >
                    打开工作台 <ArrowRight size={11} />
                  </button>
                )}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  )
}
