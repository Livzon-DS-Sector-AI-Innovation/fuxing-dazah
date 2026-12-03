'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, SopSummaryItem, TaskAttachment, TaskCoaReportItem, TaskReviewRecord, TestResultItem, TestTaskDetail, TestTaskListItem, TestTaskStatus } from '@/types/quality'

export async function createTestTask(data: {
  product_name: string
  batch_number: string
  production_date?: string
  expiry_date?: string
  specification?: string
  form_id?: string
  report_date?: string
  culture_days?: number
  standard_document_id?: string
  standard_document_ids?: string[]
  standard_item_ids?: string[]
}): Promise<ActionResult<{ message: string; data: TestTaskDetail }>> {
  return qualityFetch<{ message: string; data: TestTaskDetail }>(`/api/v1/quality/tasks`, { method: 'POST', json: data, fallback: '创建检验任务失败' })
}

export async function updateTestTaskReportDate(taskId: string, reportDate: string | null): Promise<ActionResult<{ message: string; data: TestTaskDetail }>> {
  return qualityFetch<{ message: string; data: TestTaskDetail }>(`/api/v1/quality/tasks/${taskId}/report-date`, { method: 'PUT', json: { report_date: reportDate }, fallback: '更新出报日期失败' })
}

export async function fetchTestTasks(product_name?: string, status?: TestTaskStatus, page = 1, report_date?: string, fileNo?: string): Promise<ActionResult<{ data: TestTaskListItem[]; meta: { total: number } }>> {
  const params = new URLSearchParams()
  if (product_name) params.set('product_name', product_name)
  if (status) params.set('status', status)
  if (report_date) params.set('report_date', report_date)
  if (fileNo) params.set('file_no', fileNo)
  params.set('page', String(page))
  params.set('page_size', '20')
  return qualityFetch<{ data: TestTaskListItem[]; meta: { total: number } }>(`/api/v1/quality/tasks?${params.toString()}`, { fallback: '获取检验任务失败' })
}

export async function fetchTaskSopSummary(product_name?: string): Promise<ActionResult<SopSummaryItem[]>> {
  const params = new URLSearchParams()
  if (product_name) params.set('product_name', product_name)
  const qs = params.toString() ? `?${params.toString()}` : ''
  const res = await qualityFetch<{ items?: SopSummaryItem[] } | null>(`/api/v1/quality/tasks/summary${qs}`, { pick: 'data', fallback: '获取按 SOP 汇总失败' })
  // 明细在 data.items；没有数据时给空数组而不是 null
  return res.success ? { success: true, data: res.data?.items || [] } : res
}

export async function fetchTestTaskDetail(id: string): Promise<ActionResult<TestTaskDetail>> {
  return qualityFetch<TestTaskDetail>(`/api/v1/quality/tasks/${id}`, { pick: 'data', fallback: (status) => status === 404 ? '任务不存在或已删除' : '获取检验任务详情失败' })
}

export async function updateTestResults(taskId: string, results: { result_id: string; result_text?: string | null; result_value?: number | null; is_pass?: boolean | null }[]): Promise<ActionResult<{ message: string; data: TestTaskDetail }>> {
  return qualityFetch<{ message: string; data: TestTaskDetail }>(`/api/v1/quality/tasks/${taskId}/results`, { method: 'PUT', json: { results }, fallback: '保存结果失败' })
}

export async function addTestResult(taskId: string, data: { item_name: string; category?: string; sop_no?: string; standard_text?: string; operator?: string; limit_min?: number | null; limit_max?: number | null; method_source?: string; remark?: string }): Promise<ActionResult<{ message: string; data: TestResultItem }>> {
  return qualityFetch<{ message: string; data: TestResultItem }>(`/api/v1/quality/tasks/${taskId}/results`, { method: 'POST', json: data, fallback: '追加项目失败' })
}

export async function generateTaskReports(taskId: string): Promise<ActionResult<{ message: string; data: TaskCoaReportItem[] }>> {
  return qualityFetch<{ message: string; data: TaskCoaReportItem[] }>(`/api/v1/quality/tasks/${taskId}/report`, { method: 'POST', json: {}, fallback: '生成 COA 失败' })
}

export async function parseLcIntoTask(taskId: string, formData: FormData): Promise<ActionResult<{ message: string; data: TestTaskDetail }>> {
  return qualityFetch<{ message: string; data: TestTaskDetail }>(`/api/v1/quality/tasks/${taskId}/parse-lc`, { method: 'POST', body: formData, fallback: '解析填入失败' })
}

export async function updateTestTaskStatus(taskId: string, status: TestTaskStatus): Promise<ActionResult<{ message: string; data: TestTaskDetail }>> {
  return qualityFetch<{ message: string; data: TestTaskDetail }>(`/api/v1/quality/tasks/${taskId}/status`, { method: 'PUT', json: { status }, fallback: '状态更新失败' })
}

