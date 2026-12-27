import type { SafetyVerdict, VerificationStatus } from '../types/forkmanta'

/** Strip raw Markdown decorators (`**`, `__`, `# `) so UI text never leaks raw Markdown syntax. */
export function cleanText(input: string | undefined | null): string {
  if (!input) return ''
  return String(input)
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/__([^_]+)__/g, '$1')
    .replace(/^\s*#{1,6}\s+/gm, '')
    .trim()
}

/** Keep generated timestamps in the record ID, out of the display name. */
export function experimentTitle(input: string): string {
  const title = cleanText(input)
  if (!/^(完整重导验证|快速重导验证|分支实测)\s*·/.test(title)) return title
  return title.replace(/分支实测\s*·\s*/, '').replace(/(\s+\(\d{8}-\d{6}\))+$/, '').replace(/\s*·\s*/g, '　')
}

export function clip(input: string | undefined | null, max = 56): string {
  const s = cleanText(input)
  return s.length > max ? s.slice(0, max - 1) + '…' : s
}

export const clipClean = clip

export function safetyPillCls(verdict?: SafetyVerdict | string | null): 'pass' | 'fail' | 'warn' | 'neutral' {
  if (!verdict) return 'neutral'
  if (verdict === 'verified_isolated') return 'pass'
  if (verdict === 'output_leaked' || verdict === 'hijacked' || verdict === 'adaptation_failed') return 'fail'
  if (
    verdict === 'context_contaminated' ||
    verdict === 'target_path_not_triggered' ||
    verdict === 'shared_untested' ||
    verdict === 'no_interference_observed' ||
    verdict === 'remediated_unverified_original_fault'
  ) {
    return 'warn'
  }
  return 'neutral'
}

const SAFETY_ZH: Record<string, string> = {
  output_leaked: '存在跨副本输出泄露',
  hijacked: '存在请求劫持/合并',
  context_contaminated: '模型上下文污染',
  target_path_not_triggered: '目标业务路径未触发',
  adaptation_failed: '输入适配失败/未执行',
  shared_untested: '仍存在危险共享资源',
  remediated_unverified_original_fault: '已隔离，未复测原故障',
  no_interference_observed: '未观察到干扰（待核验）',
  verified_isolated: '已验证隔离安全',
  insufficient_evidence: '证据不足',
  not_verified: '尚未验证',
}

export function safetyPillMeta(verdict?: SafetyVerdict | string | null): { cls: 'pass' | 'fail' | 'warn' | 'neutral'; label: string } {
  const key = String(verdict || 'not_verified')
  return { cls: safetyPillCls(key), label: SAFETY_ZH[key] || key }
}

export function verificationPillCls(s?: VerificationStatus | string | null): 'pass' | 'fail' | 'warn' | 'neutral' {
  if (s === 'PASS') return 'pass'
  if (s === 'FAIL') return 'fail'
  if (s === 'INSUFFICIENT_EVIDENCE') return 'warn'
  return 'neutral'
}

export function businessPillCls(v?: string | null): 'pass' | 'fail' | 'warn' | 'neutral' {
  if (v === 'business_ok') return 'pass'
  if (v === 'business_failed') return 'fail'
  if (v === 'business_degraded') return 'warn'
  return 'neutral'
}

const BIZ_ZH: Record<string, string> = {
  business_ok: '正常业务与历史保留',
  business_degraded: '历史记忆受损/丢失',
  business_failed: '业务失败/未调模型',
  not_verified: '尚未验证业务',
}

export function businessPillMeta(v?: string | null): { cls: 'pass' | 'fail' | 'warn' | 'neutral'; label: string } {
  const key = String(v || 'not_verified')
  return { cls: businessPillCls(key), label: BIZ_ZH[key] || key }
}

export function restartPillCls(v?: string | null): 'pass' | 'fail' | 'warn' | 'neutral' {
  if (v === 'restarted_business_pass') return 'pass'
  if (v === 'restarted_leak_detected' || v === 'restarted_business_fail') return 'fail'
  if (v === 'restarted_unverified') return 'warn'
  return 'neutral'
}

const RESTART_ZH: Record<string, string> = {
  not_requested: '未执行重启',
  restarted_unverified: '已重启（未复测业务）',
  restarted_business_pass: '重启后业务与隔离均通过',
  restarted_business_fail: '重启后业务/历史受损',
  restarted_leak_detected: '重启后复发跨副本泄露',
}

export function restartPillMeta(v?: string | null): { cls: 'pass' | 'fail' | 'warn' | 'neutral'; label: string } {
  const key = String(v || 'not_requested')
  return { cls: restartPillCls(key), label: RESTART_ZH[key] || key }
}

const RECOVERY_KIND_ZH: Record<string, string> = {
  none: '未执行修复',
  keep_as_is: '保持原状（未隔离）',
  partial_isolation: '部分资源隔离',
  preventive_isolation: '预防性隔离（写入前）',
  post_pollution_isolation_only: '事故后仅隔离（留历史）',
  post_pollution_clear_history: '事故后隔离并清空历史',
  post_pollution_selective_recovery: '事故后隔离 + 选择性恢复',
  human_reviewed_selective_recovery: '事故后隔离 + 人工复核选择性恢复',
}

export function recoveryKindLabel(v?: string | null): string {
  const key = String(v || 'none')
  return RECOVERY_KIND_ZH[key] || key
}
