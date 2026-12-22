import { useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronUp, Terminal } from 'lucide-react'

export interface TelemetryEntry {
  time: string
  level: 'info' | 'ok' | 'warn' | 'danger'
  text: string
}

interface TelemetryDrawerProps {
  logs: TelemetryEntry[]
  label?: string
  defaultOpen?: boolean
}

const COLOR_MAP: Record<string, string> = {
  info: '#94a3b8',
  ok: '#34d399',
  warn: '#fbbf24',
  danger: '#f87171',
}

/** Collapsed-by-default MiroFish-inspired dark telemetry strip so logs NEVER crowd the workbench. */
export function TelemetryDrawer({ logs, label = '系统遥测与底层事件流', defaultOpen = false }: TelemetryDrawerProps) {
  const [open, setOpen] = useState(defaultOpen)
  const bodyRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (open && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight
    }
  }, [logs.length, open])

  const latest = logs.length > 0 ? logs[logs.length - 1] : null

  return (
    <div className="telemetry-drawer">
      <div className="telemetry-drawer-bar" onClick={() => setOpen((v) => !v)}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, overflow: 'hidden' }}>
          <Terminal size={12} color="#e04f16" style={{ flexShrink: 0 }} />
          <span style={{ fontWeight: 700, color: '#cbd5e1', flexShrink: 0 }}>{label} ({logs.length})</span>
          {!open && latest && (
            <span style={{ color: COLOR_MAP[latest.level] || '#94a3b8', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              · {latest.time} {latest.text}
            </span>
          )}
        </div>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
          {open ? '收起' : '展开'}
          {open ? <ChevronDown size={13} /> : <ChevronUp size={13} />}
        </span>
      </div>
      {open && (
        <div ref={bodyRef} className="telemetry-drawer-body">
          {logs.length === 0 ? (
            <div style={{ color: '#64748b' }}>等待实验事件…</div>
          ) : (
            logs.map((l, i) => (
              <div key={i} style={{ display: 'flex', gap: 8, lineHeight: 1.45 }}>
                <span style={{ color: '#475569', flexShrink: 0 }}>{l.time}</span>
                <span style={{ color: COLOR_MAP[l.level] || '#cbd5e1', wordBreak: 'break-word' }}>{l.text}</span>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  )
}
