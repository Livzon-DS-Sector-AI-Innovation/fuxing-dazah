// 劳动合同前端纯逻辑：行内「下一步」、环节导轨、步骤条条目、到期提示、通知留痕文案。
// 口径与后端 repository.todo_expr 一致（每个待办对应行上一个动作），不碰组件，便于 Node 直跑用例。

import type { ContractNotice, ContractProgressStep, LaborContract } from '@/types/hr'

export type RowActionKind = 'decide' | 'renew' | 'stamp' | 'deliver' | 'archive' | 'transfer'

export interface RowAction {
  kind: RowActionKind
  /** 行内按钮文字（与详情抽屉「下一步」标题同一套说法） */
  label: string
  /** 给办事员看的一句说明：这一步谁做什么 */
  hint: string
}

/** 续签流程五个待办环节的口径键（都是 stats 里的键） */
export type ContractStageKey = 'pending_dept_approval' | 'to_renew' | 'to_stamp' | 'to_deliver' | 'to_archive'

/** 续签流程的五个待办环节，按办理先后排列；键名与后端 /labor-contracts/stats 一致。
 *  员工到人事办公室领取合同即签收，没有领取后的线上签字 */
export const CONTRACT_STAGE_CARDS: { key: ContractStageKey; title: string; hint: string }[] = [
  { key: 'pending_dept_approval', title: '待部门审批', hint: '部门负责人登记同意或不同意续签' },
  { key: 'to_renew', title: '待续签', hint: '部门已同意，办理续签生成新合同' },
  { key: 'to_stamp', title: '待盖章', hint: '续签的新合同由员工签字、公司盖章后登记' },
  { key: 'to_deliver', title: '待领取', hint: '盖章后通知员工领取原件，领取即签收' },
  { key: 'to_archive', title: '待归档', hint: '员工已领取：上传扫描件归档' },
]

/** 异常分支：合同到期未续签（不算在「需要处理」里，导轨上单列） */
export const CONTRACT_EXPIRED_CARD: { key: 'expired_unrenewed'; title: string; hint: string } = {
  key: 'expired_unrenewed', title: '到期未续签', hint: '合同已到期但没有续签：登记部门意见，或转入离职办理',
}

/** 五个环节 + 到期未续签（人事看板待办栏与深链用的全集） */
export const CONTRACT_TODO_CARDS = [...CONTRACT_STAGE_CARDS, CONTRACT_EXPIRED_CARD]

/** 「需要处理」= 五个环节待办的合计（后端 attention_total，不含到期未续签） */
export const ATTENTION_HINT = '部门审批、续签、盖章、领取、归档各环节待办的合同都在这里'

type RowShape = Pick<
  LaborContract,
  'status' | 'origin' | 'dept_decision' | 'stamped_at' | 'delivered_at' | 'archive_status'
>

const RENEW: RowAction = { kind: 'renew', label: '办理续签', hint: '部门已同意续签：办理续签，生成新合同' }
const ARCHIVE: RowAction = { kind: 'archive', label: '上传扫描件', hint: '员工已领取合同：上传扫描件归档' }

/** 合同现在该做什么（与后端待办口径一致）；不需要处理的返回 null */
export function rowNextAction(row: RowShape): RowAction | null {
  if (row.status === 'terminated' || row.status === 'superseded') return null
  if (row.status === 'expired_unrenewed') {
    return { kind: 'transfer', label: '转离职办理', hint: '合同已到期未续签：登记部门意见，或为员工发起离职办理' }
  }
  if (row.status === 'pending_renewal') {
    if (row.dept_decision === 'agree') return RENEW
    if (row.dept_decision === 'disagree') return null
    return { kind: 'decide', label: '登记部门意见', hint: '等部门负责人给出同意 / 不同意续签的意见' }
  }
  if (row.status === 'renewing') return RENEW
  // status = active
  if (row.delivered_at) return row.archive_status === 'archived' ? null : ARCHIVE
  if (row.stamped_at) return { kind: 'deliver', label: '登记已领取', hint: '已盖章：员工到人事办公室领取原件后登记' }
  if (row.origin === 'renewal') return { kind: 'stamp', label: '登记盖章', hint: '续签的新合同：员工签字、公司盖章后登记' }
  return null
}

