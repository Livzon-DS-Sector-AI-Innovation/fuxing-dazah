// 劳动合同批量导入的纯逻辑（不碰组件，可用 Node 直跑用例）。
// 核对页的结论分两层：后端识别时给的提示（flags），和录入人员改过之后前端按当前填的值
// 重新判定的「还差什么才能确认」。改了哪一项，就撤掉与它相关的旧提示。

import type { ContractImportFlag } from '@/types/hr'

const ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
const ID_CHECKS = '10X98765432'

/** 身份证号是否「18 位且校验位正确」（与后端同一套 GB 11643 校验）：核对页边输入边提示 */
export function idCardChecksumOk(value: string): boolean {
  const id = value.trim().toUpperCase()
  if (!/^\d{17}[\dX]$/.test(id)) return false
  let total = 0
  for (let i = 0; i < 17; i += 1) total += Number(id[i]) * ID_WEIGHTS[i]
  return ID_CHECKS[total % 11] === id[17]
}

/** 核对页一行当前填的值 */
export interface ImportDraft {
  employee_number: string | null
  term_kind: 'fixed' | 'open'
  /** YYYY-MM-DD */
  start_date: string | null
  end_date: string | null
}

/** 这一行还差什么才能确认（空数组 = 可以确认）。日期是 YYYY-MM-DD，按字符串比先后 */
export function draftProblems(draft: ImportDraft): string[] {
  const problems: string[] = []
  if (!draft.employee_number) problems.push('还没有对上员工')
  if (!draft.start_date) problems.push('缺合同起始日')
  if (draft.term_kind === 'fixed') {
    if (!draft.end_date) problems.push('缺合同到期日；无固定期限的请改选期限')
    else if (draft.start_date && draft.end_date <= draft.start_date) problems.push('到期日应晚于起始日')
  }
  return problems
}

export type ImportReviewState = 'ready' | 'check' | 'blocked' | 'confirmed'

/** 改了员工就撤掉的提示（对人相关的结论按新选的人重新算，后端在推算次数时还会再判一遍） */
const MATCH_FLAG_CODES = [
  'unmatched', 'ambiguous', 'name_conflict', 'number_conflict', 'departed',
  'matched_by_filename', 'matched_by_handwriting', 'id_not_in_roster',
]
const TERM_FLAG_CODES = ['term_missing', 'start_missing', 'end_missing', 'period_invalid', 'term_inconsistent']

/** 录入人员改了哪一项，就撤掉与它相关的旧提示（返回新的提示列表）。
 *  身份证号是只读展示，没有它的改动；按身份证号对人的结论归在「员工」这一类里撤掉 */
export function dropStaleFlags(flags: ContractImportFlag[], changed: 'employee' | 'term'): ContractImportFlag[] {
  const stale = changed === 'employee' ? MATCH_FLAG_CODES : TERM_FLAG_CODES
  return flags.filter((flag) => !stale.includes(flag.code))
}

/** 核对行的状态：已确认 / 必须先改对（缺员工、期限不自洽、员工已离职）/ 请人看一眼（有提示）/ 可直接确认 */
export function reviewState(row: {
  confirmed: boolean
  problems: string[]
  flags: ContractImportFlag[]
}): ImportReviewState {
  if (row.confirmed) return 'confirmed'
  if (row.problems.length > 0 || row.flags.some((f) => f.level === 'error')) return 'blocked'
  if (row.flags.length > 0) return 'check'
  return 'ready'
}

export const IMPORT_STATE_TEXT: Record<ImportReviewState, string> = {
  ready: '可直接确认',
  check: '请确认',
  blocked: '需处理',
  confirmed: '已确认',
}

/** 推算签订次数的请求没成功：先不让导入（手上还是上一次的旧结果），点「重新推算」 */
export const SEQUENCE_FAILED_FLAG: ContractImportFlag = {
  level: 'error',
  code: 'sequence_failed',
  text: '签订次数没有推算成功（网络或服务异常）：请点下方「重新推算」',
}

/** 这一行现在能不能导入：推不出次数，或者次数上还有必须处理的问题（撞号、填错、已离职）都不能 */
export function seqBlocked(row: { seq_no: number | null; seq_flags: ContractImportFlag[] }): boolean {
  return row.seq_no == null || row.seq_flags.some((flag) => flag.level === 'error')
}

/** 身份证号给人看的写法：列表里只露前 6 后 4（核对面板里给全值，要逐位对） */
export function maskIdCard(value: string): string {
  const id = value.trim()
  if (!id) return id
  // 长度 ≤10 时「前6后4」会露出全串（0 个星），改只露后 4 位
  if (id.length <= 10) return `${'*'.repeat(Math.max(id.length - 4, 2))}${id.slice(-4)}`
  return `${id.slice(0, 6)}${'*'.repeat(id.length - 10)}${id.slice(-4)}`
}

export function formatSize(size: number): string {
  if (size > 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)}MB`
  return `${Math.max(1, Math.round(size / 1024))}KB`
}

/** 签订次数的文字（与后端 seq_label 同口径） */
export function seqLabel(seqNo: number): string {
  if (seqNo <= 1) return '第一次签订'
  if (seqNo === 2) return '第二次续签'
  if (seqNo === 3) return '第三次续签'
  return `第 ${seqNo} 次续签`
}
