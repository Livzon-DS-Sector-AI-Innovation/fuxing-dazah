'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, ReportRecord, TaskReportItem } from '@/types/quality'

/** 报告单历史列表 */
export async function fetchReportRecords(product_name?: string, batch_number?: string, page = 1, auditStatus?: string): Promise<ActionResult<{ data: ReportRecord[]; meta: { total: number } }>> {
  const qs = new URLSearchParams()
  if (product_name) qs.set('product_name', product_name)
  if (batch_number) qs.set('batch_number', batch_number)
  if (auditStatus) qs.set('audit_status', auditStatus)
  qs.set('page', String(page))
  qs.set('page_size', '20')
  return qualityFetch<{ data: ReportRecord[]; meta: { total: number } }>(`/api/v1/quality/report/records?${qs}`, { fallback: '获取报告单记录失败' })
}

export async function downloadReportFile(reportId: string): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/report/records/${reportId}/download`, { fallback: '下载报告文件失败' })
}

/** 报告单在线预览 HTML（服务端 docx→HTML 转换，已鉴权）。 */
export async function fetchReportPreviewHtml(reportId: string): Promise<ActionResult<string>> {
  return qualityFetch<string>(`/api/v1/quality/report/records/${reportId}/preview-html`, { text: true, fallback: '获取报告预览失败' })
}

/** 任务已生成的报告单列表。 */
export async function fetchTaskReports(taskId: string): Promise<ActionResult<{ data: TaskReportItem[] }>> {
  return qualityFetch<{ data: TaskReportItem[] }>(`/api/v1/quality/tasks/${taskId}/reports`, { fallback: '获取任务报告单失败' })
}

/** 解绑标准文件的 COA 模板。 */
export async function unbindDocCoaBinding(docId: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/standards/documents/${docId}/coa-binding`, { method: 'DELETE', fallback: '解绑失败' })
}

/** 模板路径列表（绑定弹窗用；template:manage 门禁，含各模板当前绑定的 SOP）。 */
export async function fetchTemplatePaths(): Promise<ActionResult<{ data: { path: string; bound_sop_no: string | null }[] }>> {
  return qualityFetch<{ data: { path: string; bound_sop_no: string | null }[] }>(`/api/v1/quality/templates/paths`, { fallback: '获取模板列表失败' })
}

/** 报告单审核：approve 通过 / reject 退回（含备注）。 */
export async function auditReport(reportId: string, action: 'approve' | 'reject', comment?: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/report/records/${reportId}/audit`, { method: 'POST', json: { action, comment }, fallback: '审核提交失败' })
}

/** 报告单一致性校验（解析值 vs 填报值、快照 vs 现行标准）。 */
export async function fetchReportConsistency(reportId: string): Promise<ActionResult<{
  data: { parsed_mismatches: { item_name: string; report_value: number; parsed_value: number }[]; standard_drifts: { item_name: string; snapshot_text: string | null; current_text: string | null }[] }
}>> {
  return qualityFetch<{
  data: { parsed_mismatches: { item_name: string; report_value: number; parsed_value: number }[]; standard_drifts: { item_name: string; snapshot_text: string | null; current_text: string | null }[] }
}>(`/api/v1/quality/report/records/${reportId}/consistency`, { fallback: '获取一致性校验失败' })
}