/** 没有待办时「下一步」列的说明文字 */
export function rowIdleText(row: Pick<LaborContract, 'status'>): string {
  if (row.status === 'terminated') return '已终止'
  if (row.status === 'superseded') return '已续签'
  return '正常履约中'
}

/** 步骤条条目（antd Steps 的 items；content 在 antd 6.6 里替代已弃用的 description） */
export interface StepItem {
  title: string
  status: 'wait' | 'process' | 'finish' | 'error'
  disabled: boolean
  /** 这一步的说明（后端 note，如「已签订生效」） */
  note?: string
  /** 这一步完成的时间（MM-DD HH:mm，本地时区） */
  time?: string
}

/** 后端的六步进度 → 步骤条。后端可能给出多个「进行中」（如存量合同同时在部门审批与归档）：
 *  只把第一个画成进行中，其余按等待处理；跳过的置灰。 */
export function toStepItems(progress: ContractProgressStep[] | undefined | null): StepItem[] {
  let seenCurrent = false
  return (progress || []).map((step) => {
    const base = { title: step.title, disabled: false, note: step.note || undefined, time: step.at ? formatAt(step.at) : undefined }
    if (step.state === 'done') return { ...base, status: 'finish' }
    if (step.state === 'skipped') return { ...base, status: 'wait', disabled: true }
    if (step.state === 'current' && !seenCurrent) {
      seenCurrent = true
      return { ...base, status: 'process' }
    }
    return { ...base, status: 'wait' }
  })
}

/** ISO 时间 → MM-DD HH:mm（本地时区）；空值或无法解析返回空串 */
function formatAt(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 公告期天数（与「到期窗口」第一个选项同口径） */
export const NOTICE_PERIOD_DAYS = 50

export interface ExpiryNote {
  text: string
  tone: 'warning' | 'risk'
}

/** 距到期日（EndDate 当天 24 点才算过完）：生效中 / 公告期 / 续签办理中且在公告期内 → 「N 天后到期」；
 *  到期未续签 → 「已到期 N 天 / N 个月 / N 年 M 个月」；其余不提示。日期按本地时区的当天零点算，不受访问时刻影响。 */
export function contractExpiryNote(
  row: Pick<LaborContract, 'status' | 'end_date'>,
  now: Date = new Date(),
): ExpiryNote | null {
  if (!row.end_date) return null // 无固定期限
  const end = new Date(`${row.end_date}T00:00:00`)
  if (Number.isNaN(end.getTime())) return null
  const days = Math.ceil((end.getTime() - now.getTime()) / 86400000)
  if (row.status === 'expired_unrenewed') {
    if (days >= 0) return null
    return { text: `已到期 ${overdueText(end, now, -days)}`, tone: 'risk' }
  }
  if (row.status === 'active' || row.status === 'pending_renewal' || row.status === 'renewing') {
    if (days < 0 || days > NOTICE_PERIOD_DAYS) return null
    return { text: days === 0 ? '今天到期' : `${days} 天后到期`, tone: 'warning' }
  }
  return null
}

/** 逾期时长：不满两个月按天，不满一年按整月，之后「年 月」都写出来（存量里逾期七八年的不少，折成月不好读）。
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

const NOTICE_KIND_LABELS: Record<string, string> = {
  dept_approval: '部门审批提醒',
  renew: '续签通知',
  collect: '领取通知',
}

/** 通知类型文案；存量留痕里早期下线的类型（如签字提醒）统一按「历史通知」展示 */
export function noticeKindLabel(kind: string): string {
  return NOTICE_KIND_LABELS[kind] ?? '历史通知'
}

export interface NoticeStatusMeta {
  label: string
  color: string
}

/** 通知留痕状态：skipped 多为「员工没有飞书账号」，要看 error_message 说明原因 */
export function noticeStatusMeta(status: ContractNotice['status']): NoticeStatusMeta {
  if (status === 'sent') return { label: '已送达', color: 'success' }
  if (status === 'failed') return { label: '发送失败', color: 'error' }
  return { label: '未发送', color: 'default' }
}
