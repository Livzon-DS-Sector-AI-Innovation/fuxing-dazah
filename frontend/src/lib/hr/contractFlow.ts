// 劳动合同前端的到期提示与续签操作判定（纯函数，不碰组件，便于 Node 直跑用例）。
// 合同行本身不做状态流转；「合同状态」（正常 / 续签中 / 未续签 / 终止）由后端按到期日和续签记录
// 现算并随行下发。这里只决定：列表里提不提示到期、哪一行出现续签按钮、状态标签悬停时说点什么。
// 发给 HR 的到期提醒是后端人事提醒框架的定时任务（每周一、周五 09:10）：电子合同部分与这里的「N 天内到期」
// 筛选同口径；没有电子合同的在职人员另按员工档案的「合同期」提醒，不在这一页的筛选结果里。
// 口径与后端列表的「N 天内到期」筛选一致——只看每位员工最新的一份合同。

import type { ContractRenewal, LaborContract } from '@/types/hr'

/** 距到期这么多天以内（含）在列表里提示；与「到期」筛选的第三档同口径 */
export const EXPIRING_SOON_DAYS = 90

/** 距到期这么多天以内（含，已到期的也算）才出现「发起续签」「终止」按钮 */
export const RENEW_ACTION_DAYS = 50

export interface ExpiryNote {
  text: string
  tone: 'warning' | 'risk'
}

/** 最新一份合同的到期日零点与今天的零点；不是最新的一份、无固定期限、日期读不出来时为 null。
 *  日期按本地时区算，不受访问时刻影响。 */
function endAndToday(
  row: Pick<LaborContract, 'is_latest' | 'end_date'>, now: Date,
): { end: Date; today: Date } | null {
  if (!row.is_latest || !row.end_date) return null
  const end = new Date(`${row.end_date}T00:00:00`)
  if (Number.isNaN(end.getTime())) return null
  return { end, today: new Date(now.getFullYear(), now.getMonth(), now.getDate()) }
}

/** 最新一份合同距到期还有几天（负数 = 已到期）；没有到期日可算时为 null */
export function daysUntilEnd(
  row: Pick<LaborContract, 'is_latest' | 'end_date'>, now: Date = new Date(),
): number | null {
  const dates = endAndToday(row, now)
  return dates ? Math.round((dates.end.getTime() - dates.today.getTime()) / 86400000) : null
}

/** 每人最新一份合同的到期提示：90 天内到期 → 「N 天后到期」，已到期 → 「已到期 N 天 / N 个月 / N 年 M 个月」。
 *  不是最新的一份（后面已经续签）、无固定期限的不提示。 */
export function contractExpiryNote(
  row: Pick<LaborContract, 'is_latest' | 'end_date'>,
  now: Date = new Date(),
): ExpiryNote | null {
  const dates = endAndToday(row, now)
  if (!dates) return null
  const days = Math.round((dates.end.getTime() - dates.today.getTime()) / 86400000)
  if (days < 0) return { text: `已到期 ${overdueText(dates.end, dates.today, -days)}`, tone: 'risk' }
  if (days > EXPIRING_SOON_DAYS) return null
  return { text: days === 0 ? '今天到期' : `${days} 天后到期`, tone: 'warning' }
}

/** 这一行能不能出现「发起续签」：每人最新的一份、有到期日、距到期不超过 50 天（已到期的也算） */
export function inRenewActionWindow(
  row: Pick<LaborContract, 'is_latest' | 'end_date'>, now: Date = new Date(),
): boolean {
  const days = daysUntilEnd(row, now)
  return days !== null && days <= RENEW_ACTION_DAYS
}

export interface RenewalActions {
  /** 发起续签（飞书卡片请部门负责人确认） */
  start: boolean
  /** 标记终止（到期不续签） */
  terminate: boolean
  /** 撤销进行中的续签或终止标记 */
  cancel: boolean
}

const NO_ACTIONS: RenewalActions = { start: false, terminate: false, cancel: false }

/** 这一行能做的续签操作。只有 HR（后端下发 can_renew）且状态可见时才有：
 *  正常 / 未续签 → 到期 50 天内（含已到期）可以发起续签，有到期日就能标记终止；
 *  续签中 / 终止 → 只能撤销。 */
export function renewalActions(
  row: Pick<LaborContract, 'can_renew' | 'contract_status' | 'is_latest' | 'end_date' | 'renewal'>,
  now: Date = new Date(),
): RenewalActions {
  if (!row.can_renew || !row.contract_status) return NO_ACTIONS
  if (row.contract_status === 'renewing' || row.contract_status === 'terminated') {
    return { start: false, terminate: false, cancel: !!row.renewal }
  }
  return {
    start: inRenewActionWindow(row, now),
    terminate: daysUntilEnd(row, now) !== null,
    cancel: false,
  }
}

export interface RenewalProgress {
  /** 状态标签的悬停说明：等谁确认、负责人表没表态、员工通知到没到 */
  hint: string
  /** 状态徽标下面的一行短注（只有续签中 / 终止有），不悬停也能看到流程走到哪 */
  note: string | null
}

/** 「续签中 / 终止」的流程说明：完整说明和徽标下短注，同一处状态分支只写一份 */
export function renewalProgress(
  renewal: Pick<ContractRenewal, 'status' | 'leader_name' | 'employee_reachable' | 'employee_notified'>,
): RenewalProgress {
  const leader = renewal.leader_name ? `部门负责人 ${renewal.leader_name}` : '部门负责人'
  switch (renewal.status) {
    case 'pending':
      return { hint: `已发飞书卡片，等${leader}确认`, note: '等部门负责人确认' }
    case 'agreed':
      if (renewal.employee_notified) {
        return { hint: `${leader}已同意，已通知员工本人，等签纸质合同`, note: '负责人已同意，待签约' }
      }
      if (!renewal.employee_reachable) {
        return { hint: `${leader}已同意；没找到员工的飞书账号，需线下通知本人`, note: '负责人已同意，需线下通知' }
      }
      return { hint: `${leader}已同意；员工本人的通知没发出去，需线下通知本人`, note: '负责人已同意，通知未送达' }
    case 'declined':
      return { hint: `${leader}选择不续签，合同到期即止`, note: '负责人选择不续签' }
    case 'terminated':
      return { hint: '人事标记终止，合同到期即止', note: '人事手动标记' }
    default:
      return { hint: '这条续签已结束', note: null }
  }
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