export async function deleteTestTask(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/tasks/${id}`, { method: 'DELETE', fallback: '删除检验任务失败' })
}

export async function deleteTestResult(taskId: string, resultId: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/tasks/${taskId}/results/${resultId}`, { method: 'DELETE', fallback: '删除结果行失败' })
}

export async function fetchTaskAttachments(taskId: string): Promise<ActionResult<{ data: TaskAttachment[] }>> {
  return qualityFetch<{ data: TaskAttachment[] }>(`/api/v1/quality/tasks/${taskId}/attachments`, { fallback: '获取附件列表失败' })
}

export async function uploadTaskAttachment(taskId: string, formData: FormData): Promise<ActionResult<{ message: string; data: { id: string; filename: string } }>> {
  return qualityFetch<{ message: string; data: { id: string; filename: string } }>(`/api/v1/quality/tasks/${taskId}/attachments`, { method: 'POST', body: formData, fallback: '上传附件失败' })
}

export async function downloadTaskAttachment(taskId: string, attachmentId: string): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/tasks/${taskId}/attachments/${attachmentId}/download`, { fallback: '下载附件失败' })
}

export async function deleteTaskAttachment(taskId: string, attachmentId: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/tasks/${taskId}/attachments/${attachmentId}`, { method: 'DELETE', fallback: '删除附件失败' })
}

export async function fetchTaskReviews(taskId: string): Promise<ActionResult<{ data: TaskReviewRecord[] }>> {
  return qualityFetch<{ data: TaskReviewRecord[] }>(`/api/v1/quality/tasks/${taskId}/reviews`, { fallback: '获取复核记录失败' })
}

export async function approveTaskReview(taskId: string, comment?: string): Promise<ActionResult<{
  message: string
  data: TestTaskDetail & { approved_count: number; review_required: number }
}>> {
  return qualityFetch<{
  message: string
  data: TestTaskDetail & { approved_count: number; review_required: number }
}>(`/api/v1/quality/tasks/${taskId}/review`, { method: 'POST', json: { comment }, fallback: '复核失败' })
}

/** 批号 → 产品代号与标准文件解析（建任务三端统一收敛点）。 */
export async function resolveBatchStandard(productName: string, batchNumber: string): Promise<ActionResult<{
  data: {
    product_code: string | null
    known_codes: string[]
    documents: { id: string; file_no: string; product_code: string | null; specification: string | null; valid_years: string | null }[]
  }
}>> {
  const qp = new URLSearchParams({ product_name: productName, batch_number: batchNumber })
  return qualityFetch<{
  data: {
    product_code: string | null
    known_codes: string[]
    documents: { id: string; file_no: string; product_code: string | null; specification: string | null; valid_years: string | null }[]
  }
}>(`/api/v1/quality/standards/resolve?${qp}`, { fallback: '批号解析失败' })
}

export async function submitCalcFill(taskId: string, input: {
  table_no?: string; record_date?: string
  values?: { item_name: string; value: number }[]
  inputs?: Record<string, number | undefined>
  section?: number
  peaks?: { name: string; area: number | null; rt?: number | null }[]
}): Promise<ActionResult<{ message: string; data: { filled: string[]; unmatched: string[] } }>> {
  return qualityFetch<{ message: string; data: { filled: string[]; unmatched: string[] } }>(`/api/v1/quality/tasks/${taskId}/calc-fill`, { method: 'POST', json: input, fallback: '计算表提交失败' })
}

/** 确认解析自动填入的结果（正式归入；确认后参与自动流转）。 */
export async function confirmTaskResult(taskId: string, resultId: string, value?: number): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/tasks/${taskId}/results/${resultId}/confirm`, { method: 'POST', json: value !== undefined ? { result_value: value } : {}, fallback: '确认失败' })
}

export async function fetchTaskHandover(taskId: string): Promise<ActionResult<{ data: {
  task_id: string; product_name: string; batch_number: string; status: string
  production_date: string | null; report_date: string | null
  filled: number; total: number; unfilled: string[]
  items: { name: string; value: string | number; verdict: string }[]
  reports: { serial_no: string | null; filename: string | null }[]
} }>> {
  return qualityFetch<{ data: {
  task_id: string; product_name: string; batch_number: string; status: string
  production_date: string | null; report_date: string | null
  filled: number; total: number; unfilled: string[]
  items: { name: string; value: string | number; verdict: string }[]
  reports: { serial_no: string | null; filename: string | null }[]
} }>(`/api/v1/quality/tasks/${taskId}/handover`, { fallback: '获取交接汇总失败' })
}
