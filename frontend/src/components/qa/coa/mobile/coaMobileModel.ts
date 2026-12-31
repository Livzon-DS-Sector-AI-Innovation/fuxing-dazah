/** 移动端 COA 填报的纯逻辑：项目分组、批号候选、执行标准选项、草稿存取与提交载荷。
 *  纯函数，Node 可直跑用例。 */

import type {
  CoaMethodRow,
  CoaMethodValueInput,
  CoaProductField,
  CoaReportInput,
  CoaReportSearchItem,
  CoaStandardItem,
  CoaStandard,
} from '@/types/qa'
import {
  draftToValueInput,
  editResultDraft,
  emptyResultDraft,
  switchResultMode,
  toResultDraft,
} from '../coaResultDraft'
import type { CoaResultDraft, CoaResultMode } from '../coaResultDraft'
import { mergedRowLimitCounts } from '../coaSpecLimit'

export interface MethodGroup {
  /** 组名用的编号：这一组第一次见到的检验方法编号原文；没标方法的为 null（放最后一组） */
  key: string | null
  rows: CoaMethodRow[]
}

/** SOP 号末尾恰为 4 位数字时只取这 4 位；取不到就退回完整编号。 */
export function sopShortLabel(code: string): string | null {
  const match = /(?:^|[^\d])(\d{4})$/.exec(code.trim())
  return match ? match[1] : null
}

/** 编号末尾的连续数字（SOP.03.5246 → "5246"）：后端认「同一个检验方法」看的就是它，5246 与 SOP.03.5246 是一个。 */
function sopTailDigits(code: string): string | null {
  return /(\d+)$/.exec(code.trim())?.[1] ?? null
}

/** 分组排序用的末段数字；取不到的排在数字分组之后。 */
export function sopSortNumber(code: string): number | null {
  const digits = sopTailDigits(code)
  return digits === null ? null : Number(digits)
}

/** 检验方法编号之间怎么排：末段数字升序，取不到数字的排在其后（再按文字）。 */
function compareSopKeys(a: string, b: string): number {
  const numberA = sopSortNumber(a)
  const numberB = sopSortNumber(b)
  if (numberA !== null && numberB !== null) {
    if (numberA !== numberB) return numberA - numberB
  } else if (numberA !== null) {
    return -1
  } else if (numberB !== null) {
    return 1
  }
  return a.localeCompare(b, 'en', { numeric: true })
}

/** 按检验方法分组：组按 SOP 号末段数字升序，一行挂多个方法时归首个，没标方法的放最后一组。
 *  同一个方法两种写法（SOP.03.5246 / 5246）归一组——拆成两组的话，检验员填了一组就漏另一组。 */
export function groupRowsByMethod(rows: readonly CoaMethodRow[]): MethodGroup[] {
  const groups = new Map<string, { key: string; rows: CoaMethodRow[] }>()
  const unaligned: CoaMethodRow[] = []
  for (const row of rows) {
    const code = row.method_codes?.[0]
    if (!code) {
      unaligned.push(row)
      continue
    }
    const bucket = sopTailDigits(code) ?? code
    const group = groups.get(bucket)
    if (group) group.rows.push(row)
    else groups.set(bucket, { key: code, rows: [row] })
  }
  const sorted: MethodGroup[] = [...groups.values()].sort((a, b) => compareSopKeys(a.key, b.key))
  if (unaligned.length) sorted.push({ key: null, rows: unaligned })
  return sorted
}

/** 几个检验方法编号各自显示成什么：末尾恰为 4 位数字就只显示这 4 位，否则显示完整编号。
 *  入参是按末段数字分过桶的编号（见 groupRowsByMethod / methodSetOf）：不同的方法末四位必然不同，不用处理撞号。
 *  「检验结果」的分组表头和登记时的方法集合共用这一条，两边看到的编号一致。 */
export function sopLabels(keys: readonly (string | null)[]): (string | null)[] {
  return keys.map((key) => (key ? (sopShortLabel(key) ?? key) : null))
}

