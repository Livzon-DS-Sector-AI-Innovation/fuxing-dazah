'use client'

// 题库（12-16 用户）：上传题库改成「解析 → 完善基础信息（主题 / SOP号）→ 入库」——主题从厂级培训计划
// 或年度培训计划的培训内容里选，选中的那条计划明细记在题库上；培训时（厂级一级 / 二级选题）
// 自动带出和这份计划关联的题库。文件类请求走 fetchHrUpload，读请求走 fetchHrJson（读操作不新增 Server Action）。
// 导入入库沿用 assessments.ts 的 importQuestionBankDocx（FormData 里多带主题 / SOP号 / 计划明细 ID）。

import { fetchHrJson, fetchHrUpload } from './_http'
import type { LinkedQuestionBank, QuestionBankParsePreview, QuestionBankPlanTopic } from '@/types/hr'

/** 解析题库文档（.docx）：只返回题目和文档里认到的主题 / 编号，不入库 */
export async function parseQuestionBankDocx(file: File): Promise<QuestionBankParsePreview> {
  const fd = new FormData()
  fd.append('file', file)
  const res = await fetchHrUpload<{ data: QuestionBankParsePreview }>(
    '/hr/question-bank/parse', fd, '解析题库文档失败',
  )
  return res.data
}

/** 题库主题的可选项：年度培训计划的培训内容（「厂级」那份 = 厂级培训计划，其余 = 年度培训计划） */
export async function fetchQuestionBankPlanTopics(params?: { year?: number; keyword?: string }): Promise<QuestionBankPlanTopic[]> {
  const qs = new URLSearchParams()
  if (params?.year) qs.set('year', String(params.year))
  if (params?.keyword) qs.set('keyword', params.keyword)
  const query = qs.toString()
  const res = await fetchHrJson<{ data: QuestionBankPlanTopic[] }>(
    `/hr/question-bank/plan-topics${query ? `?${query}` : ''}`, '加载培训计划的培训内容失败',
  )
  return res.data
}

/** 和一场培训关联的题库（培训时自动带出）：关联到同一条计划明细，或主题与这场培训一致 */
export async function fetchLinkedQuestionBank(params: {
  planItemId?: string | null; subject?: string | null; sopRecordId?: string | null
}): Promise<LinkedQuestionBank> {
  const qs = new URLSearchParams()
  if (params.planItemId) qs.set('plan_item_id', params.planItemId)
  if (params.subject) qs.set('subject', params.subject)
  if (params.sopRecordId) qs.set('sop_record_id', params.sopRecordId)
  const res = await fetchHrJson<{ data: LinkedQuestionBank }>(
    `/hr/question-bank/linked?${qs.toString()}`, '加载关联题库失败',
  )
  return res.data
}
