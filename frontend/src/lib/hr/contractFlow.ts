// 劳动合同前端的到期提示（纯函数，不碰组件，便于 Node 直跑用例）。
// 合同没有流转状态：到期只是列表里的一句只读提示，不改任何状态。
// 发给 HR 的到期提醒是后端人事提醒框架的定时任务（每天 09:10）：电子合同部分与这里的「N 天内到期」
// 筛选同口径；没有电子合同的在职人员另按员工档案的「合同期」提醒，不在这一页的筛选结果里。
// 口径与后端列表的「N 天内到期」筛选一致——只看每位员工最新的一份合同。

import type { LaborContract } from '@/types/hr'

/** 距到期这么多天以内（含）在列表里提示；与「到期」筛选的第三档同口径 */
export const EXPIRING_SOON_DAYS = 90

export interface ExpiryNote {
  text: string
  tone: 'warning' | 'risk'
}

/** 每人最新一份合同的到期提示：90 天内到期 → 「N 天后到期」，已到期 → 「已到期 N 天 / N 个月 / N 年 M 个月」。
 *  不是最新的一份（后面已经续签）、无固定期限的不提示。日期按本地时区的当天零点算，不受访问时刻影响。 */
export function contractExpiryNote(
  row: Pick<LaborContract, 'is_latest' | 'end_date'>,
  now: Date = new Date(),
): ExpiryNote | null {
  if (!row.is_latest || !row.end_date) return null
  const end = new Date(`${row.end_date}T00:00:00`)
  if (Number.isNaN(end.getTime())) return null
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const days = Math.round((end.getTime() - today.getTime()) / 86400000)
  if (days < 0) return { text: `已到期 ${overdueText(end, today, -days)}`, tone: 'risk' }
  if (days > EXPIRING_SOON_DAYS) return null
  return { text: days === 0 ? '今天到期' : `${days} 天后到期`, tone: 'warning' }
}

/** 逾期时长：不满两个月按天，不满一年按整月，之后「年 月」都写出来（存量里逾期好几年的不少，折成月不好读）。
 *  整月按日历月算：当天的「日」还没到到期日的「日」不算满一个月 */
function overdueText(end: Date, now: Date, overdueDays: number): string {
  if (overdueDays < 60) return `${overdueDays} 天`
  let months = (now.getFullYear() - end.getFullYear()) * 12 + (now.getMonth() - end.getMonth())
  if (now.getDate() < end.getDate()) months -= 1
  const years = Math.floor(months / 12)
  const rest = months % 12
  if (years === 0) return `${months} 个月`
  return rest ? `${years} 年 ${rest} 个月` : `${years} 年`
}
