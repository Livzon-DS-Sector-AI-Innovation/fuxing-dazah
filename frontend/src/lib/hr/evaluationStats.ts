import type { SopEvaluationStats } from '@/types/hr'

/** 评估表统计随机预填：实到=应到−病假−产假，优秀按 20%~60% 随机（至少 1 人），其余合格。
 *  从 sop-training/SopMaterialsModal 挪来：hooks 不该反向 import UI 组件文件（分层倒置），
 *  组件与 hooks 都从这里引。 */
export function randomStats(base: { expected_count: number; sick_leave?: number; maternity_leave?: number }): SopEvaluationStats {
  const actual = Math.max(base.expected_count - (base.sick_leave || 0) - (base.maternity_leave || 0), 0)
  const exam = actual
  const excellent = exam > 0
    ? Math.min(Math.max(1, Math.round(exam * (0.2 + Math.random() * 0.4))), exam)
    : 0
  return { actual_count: actual, exam_count: exam, excellent_count: excellent, qualified_count: exam - excellent }
}
