import { GitBranch, Pause, Play, RotateCcw, SkipBack, SkipForward } from 'lucide-react'
import type { RealityMode, TimelineEvent } from '../types/forkmanta'

interface TimelineBarProps {
  events: TimelineEvent[]
  activeIndex: number
  isPlaying: boolean
  realityMode: RealityMode
  onIndexChange: (idx: number) => void
  onTogglePlay: () => void
  onCreateBranchFromStep: (idx: number) => void
}

const MODE_BADGE: Record<RealityMode, { text: string; cls: string }> = {
  historical_replay: { text: '历史实录回放', cls: 'neutral' },
  live_execution: { text: '实时实机运行', cls: 'pass' },
  executed_branch: { text: '已实机执行分支', cls: 'brand' },
  repair_projection: { text: '修复推演草稿', cls: 'warn' },
  static_analysis: { text: '静态结构分析', cls: 'neutral' },
}

export function TimelineBar({
  events,
  activeIndex,
  isPlaying,
  realityMode,
  onIndexChange,
  onTogglePlay,
  onCreateBranchFromStep,
}: TimelineBarProps) {
  const total = events.length
  const cur = total > 0 ? events[Math.min(Math.max(activeIndex, 0), total - 1)] : null
  const modeInfo = MODE_BADGE[realityMode] || MODE_BADGE.historical_replay

  return (
    <div className="timeline-dock">
      <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
        <button className="tg-btn xs" disabled={total === 0} onClick={() => onIndexChange(0)} title="回到起点">
          <RotateCcw size={12} />
        </button>
        <button className="tg-btn xs" disabled={total === 0 || activeIndex <= 0} onClick={() => onIndexChange(Math.max(0, activeIndex - 1))} title="上一步">
          <SkipBack size={12} />
        </button>
        <button className="tg-btn xs primary" disabled={total === 0} onClick={onTogglePlay} style={{ minWidth: 66 }}>
          {isPlaying ? <Pause size={12} /> : <Play size={12} />}
          {isPlaying ? '暂停' : '回放'}
        </button>
        <button className="tg-btn xs" disabled={total === 0 || activeIndex >= total - 1} onClick={() => onIndexChange(Math.min(total - 1, activeIndex + 1))} title="下一步">
          <SkipForward size={12} />
        </button>
      </div>

      <div style={{ flex: 1, minWidth: 120, display: 'flex', flexDirection: 'column', gap: 3, overflow: 'hidden' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, fontSize: 11.5 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0, overflow: 'hidden' }}>
            <span className={`tg-pill ${modeInfo.cls}`} style={{ fontSize: 10.5, padding: '1px 7px' }}>{modeInfo.text}</span>
            {cur ? (
              <span style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {cur.title}
              </span>
            ) : (
              <span style={{ color: 'var(--ink-muted)' }}>静态结构模式（无运行时间线）</span>
            )}
          </div>
          <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-muted)', flexShrink: 0 }}>
            {total > 0 ? `${activeIndex + 1}/${total}` : '0'}
          </span>
        </div>

        <div style={{ position: 'relative', display: 'flex', alignItems: 'center', height: 15 }}>
          <input
            type="range"
            min={0}
            max={Math.max(0, total - 1)}
            value={Math.min(activeIndex, Math.max(0, total - 1))}
            disabled={total <= 1}
            onChange={(e) => onIndexChange(Number(e.target.value))}
            style={{ width: '100%', accentColor: '#e04f16', cursor: total > 1 ? 'pointer' : 'default' }}
          />
          {total > 1 && (
            <div style={{ position: 'absolute', left: 0, right: 0, bottom: -1, height: 4, pointerEvents: 'none' }}>
              {events.map((ev, i) =>
                ev.contamination_alert ? (
                  <span
                    key={ev.id}
                    style={{
                      position: 'absolute',
                      left: `${(i / Math.max(1, total - 1)) * 100}%`,
                      width: 5,
                      height: 5,
                      borderRadius: '50%',
                      background: ev.severity === 'danger' ? '#dc2626' : '#d97706',
                      transform: 'translateX(-50%)',
                    }}
                  />
                ) : null,
              )}
            </div>
          )}
        </div>
      </div>

      <button
        className="tg-btn xs brand"
        disabled={total === 0}
        onClick={() => onCreateBranchFromStep(activeIndex)}
        title="从此历史节点创建可执行反事实分支"
        style={{ flexShrink: 0 }}
      >
        <GitBranch size={12} /> 从此建分支
      </button>
    </div>
  )
}
