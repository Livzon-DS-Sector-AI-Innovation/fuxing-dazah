import type { TrainingRosterFilterParams, TrainingRosterFilters } from '@/types/hr'

/**
 * 培训人员名单的列头筛选状态 → 列表 / 导出接口的筛选参数。
 * 下拉列原样传；日期区间在状态里是 [起, 止]，拆成 <字段>_after / <字段>_before（都含当天）。
 * 列表与「下载名单」共用，保证「所见即所得」。
 */
export function rosterFiltersToParams(filters: TrainingRosterFilters): TrainingRosterFilterParams {
  const params: Record<string, string> = {}
  for (const [field, value] of Object.entries(filters)) {
    if (value == null || value === '') continue
    if (Array.isArray(value)) {
      if (value[0]) params[`${field}_after`] = value[0]
      if (value[1]) params[`${field}_before`] = value[1]
    } else {
      params[field] = value
    }
  }
  return params as TrainingRosterFilterParams
}
