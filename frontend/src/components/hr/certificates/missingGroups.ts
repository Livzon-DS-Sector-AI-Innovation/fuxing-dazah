// 缺件清单的汇总与筛选（纯函数，不碰组件，便于 Node 直跑用例）。
// 后端按「员工 × 类别」逐行返回应交未交的证件，顺序不固定；这里按人合并、同部门的人排在一起，
// 并算出每类证件各有多少人没交——页签上的筛选胶囊和应交配置里的「目前未交」都用它。

import type { CertificateCategory, MissingCertificateItem } from '@/types/hr'

/** 一位员工的缺件：页面上一人一行，便于催收 */
export interface MissingGroup {
  employee_id: string
  employee_name: string
  employee_number: string
  department: string
  is_key_position: boolean
  missing: MissingCertificateItem[]
}

/** 工号按数字比：位数不同的工号（如 99 与 100）也能排对；没有工号的排在后面 */
export function compareEmployeeNumber(a: string, b: string): number {
  if (a === b) return 0
  if (!a) return 1
  if (!b) return -1
  return a.localeCompare(b, 'en', { numeric: true })
}

/** 按人合并缺件；同部门的挨着排（部门名称升序），部门内按工号 */
export function groupMissingCertificates(items: MissingCertificateItem[]): MissingGroup[] {
  const byEmployee = new Map<string, MissingGroup>()
  for (const item of items) {
    const group = byEmployee.get(item.employee_id)
    if (group) {
      group.missing.push(item)
    } else {
      byEmployee.set(item.employee_id, {
        employee_id: item.employee_id,
        employee_name: item.employee_name ?? '',
        employee_number: item.employee_number ?? '',
        department: item.department ?? '',
        is_key_position: !!item.is_key_position,
        missing: [item],
      })
    }
  }
  const groups = [...byEmployee.values()]
  return groups.sort(
    (a, b) =>
      a.department.localeCompare(b.department, 'zh-Hans-CN') ||
      compareEmployeeNumber(a.employee_number, b.employee_number),
  )
}

export interface MissingGroupFilter {
  department?: string
  category?: CertificateCategory
  keyword?: string
}

/** 部门精确匹配；缺件类别命中该人的任意一件；关键词匹配姓名 / 工号 / 部门 */
export function filterMissingGroups(
  groups: MissingGroup[],
  filter: MissingGroupFilter,
): MissingGroup[] {
  const keyword = filter.keyword?.trim() ?? ''
  return groups.filter((g) => {
    if (filter.department && g.department !== filter.department) return false
    if (filter.category && !g.missing.some((m) => m.category === filter.category)) return false
    if (
      keyword &&
      !g.employee_name.includes(keyword) &&
      !g.employee_number.includes(keyword) &&
      !g.department.includes(keyword)
    ) {
      return false
    }
    return true
  })
}

/** 每类证件各有多少人没交（一人一类在后端只有一行，所以直接数行） */
export function countMissingByCategory(
  groups: MissingGroup[],
): Partial<Record<CertificateCategory, number>> {
  const counts: Partial<Record<CertificateCategory, number>> = {}
  for (const g of groups) {
    for (const m of g.missing) counts[m.category] = (counts[m.category] ?? 0) + 1
  }
  return counts
}

export function missingTotal(groups: MissingGroup[]): number {
  return groups.reduce((sum, g) => sum + g.missing.length, 0)
}