export interface MethodSet {
  /** 去重、排好序的检验方法编号，显示规则见 sopLabels */
  methods: string[]
  /** 没挂检验方法的项目数（没填过，或对过但质量标准里没有） */
  untagged: number
}

/** 一个执行标准里的检验方法集合：各项目挂的编号按末段数字归并去重，顺序与「检验结果」的分组一致。
 *  一个项目挂了多个编号时全部计入——这些方法这个标准都用得上，不管检验员录入时它归在哪一组。 */
export function methodSetOf(items: readonly Pick<CoaStandardItem, 'method_codes'>[]): MethodSet {
  const buckets = new Map<string, string>()
  let untagged = 0
  for (const item of items) {
    const codes = (item.method_codes ?? []).filter((code) => code.trim())
    if (codes.length === 0) untagged += 1
    for (const code of codes) {
      const bucket = sopTailDigits(code) ?? code
      if (!buckets.has(bucket)) buckets.set(bucket, code)
    }
  }
  const keys = [...buckets.values()].sort(compareSopKeys)
  const labels = sopLabels(keys)
  return {
    methods: keys.map((key, index) => labels[index] ?? key),
    untagged,
  }
}

export interface BatchCandidate {
  batchNo: string
  productName: string | null
  /** 这个批号登记了几份 COA */
  reports: number
}

/** 输入批号时的候选：相似匹配结果按批号去重（一个批号在每个模板下各一条记录）。
 *  后端的相似匹配也认流水号，那些不算批号候选，按「批号包含关键词」再筛一遍。
 *  关键词传后端返回的 query（已归一）：输入框原文可能带全角或零宽字符，拿它去比会漏。 */
export function batchCandidates(
  items: readonly CoaReportSearchItem[],
  keyword: string,
): BatchCandidate[] {
  const needle = keyword.trim().toLowerCase()
  const byBatch = new Map<string, BatchCandidate>()
  for (const item of items) {
    if (!item.batch_no.toLowerCase().includes(needle)) continue
    const key = item.batch_no.toLowerCase()
    const hit = byBatch.get(key)
    if (hit) hit.reports += 1
    else {
      byBatch.set(key, {
        batchNo: item.batch_no,
        productName: item.product?.name ?? null,
        reports: 1,
      })
    }
  }
  return [...byBatch.values()]
}

export interface StandardOption {
  value: string
  /** 模板编号，也是选中后显示的文字 */
  label: string
  /** 搜索用的文本：编号、执行标准、名称、客户、市场，都已小写 */
  keywords: string
  standard: CoaStandard
  /** 该批号在这个标准下已登记：置灰不可再选（避免重复登记同一个批号 + 标准） */
  disabled: boolean
}

/** 执行标准下拉的选项（入参已是启用中的）：按出具份数降序（常用的在前），再按编号。 */
export function standardPickOptions(
  standards: readonly CoaStandard[],
  registeredStandardIds: ReadonlySet<string>,
): StandardOption[] {
  return standards
    .map((standard) => ({
      value: standard.id,
      label: standard.code,
      keywords: [
        standard.code,
        standard.execution_standard,
        standard.name,
        standard.customer,
        standard.market,
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase(),
      standard,
      disabled: registeredStandardIds.has(standard.id),
    }))
    .sort(
      (a, b) =>
        (b.standard.report_count ?? 0) - (a.standard.report_count ?? 0) ||
        a.label.localeCompare(b.label),
    )
}

/** 搜索词按空白拆成几段，每段都要命中（「3205 达巴」= 编号段 + 客户名）。 */
export function matchStandard(option: StandardOption, input: string): boolean {
  const words = input.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return words.every((word) => option.keywords.includes(word))
}

// ─────────────────────── 草稿 ───────────────────────

const DRAFT_PREFIX = 'coa-mobile-draft:'

interface StoredDraft {
  mode: CoaResultMode
  raw: string
}

function storage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage
    // 飞书 WebView / 锁定模式下访问 localStorage 可能直接抛错：拿不到就不存草稿
  } catch {
    return null
  }
}

