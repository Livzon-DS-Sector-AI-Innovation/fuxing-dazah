'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, ChromatogramPeak, InspectionRecordDetail, InspectionRecordListItem, LcTemplateConfig, PeakResultsResponse, UploadLcResponse } from '@/types/quality'

/**
 * 上传液相计算表 Excel 并获取解析结果。
 * 使用 FormData 传输文件，不能设 Content-Type（让浏览器自动处理 boundary）。
 */
export async function uploadLcExcel(formData: FormData): Promise<ActionResult<UploadLcResponse>> {
  return qualityFetch<UploadLcResponse>(`/api/v1/quality/lc/upload`, { method: 'POST', body: formData, fallback: '上传解析失败' })
}

/** 分页查询液相解析历史记录 */
export async function fetchInspectionRecords(product_name?: string, batch_number?: string, page = 1): Promise<ActionResult<{ data: InspectionRecordListItem[]; meta: { total: number } }>> {
  const qs = new URLSearchParams()
  if (product_name) qs.set('product_name', product_name)
  if (batch_number) qs.set('batch_number', batch_number)
  qs.set('page', String(page))
  qs.set('page_size', '20')
  return qualityFetch<{ data: InspectionRecordListItem[]; meta: { total: number } }>(`/api/v1/quality/lc/records?${qs}`, { fallback: '获取检验记录失败' })
}

/** 查询单条检验记录详情（含杂质明细） */
export async function fetchInspectionRecord(id: string): Promise<ActionResult<InspectionRecordDetail>> {
  return qualityFetch<InspectionRecordDetail>(`/api/v1/quality/lc/records/${id}`, { pick: 'data', fallback: '获取检验记录详情失败' })
}

/** 删除检验记录（软删除） */
export async function deleteInspectionRecord(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/lc/records/${id}`, { method: 'DELETE', fallback: '删除失败' })
}

export async function fetchLcTemplateConfigs(): Promise<ActionResult<{ data: LcTemplateConfig[] }>> {
  return qualityFetch<{ data: LcTemplateConfig[] }>(`/api/v1/quality/lc/templates`, { fallback: '获取液相模板配置失败' })
}

export async function createLcTemplateConfig(data: {
  table_no: string
  product_name: string
  sop_no?: string
  description?: string
  config: Record<string, unknown>
}): Promise<ActionResult<{ data: { id: string } }>> {
  return qualityFetch<{ data: { id: string } }>(`/api/v1/quality/lc/templates`, { method: 'POST', json: data, fallback: '新增模板配置失败' })
}

export async function updateLcTemplateConfig(id: string, data: Partial<Omit<LcTemplateConfig, 'id' | 'table_no'>>): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/lc/templates/${id}`, { method: 'PUT', json: data, fallback: '更新模板配置失败' })
}

export async function deleteLcTemplateConfig(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/lc/templates/${id}`, { method: 'DELETE', fallback: '删除模板配置失败' })
}

export async function testCalc(tableNo: string, section: number, inputs: Record<string, number | undefined>): Promise<ActionResult<{ data: { items: { label: string; std_name: string; value: number | null; nd?: boolean; detail?: string }[] } }>> {
  return qualityFetch<{ data: { items: { label: string; std_name: string; value: number | null; nd?: boolean; detail?: string }[] } }>(`/api/v1/quality/lc/test-calc`, { method: 'POST', json: { table_no: tableNo, section, inputs, values: [] }, fallback: '测试计算失败' })
}

/** 图谱截图/PDF 解析（MinerU VLM，峰表草稿预览；带 taskId 时原图归档为任务附件留痕）。 */
export async function parseChromatogram(file: File, taskId?: string): Promise<ActionResult<{ data: { filename: string; peaks: ChromatogramPeak[]; markdown_preview: string; archived: boolean } }>> {
  const form = new FormData()
  form.append('file', file)
  if (taskId) form.append('task_id', taskId)
  return qualityFetch<{ data: { filename: string; peaks: ChromatogramPeak[]; markdown_preview: string; archived: boolean } }>(`/api/v1/quality/chromatograms/parse`, { method: 'POST', body: form, fallback: '图谱解析失败' })
}

/** 峰结果汇总：上传多份 Empower 导出的 PDF，解析峰表并计算 RRT（只预览，不落库）。FormData 放 files / main_name / rrt_digits。 */
export async function parsePeakResults(formData: FormData): Promise<ActionResult<PeakResultsResponse>> {
  return qualityFetch<PeakResultsResponse>(`/api/v1/quality/lc/peak-results/parse`, { method: 'POST', body: formData, pick: 'data', fallback: '峰结果解析失败' })
}

/** 峰结果汇总：按同一批文件和设置导出 Excel（后端重新解析一遍，不落库）。 */
export async function exportPeakResults(formData: FormData): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/lc/peak-results/export`, { method: 'POST', body: formData, fallback: '导出 Excel 失败' })
}
