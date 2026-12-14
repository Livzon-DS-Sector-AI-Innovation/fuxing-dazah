'use client'

import { useCallback, useMemo, useState } from 'react'
import { randomStats } from '@/lib/hr'
import type { SopEvaluationStats } from '@/types/hr'

/** 评估表默认统计：名单人员全部实到、全部参加考核，优秀按 20%~60% 随机（至少 1 人），其余合格 */
export function defaultEvaluationStats(count: number): SopEvaluationStats | null {
  // 请假的人（员工状态非在岗）不在名单里（评估表「缺席原因」栏另行列示），所以实到基数就是名单人数
  return count > 0
    ? randomStats({ expected_count: count, sick_leave: 0, maternity_leave: 0, personal_leave: 0 })
    : null
}

/** 统计填得不对时返回提示文字；留空（null）或填对返回 '' */
export function evaluationStatsIssue(stats: SopEvaluationStats | null, expected: number): string {
  if (!stats) return ''
  if (stats.actual_count > expected) return `实到人数不能超过应到人数（${expected}）`
  if (stats.exam_count > stats.actual_count) return '参加考核人数不能超过实到人数'
  if (stats.excellent_count > stats.exam_count) return '优秀人数不能超过参加考核人数'
  // 合格由「参加考核 − 优秀」算出、不给输入；不合格恒 0
  if (stats.qualified_count !== stats.exam_count - stats.excellent_count) {
    return '合格人数 = 参加考核 − 优秀，请重新填写优秀人数'
  }
  return ''
}

/**
 * 培训效果评估表的统计（通知页的预览与导出共用）：名单人员默认全部实到，优秀/合格按比例预填，
 * 可改、可清空（null = 统计区留空）。
 *
 * 改过的统计跟着那份名单走——名单一换就不沿用，渲染时回落到新名单的默认值
 * （不用 effect 复位：渲染期直接按「这份名单有没有改过」取值）。
 */
export function useEvaluationStats(names: readonly string[]) {
  const key = names.join('|')
  // 键用整份名单（不是人数）：两份同人数的名单要各自生成默认统计，不能沿用上一份的随机数
  // eslint-disable-next-line react-hooks/exhaustive-deps -- names.length 由 key 派生（同人数不同名单必须重算）
  const defaultStats = useMemo(() => defaultEvaluationStats(names.length), [key])
  const [edit, setEdit] = useState<{ key: string; stats: SopEvaluationStats | null } | null>(null)
  const stats = edit && edit.key === key ? edit.stats : defaultStats
  const setStats = useCallback(
    (next: SopEvaluationStats | null) => setEdit({ key, stats: next }),
    [key],
  )
  return [stats, setStats] as const
}