/** 草稿只存「形态 + 原文」，读回时按原文重推 num/text，规则与手敲一致。 */
export function readDraft(batchNo: string): Record<string, CoaResultDraft> {
  const raw = storage()?.getItem(DRAFT_PREFIX + batchNo)
  if (!raw) return {}
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return {}
    const drafts: Record<string, CoaResultDraft> = {}
    for (const [code, stored] of Object.entries(parsed as Record<string, StoredDraft>)) {
      if (!stored || typeof stored.raw !== 'string' || !stored.raw.trim()) continue
      const blank = switchResultMode(emptyResultDraft('number'), stored.mode === 'text' ? 'text' : 'num')
      drafts[code] = editResultDraft(blank, stored.raw)
    }
    return drafts
  } catch {
    return {}
  }
}

export function writeDraft(batchNo: string, overrides: Readonly<Record<string, CoaResultDraft>>): void {
  const store = storage()
  if (!store) return
  const key = DRAFT_PREFIX + batchNo
  const entries = Object.entries(overrides).filter(([, draft]) => draft.raw.trim())
  try {
    if (entries.length === 0) store.removeItem(key)
    else {
      store.setItem(
        key,
        JSON.stringify(
          Object.fromEntries(
            entries.map(([code, draft]) => [code, { mode: draft.mode, raw: draft.raw }]),
          ),
        ),
      )
    }
    // shortcut: 草稿不设过期，只在保存成功时清掉这个批号的；积累明显再限定只留最近几个批号
  } catch {
    // 写不进去（空间满 / 隐私模式）：本次仍可保存，只是重开不恢复
  }
}

export function clearDraft(batchNo: string): void {
  try {
    storage()?.removeItem(DRAFT_PREFIX + batchNo)
  } catch {
    // 同上，忽略
  }
}

/** 一行的输入草稿：本次改过的用改过的，没改过的由已登记的值派生（没登记过就是空）。 */
export function resultDraftOf(
  row: CoaMethodRow,
  overrides: Readonly<Record<string, CoaResultDraft>>,
): CoaResultDraft {
  return (
    overrides[row.code] ??
    (row.current ? toResultDraft(row.current) : emptyResultDraft(row.value_type))
  )
}

// ─────────────────────── 提交载荷 ───────────────────────

/** 本次改过且非空的结果：只带这些，没碰的格由后端原样保留。 */
export function changedValues(
  rows: readonly CoaMethodRow[],
  overrides: Readonly<Record<string, CoaResultDraft>>,
): CoaMethodValueInput[] {
  const values: CoaMethodValueInput[] = []
  for (const row of rows) {
    const draft = overrides[row.code]
    if (!draft?.raw.trim()) continue
    const input = draftToValueInput(row.code, draft)
    if (input) values.push({ code: row.code, value_num: input.value_num, value_text: input.value_text })
  }
  return values
}

/** 本次要保存的结果里有几项超限：合并行按最严的限度判（同桌面录入单）。只提醒、不拦保存。 */
export function limitCountsOf(
  rows: readonly CoaMethodRow[],
  overrides: Readonly<Record<string, CoaResultDraft>>,
): { overs: number; possible: number } {
  return mergedRowLimitCounts(rows, (row) => {
    const draft = overrides[row.code]
    return draft?.raw.trim() ? draft : undefined
  })
}

/** 模板的自定义批次字段（内置的品名 / 批号 / 流水号另有去处）。 */
export function customFieldsOf(fields: readonly CoaProductField[]): CoaProductField[] {
  return fields.filter((field) => !field.builtin)
}

/** 登记一份 COA 的载荷：批号来自页面顶部的批号，结果留空等检验员录。 */
export function buildRegisterInput(args: {
  standard: CoaStandard
  batchNo: string
  serialNo: string
  fields: readonly CoaProductField[]
  values: Readonly<Record<string, string>>
}): CoaReportInput {
  const batchData: Record<string, string> = {}
  for (const field of customFieldsOf(args.fields)) {
    const value = (args.values[field.key] ?? '').trim()
    if (value) batchData[field.key] = value
  }
  return {
    product_id: args.standard.product_id,
    standard_id: args.standard.id,
    batch_no: args.batchNo,
    serial_no: args.serialNo.trim() || null,
    batch_data: batchData,
  }
}
