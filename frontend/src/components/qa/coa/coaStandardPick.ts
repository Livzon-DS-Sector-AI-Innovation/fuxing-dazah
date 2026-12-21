import type { CoaStandard } from '@/types/qa'

/** 「常用」一栏的上限，也是「要不要分组」的线：模板不超过这么多个时下拉一屏放得下，不分组。 */
const FREQUENT_LIMIT = 10

/** 下拉里的一个模板选项。label 供搜索匹配（代码、名称、客户），其余给富展示用。 */
export interface StandardPickLeaf {
  value: string
  label: string
  code: string
  name: string
  customer: string | null
  /** 累计登记数（未作废的登记，不等于已出具份数） */
  reportCount: number
}

/** 一组选项：label 是组标题。 */
export interface StandardPickGroup {
  label: string
  options: StandardPickLeaf[]
}

export type StandardPickEntry = StandardPickLeaf | StandardPickGroup

/**
 * 模板下拉的选项：累计登记最多的前 FREQUENT_LIMIT 个置顶成「常用」一组，其余按接口给的
 * 代码顺序跟在「其它」一组。只返回新数组，不动入参（入参是 React Query 缓存里的数据）。
 * shortcut: 「常用」= 全公司累计登记数排名，不按人区分、也不能人工指定；
 * 要按人区分或人工置顶时，升级为模板上的星标字段。
 */
export function standardPickOptions(
  standards: readonly CoaStandard[]
): StandardPickEntry[] {
  const leafOf = (s: CoaStandard): StandardPickLeaf => ({
    value: s.id,
    label: `${s.code} ${s.name}${s.customer ? ` · ${s.customer}` : ''}`,
    code: s.code,
    name: s.name,
    customer: s.customer,
    reportCount: s.report_count ?? 0,
  })

  if (standards.length <= FREQUENT_LIMIT) return standards.map(leafOf)

  // 稳定排序：份数相同的保持接口顺序（代码序），第 10 名并列时落在谁身上可预期
  const frequent = standards
    .filter((s) => (s.report_count ?? 0) > 0)
    .sort((a, b) => (b.report_count ?? 0) - (a.report_count ?? 0))
    .slice(0, FREQUENT_LIMIT)
  const frequentIds = new Set(frequent.map((s) => s.id))
  const rest = standards.filter((s) => !frequentIds.has(s.id))
  if (frequent.length === 0 || rest.length === 0) return [...frequent, ...rest].map(leafOf)
  return [
    { label: '常用', options: frequent.map(leafOf) },
    { label: '其它', options: rest.map(leafOf) },
  ]
}

/** 选项里的第一个模板：进页面、打开弹窗时默认选中它。 */
export function firstStandardId(options: readonly StandardPickEntry[]): string | undefined {
  const first = options[0]
  if (!first) return undefined
  return 'options' in first ? first.options[0]?.value : first.value
}
