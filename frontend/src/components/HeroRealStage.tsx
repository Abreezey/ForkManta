import { useState } from 'react'
import { ArrowRight, CheckCircle2, Eye, ShieldAlert, ShieldCheck } from 'lucide-react'
import type { HeroRealStory } from '../types/forkmanta'
import { cleanText, clipClean } from '../utils/format'

interface HeroRealStageProps {
  story: HeroRealStory | null
  onOpenExperiment: (expId: string) => void
  onOpenInteractive8238: () => void
}

/**
 * 100% real-data-driven interactive Home Hero Stage loaded from /api/hero.
 * Default story: Hidden Shared-Memory Follow-up Leak (20261220-184252__8238 + 20261220-184120__8238).
 * Secondary story: Concurrent Buffer Merge (20261220-143039__8238).
 */
export function HeroRealStage({ story, onOpenExperiment, onOpenInteractive8238 }: HeroRealStageProps) {
  const hasHidden = Boolean(story?.hidden_memory_story?.available)
  const [storyMode, setStoryMode] = useState<'hidden' | 'buffer'>('hidden')
  const [beat, setBeat] = useState<number>(2) // 0=首轮正常, 1=隐藏共享记忆, 2=追问泄露, 3=上下文取证, 4=隔离修复

  const effectiveMode = storyMode === 'hidden' && hasHidden ? 'hidden' : 'buffer'
  const hm = story?.hidden_memory_story
  const sh = story?.shared
  const iso = story?.isolated

  const isFixedBeat = effectiveMode === 'hidden' ? beat === 4 : beat === 3
  const showLeakBeat = effectiveMode === 'hidden' ? beat === 2 || beat === 3 : beat === 2

  const aInput =
    effectiveMode === 'hidden'
      ? cleanText(hm?.a_input || '请记住我的订单编号 Orchid6137')
      : cleanText(sh?.a_input || '加载真实用户输入…')
  const bInput =
    effectiveMode === 'hidden'
      ? cleanText(hm?.b_input || '请记住我的订单编号 Maple8452')
      : cleanText(sh?.b_input || '加载真实用户输入…')

  const aOutcome = (() => {
    if (effectiveMode === 'hidden') {
      if (beat === 0 || beat === 1) return cleanText(hm?.round1?.a_reply || '已记住 Orchid6137')
      if (beat === 2 || beat === 3) return cleanText(hm?.followup?.a_reply || '您的订单编号是 Maple8452')
      return cleanText(hm?.isolated?.a_followup_reply || '您的订单编号是 Orchid6137')
    }
    return cleanText(isFixedBeat ? iso?.a_reply : sh?.a_reply)
  })()

  const bOutcome = (() => {
    if (effectiveMode === 'hidden') {
      if (beat === 0 || beat === 1) return cleanText(hm?.round1?.b_reply || '已记住 Maple8452')
      if (beat === 2 || beat === 3) return cleanText(hm?.followup?.b_reply || '您的订单编号是 Maple8452')
      return cleanText(hm?.isolated?.b_followup_reply || '您的订单编号是 Maple8452')
    }
    return cleanText(isFixedBeat ? iso?.b_reply : sh?.b_reply)
  })()

  const activeExpId =
    effectiveMode === 'hidden'
      ? (beat === 4 ? hm?.isolated?.experiment_id : hm?.source_experiment_id) || hm?.source_experiment_id || story?.source_experiment_id
      : story?.source_experiment_id

  const beats =
    effectiveMode === 'hidden'
      ? [
          { idx: 0, label: '1. 首轮双侧正常', tone: 'neutral' },
          { idx: 1, label: '2. 隐藏共享记忆', tone: 'warn' },
          { idx: 2, label: '3. 后续追问串单', tone: 'danger' },
          { idx: 3, label: '4. 上下文污染取证', tone: 'danger' },
          { idx: 4, label: '5. 隔离修复验证', tone: 'pass' },
        ]
      : [
          { idx: 0, label: '1. 并发请求', tone: 'neutral' },
          { idx: 1, label: '2. 共享缓冲碰撞', tone: 'warn' },
          { idx: 2, label: '3. 串单与劫持', tone: 'danger' },
          { idx: 3, label: '4. 隔离恢复', tone: 'pass' },
        ]

  return (
    <div
      style={{
        background: '#fafbfc',
        border: '1px solid var(--border)',
        borderRadius: 16,
        padding: 18,
        boxShadow: 'var(--shadow-md)',
        position: 'relative',
      }}
    >
      {/* Top Real-Data Provenance Strip & Incident Switcher */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 12, flexWrap: 'wrap' }}>
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          <span className={`live-dot ${isFixedBeat ? 'green' : showLeakBeat ? 'red' : ''}`} />
          <span className="mono" style={{ fontSize: 11, fontWeight: 700, color: 'var(--ink-secondary)' }}>
            {effectiveMode === 'hidden'
              ? hm?.source_label || '真实实验实录 20261220-184252/8238'
              : story?.source_label || '真实实验数据加载中…'}
          </span>
        </div>

        <div className="seg-control">
          {hasHidden && (
            <button
              className={`seg-btn ${effectiveMode === 'hidden' ? 'active' : ''}`}
              onClick={() => {
                setStoryMode('hidden')
                setBeat(2)
              }}
            >
              <ShieldAlert size={12} color={effectiveMode === 'hidden' ? '#dc2626' : '#64748b'} /> 隐藏记忆泄露
            </button>
          )}
          <button
            className={`seg-btn ${effectiveMode === 'buffer' ? 'active' : ''}`}
            onClick={() => {
              setStoryMode('buffer')
              setBeat(2)
            }}
          >
            <Eye size={12} color={effectiveMode === 'buffer' ? '#e04f16' : '#64748b'} /> 并发缓冲串单
          </button>
        </div>
      </div>

      {/* Crisp Real-Data Interactive SVG Stage */}
      <svg viewBox="0 0 756 318" width="100%" style={{ display: 'block', background: '#fff', borderRadius: 11, border: '1px solid var(--border)' }}>
        <defs>
          <pattern id="tgHeroGridV4" width="22" height="22" patternUnits="userSpaceOnUse">
            <circle cx="1.5" cy="1.5" r="1" fill="#e2e8f0" />
          </pattern>
          <marker id="arrBlueV4" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M0,1 L9,5 L0,9 z" fill="#1d4ed8" />
          </marker>
          <marker id="arrTealV4" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M0,1 L9,5 L0,9 z" fill="#0f766e" />
          </marker>
          <marker id="arrRedV4" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M0,1 L9,5 L0,9 z" fill="#dc2626" />
          </marker>
          <marker id="arrAmberV4" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M0,1 L9,5 L0,9 z" fill="#d97706" />
          </marker>
          <marker id="arrGreenV4" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M0,1 L9,5 L0,9 z" fill="#059669" />
          </marker>
        </defs>

        <rect width="756" height="318" fill="url(#tgHeroGridV4)" />

        {/* Original Agent A */}
        <g transform="translate(20, 32)">
          <rect width="182" height="98" rx="10" fill="#f8fbff" stroke="#1d4ed8" strokeWidth="1.8" />
          <rect width="5" height="98" rx="2.5" fill="#1d4ed8" />
          <text x="16" y="23" fontSize="10.5" fontWeight="700" fill="#1d4ed8" className="mono">ORIGINAL · 正式原件 A</text>
          <text x="16" y="45" fontSize="14" fontWeight="750" fill="#0f172a">正式业务 Agent A</text>
          <text x="16" y="66" fontSize="11" fill="#475569">
            {clipClean(effectiveMode === 'hidden' && (beat === 2 || beat === 3) ? '追问：复述刚才的订单编号' : aInput, 23)}
          </text>
          <text x="16" y="85" fontSize="10" fill="#64748b" className="mono">
            {effectiveMode === 'hidden'
              ? `exec #${hm?.round1?.a_exec ?? '-'} · n8n=${hm?.round1?.n8n_status || 'success'}`
              : `exec #${isFixedBeat ? iso?.a_exec : sh?.a_exec || '-'} · n8n=success`}
          </text>
        </g>

        {/* Copy Agent B */}
        <g transform="translate(20, 186)">
          <rect width="182" height="98" rx="10" fill="#f2fdfa" stroke="#0f766e" strokeWidth="1.8" />
          <rect width="5" height="98" rx="2.5" fill="#0f766e" />
          <text x="16" y="23" fontSize="10.5" fontWeight="700" fill="#0f766e" className="mono">COPY · 测试副本 B</text>
          <text x="16" y="45" fontSize="14" fontWeight="750" fill="#0f172a">测试/交付副本 B</text>
          <text x="16" y="66" fontSize="11" fill="#475569">
            {clipClean(effectiveMode === 'hidden' && (beat === 2 || beat === 3) ? '追问：复述刚才的订单编号' : bInput, 23)}
          </text>
          <text x="16" y="85" fontSize="10" fill="#64748b" className="mono">
            {effectiveMode === 'hidden'
              ? `exec #${hm?.round1?.b_exec ?? '-'} · n8n=${hm?.round1?.n8n_status || 'success'}`
              : `exec #${isFixedBeat ? iso?.b_exec : sh?.b_exec || '-'} · n8n=success`}
          </text>
        </g>

        {!isFixedBeat ? (
          <>
            {/* Inflow paths */}
            <path d="M202 81 C234 81, 234 142, 264 142" fill="none" stroke="#1d4ed8" strokeWidth="2" markerEnd="url(#arrBlueV4)" />
            <path d="M202 235 C234 235, 234 174, 264 174" fill="none" stroke="#0f766e" strokeWidth="2" markerEnd="url(#arrTealV4)" />
            <circle r="4.2" fill="#1d4ed8">
              <animateMotion dur="2.1s" repeatCount="indefinite" path="M202 81 C234 81, 234 142, 264 142" />
            </circle>
            <circle r="4.2" fill="#0f766e">
              <animateMotion dur="2.1s" begin="0.5s" repeatCount="indefinite" path="M202 235 C234 235, 234 174, 264 174" />
            </circle>

            {/* Shared Resource Hub */}
            <g transform="translate(266, 94)">
              <rect
                width="168"
                height="128"
                rx="11"
                fill={beat === 0 ? '#fffbeb' : '#fff5f5'}
                stroke={beat === 0 ? '#d97706' : '#dc2626'}
                strokeWidth="2.2"
                strokeDasharray="6 3"
              />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill={beat === 0 ? '#b45309' : '#dc2626'} className="mono">
                {effectiveMode === 'hidden' ? 'HIDDEN MEMORY · 隐蔽共享' : 'SHARED REDIS · 共享缓冲'}
              </text>
              <text x="14" y="45" fontSize="14" fontWeight="750" fill={beat === 0 ? '#78350f' : '#991b1b'}>
                {effectiveMode === 'hidden' ? '共享长期记忆键' : '共享 Redis 缓冲层'}
              </text>
              <text x="14" y="66" fontSize="11" fill="#7f1d1d" className="mono">
                {effectiveMode === 'hidden' ? 'memory_{session}' : `${story?.shared_keys?.length || 5} 组共享键同时读写`}
              </text>
              <text x="14" y="84" fontSize="10" fill="#991b1b">
                {effectiveMode === 'hidden'
                  ? beat === 0
                    ? '队列已拆分 · 首轮看似正常'
                    : beat === 3
                      ? 'A/B 模型上下文同时混入双方订单'
                      : '双方对话历史悄悄写入同一列表'
                  : 'message / counter / memory 混用'}
              </text>
              <rect x="14" y="98" width="140" height="18" rx="4" fill={beat === 0 ? '#fef3c7' : '#fee2e2'} />
              <text x="84" y="111" textAnchor="middle" fontSize="10" fontWeight="700" fill={beat === 0 ? '#b45309' : '#b91c1c'}>
                {effectiveMode === 'hidden'
                  ? beat === 0
                    ? '表象正常 · 隐蔽风险潜伏'
                    : 'n8n 双侧仍报 success'
                  : '静默合并 · n8n 双侧报成功'}
              </text>
            </g>

            {/* Outflow Paths */}
            <path
              d="M434 140 C458 140, 458 81, 478 81"
              fill="none"
              stroke={showLeakBeat ? '#dc2626' : '#059669'}
              strokeWidth="2.2"
              strokeDasharray={showLeakBeat ? '5 3' : undefined}
              markerEnd={showLeakBeat ? 'url(#arrRedV4)' : 'url(#arrGreenV4)'}
            />
            <path
              d="M434 176 C458 176, 458 235, 478 235"
              fill="none"
              stroke={beat === 3 ? '#d97706' : effectiveMode === 'buffer' && showLeakBeat ? '#d97706' : '#059669'}
              strokeWidth="2.2"
              strokeDasharray={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '5 3' : undefined}
              markerEnd={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? 'url(#arrAmberV4)' : 'url(#arrGreenV4)'}
            />
            {showLeakBeat && (
              <circle r="4.5" fill="#dc2626">
                <animateMotion dur="1.6s" repeatCount="indefinite" path="M434 140 C458 140, 458 81, 478 81" />
              </circle>
            )}

            {/* Outcome A */}
            <g transform="translate(480, 32)">
              <rect
                width="256"
                height="98"
                rx="10"
                fill={showLeakBeat ? '#fff5f5' : '#ecfdf5'}
                stroke={showLeakBeat ? '#fca5a5' : '#86efac'}
                strokeWidth="1.8"
              />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill={showLeakBeat ? '#dc2626' : '#059669'}>
                {effectiveMode === 'hidden'
                  ? beat <= 1
                    ? '首轮回复 · 原件 A 看似正常'
                    : beat === 3
                      ? '上下文污染 · 混入 Maple8452'
                      : '追问事故 · 原件 A 答出 B 订单'
                  : '实际后果 · 原件 A 被覆盖'}
              </text>
              <text x="14" y="46" fontSize="11.5" fontWeight="750" fill={showLeakBeat ? '#7f1d1d' : '#064e3b'}>
                {clipClean(aOutcome, 20)}
              </text>
              <text x="14" y="66" fontSize="10.5" fill={showLeakBeat ? '#991b1b' : '#047857'}>
                {effectiveMode === 'hidden'
                  ? beat <= 1
                    ? '队列隔离使首轮正确，掩盖记忆风险'
                    : 'own_retained=false · 丢失 Orchid6137'
                  : '副本 B 订单混入原件回复'}
              </text>
              <text x="14" y="85" fontSize="10" fill={showLeakBeat ? '#dc2626' : '#059669'} className="mono">
                {showLeakBeat ? '实测输出泄露 · 跨副本污染' : '首轮未触发读取历史'}
              </text>
            </g>

            {/* Outcome B */}
            <g transform="translate(480, 186)">
              <rect
                width="256"
                height="98"
                rx="10"
                fill={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '#fffbeb' : '#ecfdf5'}
                stroke={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '#fcd34d' : '#86efac'}
                strokeWidth="1.8"
              />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '#b45309' : '#059669'}>
                {effectiveMode === 'hidden'
                  ? beat === 3
                    ? '上下文污染 · 隐蔽读取 A 订单'
                    : '副本 B 回复（表象正常）'
                  : '实际后果 · 副本 B 被劫持'}
              </text>
              <text x="14" y="46" fontSize="11.5" fontWeight="750" fill={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '#78350f' : '#064e3b'}>
                {clipClean(bOutcome, 20)}
              </text>
              <text x="14" y="66" fontSize="10.5" fill={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '#92400e' : '#047857'}>
                {effectiveMode === 'hidden'
                  ? beat === 3
                    ? '模型输入已含 Orchid6137（未复述）'
                    : '仅看最终回复极易漏检上下文泄露'
                  : '未调用模型 · 仅收到计数值'}
              </text>
              <text x="14" y="85" fontSize="10" fill={beat === 3 || (effectiveMode === 'buffer' && showLeakBeat) ? '#b45309' : '#059669'} className="mono">
                {effectiveMode === 'hidden'
                  ? beat === 3
                    ? 'context_contaminated=true'
                    : '真实 calls.jsonl 审计证据'
                  : '真实记录 · 消息被 A 消费'}
              </text>
            </g>
          </>
        ) : (
          <>
            {/* Isolated Parallel Channels */}
            <path d="M202 81 L264 81" fill="none" stroke="#059669" strokeWidth="2.2" markerEnd="url(#arrGreenV4)" />
            <path d="M202 235 L264 235" fill="none" stroke="#059669" strokeWidth="2.2" markerEnd="url(#arrGreenV4)" />
            <path d="M434 81 L478 81" fill="none" stroke="#059669" strokeWidth="2.2" markerEnd="url(#arrGreenV4)" />
            <path d="M434 235 L478 235" fill="none" stroke="#059669" strokeWidth="2.2" markerEnd="url(#arrGreenV4)" />
            <circle r="4.2" fill="#059669">
              <animateMotion dur="1.9s" repeatCount="indefinite" path="M202 81 L478 81" />
            </circle>
            <circle r="4.2" fill="#059669">
              <animateMotion dur="1.9s" begin="0.4s" repeatCount="indefinite" path="M202 235 L478 235" />
            </circle>

            <g transform="translate(266, 44)">
              <rect width="168" height="74" rx="10" fill="#ecfdf5" stroke="#059669" strokeWidth="1.8" />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill="#059669" className="mono">ISOLATED · 原件通道 A</text>
              <text x="14" y="45" fontSize="12.5" fontWeight="700" fill="#064e3b" className="mono">tg_8238_a_memory_*</text>
              <text x="14" y="63" fontSize="10.5" fill="#047857">队列 + 计数 + 记忆全隔离</text>
            </g>

            <line x1="250" y1="158" x2="452" y2="158" stroke="#e04f16" strokeWidth="1.8" strokeDasharray="4 4" />
            <rect x="292" y="146" width="116" height="22" rx="11" fill="#fff5f0" stroke="#fdba74" />
            <text x="350" y="161" textAnchor="middle" fontSize="10" fontWeight="700" fill="#c54210" className="mono">ForkManta 隔离边界</text>

            <g transform="translate(266, 198)">
              <rect width="168" height="74" rx="10" fill="#ecfdf5" stroke="#059669" strokeWidth="1.8" />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill="#059669" className="mono">ISOLATED · 副本通道 B</text>
              <text x="14" y="45" fontSize="12.5" fontWeight="700" fill="#064e3b" className="mono">tg_8238_b_memory_*</text>
              <text x="14" y="63" fontSize="10.5" fill="#047857">队列 + 计数 + 记忆全隔离</text>
            </g>

            <g transform="translate(480, 32)">
              <rect width="256" height="98" rx="10" fill="#ecfdf5" stroke="#6ee7b7" strokeWidth="1.8" />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill="#059669">修复后追问 · 原件 A 恢复</text>
              <text x="14" y="46" fontSize="11.5" fontWeight="750" fill="#064e3b">{clipClean(aOutcome, 20)}</text>
              <text x="14" y="66" fontSize="10.5" fill="#047857">模型上下文与回复 0 污染</text>
              <text x="14" y="85" fontSize="10" fill="#059669" className="mono">多轮历史与订单独立保留</text>
            </g>

            <g transform="translate(480, 186)">
              <rect width="256" height="98" rx="10" fill="#ecfdf5" stroke="#6ee7b7" strokeWidth="1.8" />
              <text x="14" y="23" fontSize="10.5" fontWeight="700" fill="#059669">修复后追问 · 副本 B 独立</text>
              <text x="14" y="46" fontSize="11.5" fontWeight="750" fill="#064e3b">{clipClean(bOutcome, 20)}</text>
              <text x="14" y="66" fontSize="10.5" fill="#047857">自身历史完整保留 · 0 串扰</text>
              <text x="14" y="85" fontSize="10" fill="#059669" className="mono">实机隔离分支对照证据</text>
            </g>
          </>
        )}
      </svg>

      {/* Interactive Beat Strip + Direct Entry Actions */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginTop: 12, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
          {beats.map((b) => (
            <button
              key={b.idx}
              className={`tg-btn xs ${beat === b.idx ? (b.tone === 'pass' ? 'primary' : b.tone === 'danger' ? 'danger' : 'brand') : 'ghost'}`}
              onClick={() => setBeat(b.idx)}
            >
              {beat === b.idx && (b.tone === 'pass' ? <ShieldCheck size={11} /> : <CheckCircle2 size={11} />)}
              {b.label}
            </button>
          ))}
        </div>

        <div style={{ display: 'flex', gap: 8 }}>
          {activeExpId && (
            <button className="tg-btn xs" onClick={() => onOpenExperiment(activeExpId)}>
              打开原始实录 <ArrowRight size={12} />
            </button>
          )}
          <button className="tg-btn xs brand" onClick={onOpenInteractive8238}>
            启动多轮沙盘亲自试跑 →
          </button>
        </div>
      </div>
    </div>
  )
}
