import type { CoaStandard } from '@/types/qa'

/** 「常用」一栏的上限，也是「要不要分组」的线：模板不超过这么多个时下拉一屏放得下，不分组。 */
const FREQUENT_LIMIT = 10

/** 停用的模板在下拉里的组标题：只用来找旧版本的记录，不进常用、不当默认选项。 */
export const INACTIVE_GROUP_LABEL = '已停用'

/** 下拉里的一个模板选项。label 供搜索匹配（代码、名称、客户），其余给富展示用。 */
export interface StandardPickLeaf {
  value: string
  label: string
  code: string
  name: string
  customer: string | null
  /** 累计登记数（未作废的登记，不等于已出具份数） */
  reportCount: number
  /** 这份模板已停用：不能再登记新记录，列出只为找到它名下已有的记录 */
  inactive?: boolean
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
 * 停用的模板不参与常用排名，统一收进末尾的「已停用」一组——默认选项永远落在启用中的模板上。
 * shortcut: 「常用」= 全公司累计登记数排名，不按人区分、也不能人工指定；
 * 要按人区分或人工置顶时，升级为模板上的星标字段。
 */
export function standardPickOptions(
  standards: readonly CoaStandard[]
): StandardPickEntry[] {
  const leafOf = (s: CoaStandard, inactive = false): StandardPickLeaf => ({
    value: s.id,
    label: `${s.code} ${s.name}${s.customer ? ` · ${s.customer}` : ''}${
      inactive ? `（${INACTIVE_GROUP_LABEL}）` : ''
    }`,
    code: s.code,
    name: s.name,
    customer: s.customer,
    reportCount: s.report_count ?? 0,
    ...(inactive ? { inactive: true } : {}),
  })

  const running = standards.filter((s) => s.is_active !== false)
  const stopped = standards.filter((s) => s.is_active === false)

  let options: StandardPickEntry[]
  if (running.length <= FREQUENT_LIMIT) {
    options = running.map((s) => leafOf(s))
  } else {
    // 稳定排序：份数相同的保持接口顺序（代码序），第 10 名并列时落在谁身上可预期
    const frequent = running
      .filter((s) => (s.report_count ?? 0) > 0)
      .sort((a, b) => (b.report_count ?? 0) - (a.report_count ?? 0))
      .slice(0, FREQUENT_LIMIT)
    const frequentIds = new Set(frequent.map((s) => s.id))
    const rest = running.filter((s) => !frequentIds.has(s.id))
    options =
      frequent.length === 0 || rest.length === 0
        ? [...frequent, ...rest].map((s) => leafOf(s))
        : [
            { label: '常用', options: frequent.map((s) => leafOf(s)) },
            { label: '其它', options: rest.map((s) => leafOf(s)) },
          ]
  }
  if (stopped.length) {
    options = [
      ...options,
      { label: INACTIVE_GROUP_LABEL, options: stopped.map((s) => leafOf(s, true)) },
    ]
  }
  return options
}

/** 选项里的第一个模板：进页面、打开弹窗时默认选中它（停在「已停用」组时取组里第一个）。 */
export function firstStandardId(options: readonly StandardPickEntry[]): string | undefined {
  const first = options[0]
  if (!first) return undefined
  return 'options' in first ? first.options[0]?.value : first.value
}
