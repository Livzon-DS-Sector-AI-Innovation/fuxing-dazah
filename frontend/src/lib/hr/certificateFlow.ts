// 证件资料库前端的有效期提示（纯函数，不碰组件，便于 Node 直跑用例）。
// 证件没有流转状态：到期只是列表里的一句只读提示，不改任何状态、不发通知。
// 「30 天内到期」与员工档案「证件档案」里的提示同口径。

import type { EmployeeCertificate } from '@/types/hr'

/** 距到期这么多天以内（含）在列表里提示 */
export const CERTIFICATE_EXPIRING_SOON_DAYS = 30

type ExpiryFields = Pick<EmployeeCertificate, 'is_permanent' | 'expiry_date'>

/** 距到期天数，按本地时区的日期算（不受访问时刻影响）。长期有效或未登记返回 null，负数 = 已过期 */
export function certificateDaysLeft(cert: ExpiryFields, now: Date = new Date()): number | null {
  if (cert.is_permanent || !cert.expiry_date) return null
  const end = new Date(`${cert.expiry_date}T00:00:00`)
  if (Number.isNaN(end.getTime())) return null
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  return Math.round((end.getTime() - today.getTime()) / 86400000)
}

/** 「有效期至」一格的文字：长期有效 / 日期 / 未登记 */
export function certificateExpiryText(cert: ExpiryFields): string {
  if (cert.is_permanent) return '长期有效'
  return cert.expiry_date || '—'
}

/** 要留意的有效期：已过期（risk）、30 天内到期（warning）；其余不提示 */
export function certificateExpiryNote(
  cert: ExpiryFields,
  now: Date = new Date(),
): { text: string; tone: 'warning' | 'risk' } | null {
  const days = certificateDaysLeft(cert, now)
  if (days === null || days > CERTIFICATE_EXPIRING_SOON_DAYS) return null
  if (days < 0) return { text: `已过期 ${overdueText(-days)}`, tone: 'risk' }
  return { text: days === 0 ? '今天到期' : `${days} 天后到期`, tone: 'warning' }
}

/** 逾期时长：不满两个月按天，不满一年按整月，之后「年 月」都写出来 */
function overdueText(days: number): string {
  if (days < 60) return `${days} 天`
  const months = Math.floor(days / 30)
  const years = Math.floor(months / 12)
  const rest = months % 12
  if (years === 0) return `${months} 个月`
  return rest ? `${years} 年 ${rest} 个月` : `${years} 年`
}
