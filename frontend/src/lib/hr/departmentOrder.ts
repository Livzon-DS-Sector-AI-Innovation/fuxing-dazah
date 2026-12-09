// 培训系统的部门顺序：培训管理里的部门下拉、页签、按部门的分组都用这一个顺序。
//
// 规则与后端 app/modules/hr/training_department_order.py 是同一份：那边管接口返回的顺序，
// 这边管取自部门表（部门管理页的顺序）、在页面里拼的下拉和页签。改规则两边一起改。
//
// 人事定的顺序（2026-12）：高管、QA、QC、菌种、发一、发二、提一、提二、提四、提五、提六、
// 精制、注册、生产、仓储、发酵工程、提炼半合成、提炼技术、安全、环保、设备、财务、采购、
// 人力、行政。
//
// 系统里存的是部门全名，且新旧组织架构并存（培训人员名单的体现部门还是「发酵工程一部 /
// 设备动力部」，员工档案已经是「发酵工程部 / 设备工程部 / 动力部」），所以按「关键字包含」
// 匹配，每个顺序位列出它名下的各种写法：
// - 自上而下逐条匹配、命中即定序：「发酵工程一部 / 二部」先于「发酵工程」命中，不会被并进后者；
// - 不在清单里的部门（新增部门、测试部门）排在清单之后，保持传入时的先后；
// - 「未分类」不是真实部门，固定垫底。
//
// 只管培训管理：部门管理、员工档案等页面的部门顺序不归这里管。

/** [顺序位的叫法, 命中它的关键字]，排列顺序即下拉顺序 */
export const TRAINING_DEPARTMENT_ORDER: ReadonlyArray<readonly [string, readonly string[]]> = [
  ['高管', ['高管']],
  ['QA', ['QA', '质量保证']],
  ['QC', ['QC', '质量控制']],
  ['菌种', ['菌种']],
  ['发一', ['发酵工程一部', '发酵一部']],
  ['发二', ['发酵工程二部', '发酵二部']],
  ['提一', ['提炼工程一部', '提炼一部']],
  ['提二', ['提炼工程二部', '提炼二部']],
  ['提四', ['提炼工程四部', '提炼四部']],
  ['提五', ['提炼工程五部', '提炼五部']],
  ['提六', ['提炼工程六部', '提炼六部']],
  ['精制', ['精制']],
  ['注册', ['注册']],
  ['生产', ['生产']],
  ['仓储', ['仓储']],
  ['发酵工程', ['发酵工程']],
  ['提炼半合成', ['提炼半合成']],
  ['提炼技术', ['提炼技术']],
  ['安全', ['安全']],
  ['环保', ['环保']],
  ['设备', ['设备', '动力']],
  ['财务', ['财务']],
  ['采购', ['采购']],
  ['人力', ['人力']],
  ['行政', ['行政']],
]

const UNLISTED_RANK = TRAINING_DEPARTMENT_ORDER.length
const UNCATEGORIZED_RANK = UNLISTED_RANK + 1
const UNCATEGORIZED = '未分类'

/** 部门在培训顺序里的位置，越小越靠前；不在清单里的并列，「未分类」垫底 */
export function trainingDepartmentRank(department: string | null | undefined): number {
  const name = (department ?? '').trim().toLowerCase()
  if (name === UNCATEGORIZED) return UNCATEGORIZED_RANK
  const index = TRAINING_DEPARTMENT_ORDER.findIndex(([, keywords]) =>
    keywords.some((keyword) => name.includes(keyword.toLowerCase())),
  )
  return index === -1 ? UNLISTED_RANK : index
}

/** 部门名按培训顺序排（去重、去掉空值），并列的保持传入时的先后 */
export function sortTrainingDepartments(
  departments: Iterable<string | null | undefined>,
): string[] {
  const names = [...departments].filter(
    (department): department is string => !!department && !!department.trim(),
  )
  return [...new Set(names)].sort(
    (a, b) => trainingDepartmentRank(a) - trainingDepartmentRank(b),
  )
}

/** 一组对象按各自的部门排成培训顺序，部门并列的保持原有先后；不改动传入的数组 */
export function sortByTrainingDepartment<T>(
  items: readonly T[],
  key: (item: T) => string | null | undefined,
): T[] {
  return [...items].sort(
    (a, b) => trainingDepartmentRank(key(a)) - trainingDepartmentRank(key(b)),
  )
}
