'use server'

import { fetchHrApi } from './_helpers'
import type { ProbationReviewItem, ProbationSafetyExamItem } from '@/types/hr'

/** 转正评估列表 */
export async function fetchProbationReviews(status?: string): Promise<{ data: ProbationReviewItem[] }> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : ''
  return fetchHrApi(`/hr/probation-reviews${qs}`, { errorMessage: '获取转正评估失败' })
}

/** 推送「请发起转正申请」通知卡片给员工本人（员工在飞书审批里发起转正申请） */
export async function notifyProbationStart(employeeId: string): Promise<{
  code: number; message: string
}> {
  return fetchHrApi(`/hr/employees/${employeeId}/notify-probation-start`, {
    method: 'POST',
    errorMessage: '推送转正发起通知失败',
  })
}

/**
 * HR 确认生效（兜底：源表回写失败重试 / 线下沟通完毕直接生效）。
 * 「建议延长待HR处理」的记录必须传 action：extend 按建议延长 / approve 按通过生效。
 */
export async function finalizeProbationReview(
  id: string, hrNote?: string, action?: 'extend' | 'approve',
): Promise<{ code: number; message: string }> {
  return fetchHrApi(`/hr/probation-reviews/${id}/finalize`, {
    method: 'POST',
    body: JSON.stringify({ hr_note: hrNote || null, action: action ?? null }),
    errorMessage: '确认失败',
  })
}

/** 取消进行中的评估 */
export async function cancelProbationReview(id: string): Promise<{ ok: true; data: { code: number; message: string } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/probation-reviews/${id}/cancel`, {
    method: 'POST',
    errorMessage: '取消失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '取消失败' }
  }
}

/** 安全考试结果列表（重点岗位 60 天节点） */
export async function fetchProbationSafetyExams(employeeId?: string): Promise<{ data: ProbationSafetyExamItem[] }> {
  const qs = employeeId ? `?employee_id=${encodeURIComponent(employeeId)}` : ''
  return fetchHrApi(`/hr/probation-safety-exams${qs}`, { errorMessage: '获取安全考试记录失败' })
}

/** 录入安全考试结果（安全办） */
export async function createProbationSafetyExam(input: {
  employee_id: string
  exam_date: string
  passed: boolean
  score?: number
  remark?: string
}): Promise<{ code: number; message: string }> {
  return fetchHrApi('/hr/probation-safety-exams', {
    method: 'POST',
    body: JSON.stringify(input),
    errorMessage: '录入安全考试结果失败',
  })
}

/** 删除安全考试记录（软删） */
export async function deleteProbationSafetyExam(id: string): Promise<{ ok: true; data: { code: number; message: string } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/probation-safety-exams/${id}`, {
    method: 'DELETE',
    errorMessage: '删除考试记录失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除考试记录失败' }
  }
}
