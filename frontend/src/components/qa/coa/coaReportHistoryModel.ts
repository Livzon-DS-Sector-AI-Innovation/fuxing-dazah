/** 一份 COA 登记的「历史」：出具留档与修改记录合成一条时间线。纯逻辑，Node 可直跑。 */

import type { CoaRenderRecord, CoaReportLog } from '@/types/qa'

/**
 * 一次留档在这份登记里的身份。每次生成 / 打印 / 下载都会留一条档，所以留档条数
 * 不等于出具次数：首次是「出具」，同号再留一条是「再次出具」，换了流水号才是「重开」。
 */
export type RenderAction = 'issue' | 'reissue' | 'repeat'

export interface RenderNode {
  kind: 'render'
  at: string
  actor: string | null
  /** 这次出具写进 COA 的流水号；模板没标注流水号时为空 */
  serialNo: string | null
  action: RenderAction
  recordId: string
  filename: string
}

export interface LogNode {
  kind: 'log'
  at: string
  actor: string | null
  log: CoaReportLog
}

export type HistoryNode = RenderNode | LogNode

export interface ChangeRow {
  label: string
  before: string
  after: string
}

/** 与操作日志页同一套动作词表和颜色：登记蓝、编辑紫、作废红（出具是绿，见组件）。 */
export const LOG_META: Record<string, { label: string; color: string }> = {
  report_created: { label: '登记', color: 'blue' },
  report_updated: { label: '编辑', color: 'purple' },
  report_voided: { label: '作废', color: 'red' },
}

/** 一条编辑记录最多逐格列出这么多处，其余只报个数 */
const MAX_CHANGE_ROWS = 8

/** 这条留档是出具、重开还是同号再次出具：第一次留档是出具，之后看流水号有没有换。 */
function renderAction(index: number, ordered: CoaRenderRecord[]): RenderAction {
  if (index === 0) return 'issue'
  // 与上一次留档同号 = 同一份 COA 又生成了一遍（重复打印、下载），不是重开
  return ordered[index].serial_no === ordered[index - 1].serial_no ? 'repeat' : 'reissue'
}

/** 出具留档 + 修改记录合成一条时间线，新的在前。
 *  留档接口本身新的在前，这里先翻成从旧到新，才认得出哪次是首次出具、哪次换了号（重开）。 */
export function buildHistoryNodes(renders: CoaRenderRecord[], logs: CoaReportLog[]): HistoryNode[] {
  const ordered = [...renders].sort((a, b) => a.created_at.localeCompare(b.created_at))
  const renderNodes: HistoryNode[] = ordered.map((record, index) => ({
    kind: 'render' as const,
    at: record.created_at,
    actor: record.actor_name ?? null,
    serialNo: record.serial_no ?? null,
    action: renderAction(index, ordered),
    recordId: record.id,
    filename: record.filename,
  }))
  const logNodes: HistoryNode[] = logs.map((log) => ({
    kind: 'log' as const,
    at: log.created_at,
    actor: log.actor_name ?? null,
    log,
  }))
  return [...renderNodes, ...logNodes].sort((a, b) => b.at.localeCompare(a.at))
}

/** 修改记录节点里动作后面的一句说明，如「改了 2 处」。 */
export function logSummary(log: CoaReportLog): string {
  if (log.action === 'report_created') {
    const count = Object.keys(log.new_value ?? {}).length
    return `${log.extra.source === 'import' ? 'docx 导入' : '手工登记'}，录入 ${count} 项`
  }
  if (log.action === 'report_updated') {
    const labels = new Set([
      ...Object.keys(log.old_value ?? {}),
      ...Object.keys(log.new_value ?? {}),
    ])
    return `改了 ${log.extra.changed ?? labels.size} 处`
  }
  if (log.action === 'report_voided') {
    // 作废记录的 old_value 是 {值数量: N} 汇总，不是逐格快照
    const raw = log.old_value as Record<string, unknown> | null | undefined
    const count = raw?.值数量
    return `${typeof count === 'number' ? count : 0} 条检测结果作废`
  }
  return ''
}

function cellText(
  cell: { 值?: string | number | null; 备注?: string | null } | null | undefined
): string {
  if (!cell || cell.值 === undefined || cell.值 === null) return '（空）'
  return cell.备注 ? `${cell.值}（备注 ${cell.备注}）` : String(cell.值)
}

/** 一条编辑记录逐格改了什么：标签 + 前后值。只有「编辑」有逐格明细。 */
export function changeRows(log: CoaReportLog): { rows: ChangeRow[]; hidden: number } {
  if (log.action !== 'report_updated') return { rows: [], hidden: 0 }
  const before = log.old_value ?? {}
  const after = log.new_value ?? {}
  const labels = [...new Set([...Object.keys(before), ...Object.keys(after)])]
  return {
    rows: labels.slice(0, MAX_CHANGE_ROWS).map((label) => ({
      label,
      before: cellText(before[label]),
      after: cellText(after[label]),
    })),
    hidden: Math.max(0, labels.length - MAX_CHANGE_ROWS),
  }
}
