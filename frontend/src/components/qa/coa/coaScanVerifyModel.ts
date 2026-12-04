// COA 校验报告的纯展示逻辑与分批策略：把后端的校验结果翻成给人看的文字。
// 不含 React，可直接用 Node 跑用例。
import type {
  CoaScanCheckStatus,
  CoaScanFinding,
  CoaScanSection,
  CoaScanSeverity,
  CoaScanSignCell,
  CoaScanStandardOption,
  CoaScanVerifyResult,
  CoaScanVerifyStatus,
} from '@/types/qa'

/** 一次请求最多带的份数：后端同时识别 3 份，再多也只是排队；
 *  按这个粒度分批，单次请求 20~40 秒内返回，不会拖到代理超时。 */
export const SCAN_CHUNK_SIZE = 3

export type ScanTone = 'success' | 'warning' | 'error' | 'neutral'

export const STATUS_META: Record<CoaScanVerifyStatus, { tone: ScanTone; label: string }> = {
  passed: { tone: 'success', label: '通过' },
  issues: { tone: 'error', label: '有问题' },
  review: { tone: 'warning', label: '需人工核对' },
  unmatched: { tone: 'warning', label: '未匹配标准' },
  failed: { tone: 'neutral', label: '校验失败' },
}

const SECTION_ORDER: CoaScanSection[] = ['batch', 'result', 'conclusion', 'signature', 'report']

export const SECTION_LABELS: Record<CoaScanSection, string> = {
  report: '报告识别',
  batch: '批次信息',
  result: '检测结果',
  conclusion: '结论',
  signature: '签字栏',
}

export const SEVERITY_LABELS: Record<CoaScanSeverity, string> = {
  fail: '问题',
  review: '需核对',
  info: '提示',
}

/** 一格判定的短标记；pass 不标。 */
export const STATUS_LABELS: Record<CoaScanCheckStatus, string | null> = {
  pass: null,
  fail: '不合格',
  review: '需核对',
  missing: '缺项',
  unaligned: '未对应',
  extra: '标准外',
}

export function chunk<T>(items: T[], size: number = SCAN_CHUNK_SIZE): T[][] {
  const out: T[][] = []
  for (let index = 0; index < items.length; index += size) out.push(items.slice(index, index + size))
  return out
}

/** 结论下面那段解释：说清这次核了什么、凭什么这么判。 */
export function statusTitle(result: CoaScanVerifyResult): string {
  const { fail, review } = result.counts
  switch (result.status) {
    case 'passed':
      return '校验通过，没有发现问题'
    case 'issues':
      return review
        ? `发现 ${fail} 处问题，另有 ${review} 处需要人工核对`
        : `发现 ${fail} 处问题`
    case 'review':
      return `没有确定的问题，有 ${review} 处需要人工核对`
    case 'unmatched':
      return '没有对上客户标准，选择后重新校验'
    case 'failed':
      return '这份文件没有校验成'
  }
}

export function statusExplanation(result: CoaScanVerifyResult): string {
  switch (result.status) {
    case 'passed':
      return '批次信息、检测结果、结论和签字栏都对照客户标准核过，没有发现问题。'
    case 'issues':
      return '下面列出的问题请对照右侧扫描页确认；识别可能有偏差，以纸质原件为准。'
    case 'review':
      return '规则没能对这几处下结论，请对照右侧扫描页人工核对。'
    case 'unmatched':
      return result.report?.report_no
        ? `COA 上的报告编号是 ${result.report.report_no}，系统里没有这个编号的客户标准。`
        : '没能从 COA 上识别出报告编号，无法自动匹配客户标准。'
    case 'failed':
      return result.error ?? '请稍后重试。'
  }
}

export interface FindingGroup {
  section: CoaScanSection
  label: string
  findings: CoaScanFinding[]
}

/** 问题清单按板块分组（固定板块顺序）；没有要处理的不出组。 */
export function groupFindings(findings: CoaScanFinding[]): FindingGroup[] {
  const bySection = Object.groupBy(findings, (finding) => finding.section)
  return SECTION_ORDER.flatMap((section) => {
    const group = bySection[section] ?? []
    return group.length ? [{ section, label: SECTION_LABELS[section], findings: group }] : []
  })
}

export interface ScanDetailRow {
  key: string
  group: '批次信息' | '检测项目' | '结论'
  name: string
  /** 标准要求（只有检测项目有） */
  standard: string | null
  /** COA 上识别到的内容 */
  recognized: string | null
  status: CoaScanCheckStatus
  message: string | null
}

/** 逐项明细：批次信息、检测项目、结论合成一张表；默认只列有问题的格。 */
export function detailRows(result: CoaScanVerifyResult, showAll: boolean): ScanDetailRow[] {
  const rows: ScanDetailRow[] = [
    ...result.fields.map((field) => ({
      key: `field:${field.key}`,
      group: '批次信息' as const,
      name: field.label,
      standard: null,
      recognized: field.value || null,
      status: field.status,
      message: field.message,
    })),
    ...result.items.map((item, index) => ({
      key: item.item_id ? `item:${item.item_id}` : `extra:${index}`,
      group: '检测项目' as const,
      name: item.name,
      standard: item.spec_text,
      recognized: item.recognized,
      status: item.status,
      message: item.message,
    })),
  ]
  if (result.conclusion) {
    rows.push({
      key: 'conclusion',
      group: '结论',
      name: '结论',
      standard: null,
      recognized: result.conclusion.text,
      status: result.conclusion.status,
      message: result.conclusion.message,
    })
  }
  return showAll ? rows : rows.filter((row) => row.status !== 'pass')
}

/** 签字栏一格的文字：空白、看不清要有说法，不能留成空。 */
export function signatureCellText(cell: CoaScanSignCell): string {
  if (cell.status === 'blank' || cell.content_type === 'none') return cell.text || '（空白）'
  if (cell.status === 'unclear') return cell.text || '（看不清）'
  return cell.text || '（有笔迹但无法辨认）'
}

export function formatElapsed(ms: number): string {
  return `${Math.max(1, Math.round(ms / 1000))} 秒`
}

/** 客户标准候选的下拉显示名：产品 + 编号 + 名称，同名标准靠产品区分。 */
export function standardOptionLabel(standard: CoaScanStandardOption): string {
  return [
    standard.product_code ?? '',
    standard.product_name ?? '',
    standard.code,
    standard.name,
  ]
    .filter(Boolean)
    .join(' ')
}
