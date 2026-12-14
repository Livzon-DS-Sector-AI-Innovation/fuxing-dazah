'use client'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, MaterialContainerItem, MaterialDictItem, MaterialMovementItem, MaterialRequestItem, MaterialStandardItemRow, MaterialStandardRow, MaterialSummaryItem, MonthlyReportItem, PurchaseSuggestion, SlowMovingItem, StocktakeItem, StocktakeSheet, SupplierItem } from '@/types/quality'

export async function generateMaterialContainers(input: {
  material_code: string
  material_name: string
  vendor_code?: string
  inbound_batch_no: string
  expiry_date?: string
  count: number
  material_request_id?: string
}): Promise<ActionResult<{ message: string; data: MaterialContainerItem[] }>> {
  return qualityFetch<{ message: string; data: MaterialContainerItem[] }>(`/api/v1/quality/material/containers/generate`, { method: 'POST', json: input, fallback: '赋码失败' })
}

export async function fetchMaterialContainers(page = 1, status?: string, batchNo?: string, materialCode?: string): Promise<ActionResult<{ data: MaterialContainerItem[]; meta: { total: number } }>> {
  const params = new URLSearchParams({ page: String(page), page_size: '20' })
  if (status) params.set('status', status)
  if (batchNo) params.set('batch_no', batchNo)
  if (materialCode) params.set('material_code', materialCode)
  return qualityFetch<{ data: MaterialContainerItem[]; meta: { total: number } }>(`/api/v1/quality/material/containers?${params.toString()}`, { fallback: '获取物料容器失败' })
}

export async function moveMaterialContainer(containerNo: string, opType: 'in' | 'out' | 'auto' | 'return', relatedDoc?: string, remark?: string): Promise<ActionResult<{ message: string; data: MaterialContainerItem }>> {
  // 容器号含用户自建物料代码（可含中文等字符），路径段必须编码（与 fetchContainerDetail 同口径）
  return qualityFetch<{ message: string; data: MaterialContainerItem }>(`/api/v1/quality/material/containers/${encodeURIComponent(containerNo)}/move`, { method: 'POST', json: { op_type: opType, related_doc: relatedDoc, remark }, fallback: '操作失败' })
}

export async function updateMaterialContainerStatus(containerNo: string, status: 'in_warehouse' | 'qualified' | 'void', remark?: string): Promise<ActionResult<{ message: string; data: MaterialContainerItem }>> {
  return qualityFetch<{ message: string; data: MaterialContainerItem }>(`/api/v1/quality/material/containers/${encodeURIComponent(containerNo)}/status`, { method: 'PUT', json: { status, remark }, fallback: '状态变更失败' })
}

export async function downloadContainerLabels(containerNos: string[], reprint = false): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/material/containers/label`, { method: 'POST', json: { container_nos: containerNos, reprint }, fallback: '标签生成失败' })
}

export async function batchMoveMaterialContainers(containerNos: string[], opType: 'in' | 'out'): Promise<ActionResult<{ message: string; data: { results: { container_no: string; ok: boolean; detail?: string }[]; updated: number; failed: number } }>> {
  return qualityFetch<{ message: string; data: { results: { container_no: string; ok: boolean; detail?: string }[]; updated: number; failed: number } }>(`/api/v1/quality/material/containers/batch-move`, { method: 'POST', json: { container_nos: containerNos, op_type: opType }, fallback: '批量操作失败' })
}

export async function fetchMaterialDict(q?: string, page = 1): Promise<ActionResult<{ data: MaterialDictItem[]; meta: { total: number } }>> {
  const params = new URLSearchParams({ page: String(page), page_size: '50' })
  if (q) params.set('q', q)
  return qualityFetch<{ data: MaterialDictItem[]; meta: { total: number } }>(`/api/v1/quality/material/dict?${params.toString()}`, { fallback: '获取物料字典失败' })
}

export async function createMaterialDict(input: {
  code: string; name: string; category?: string; vendor_name?: string; pack_spec?: string; min_stock?: number; valid_months?: number; remark?: string
}): Promise<ActionResult<{ message: string; data: MaterialDictItem }>> {
  return qualityFetch<{ message: string; data: MaterialDictItem }>(`/api/v1/quality/material/dict`, { method: 'POST', json: input, fallback: '新增物料失败' })
}

export async function updateMaterialDict(id: string, input: Partial<{
  name: string; category: string; vendor_name: string; pack_spec: string; min_stock: number; remark: string
}>): Promise<ActionResult<{ message: string; data: MaterialDictItem }>> {
  return qualityFetch<{ message: string; data: MaterialDictItem }>(`/api/v1/quality/material/dict/${id}`, { method: 'PUT', json: input, fallback: '更新物料失败' })
}

export async function deleteMaterialDict(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/material/dict/${id}`, { method: 'DELETE', fallback: '删除物料失败' })
}

export async function fetchMaterialSummary(): Promise<ActionResult<{ data: MaterialSummaryItem[] }>> {
  return qualityFetch<{ data: MaterialSummaryItem[] }>(`/api/v1/quality/material/summary`, { fallback: '获取库存概览失败' })
}

export async function fetchMaterialMovements(page = 1, materialQ?: string, opType?: string): Promise<ActionResult<{ data: MaterialMovementItem[]; meta: { total: number } }>> {
  const params = new URLSearchParams({ page: String(page), page_size: '50' })
  if (materialQ) params.set('material_q', materialQ)
  if (opType) params.set('op_type', opType)
  return qualityFetch<{ data: MaterialMovementItem[]; meta: { total: number } }>(`/api/v1/quality/material/movements?${params.toString()}`, { fallback: '获取台账失败' })
}

export async function exportMaterialMovements(materialQ?: string, opType?: string): Promise<ActionResult<Blob>> {
  const params = new URLSearchParams()
  if (materialQ) params.set('material_q', materialQ)
  if (opType) params.set('op_type', opType)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetchBlob(`/api/v1/quality/material/movements/export${qs}`, { fallback: '台账导出失败' })
}

export async function fetchPurchaseSuggestions(): Promise<ActionResult<{ data: PurchaseSuggestion[] }>> {
  return qualityFetch<{ data: PurchaseSuggestion[] }>(`/api/v1/quality/material/purchase-suggestions`, { fallback: '获取采购建议失败' })
}

export async function exportPurchaseSuggestions(): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/material/purchase-suggestions/export`, { fallback: '采购建议导出失败' })
}

export async function fetchContainerDetail(containerNo: string): Promise<ActionResult<{ data: { container: MaterialContainerItem; movements: MaterialMovementItem[] } }>> {
  return qualityFetch<{ data: { container: MaterialContainerItem; movements: MaterialMovementItem[] } }>(`/api/v1/quality/material/containers/${encodeURIComponent(containerNo)}`, { fallback: '获取容器详情失败' })
}

export async function fetchMaterialTodayStats(): Promise<ActionResult<{ data: { today_in: number; today_out: number } }>> {
  return qualityFetch<{ data: { today_in: number; today_out: number } }>(`/api/v1/quality/material/today-stats`, { fallback: '获取今日统计失败' })
}

export async function fetchMaterialTrend(materialCode: string, months = 6): Promise<ActionResult<{
  data: { trend: { month: string; in: number; out: number }[]; monthly_avg_out: number; suggested_min_stock: number | null }
}>> {
  const params = new URLSearchParams({ material_code: materialCode, months: String(months) })
  return qualityFetch<{
  data: { trend: { month: string; in: number; out: number }[]; monthly_avg_out: number; suggested_min_stock: number | null }
}>(`/api/v1/quality/material/trend?${params.toString()}`, { fallback: '获取领用趋势失败' })
}

export async function fetchSuppliers(q?: string): Promise<ActionResult<{ data: SupplierItem[] }>> {
  const params = new URLSearchParams()
  if (q) params.set('q', q)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: SupplierItem[] }>(`/api/v1/quality/material/suppliers${qs}`, { fallback: '获取供应商失败' })
}

export async function createSupplier(input: {
  code: string; name: string; contact?: string; phone?: string; qual_expiry_date?: string; remark?: string
}): Promise<ActionResult<{ message: string; data: SupplierItem }>> {
  return qualityFetch<{ message: string; data: SupplierItem }>(`/api/v1/quality/material/suppliers`, { method: 'POST', json: input, fallback: '新增供应商失败' })
}

export async function updateSupplier(id: string, input: Partial<{
  name: string; contact: string; phone: string; qual_expiry_date: string; remark: string
}>): Promise<ActionResult<{ message: string; data: SupplierItem }>> {
  return qualityFetch<{ message: string; data: SupplierItem }>(`/api/v1/quality/material/suppliers/${id}`, { method: 'PUT', json: input, fallback: '更新供应商失败' })
}

export async function deleteSupplier(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/material/suppliers/${id}`, { method: 'DELETE', fallback: '删除供应商失败' })
}

export async function createStocktake(input: { scope_material_code?: string; remark?: string }): Promise<ActionResult<{ message: string; data: StocktakeSheet }>> {
  return qualityFetch<{ message: string; data: StocktakeSheet }>(`/api/v1/quality/material/stocktakes`, { method: 'POST', json: input, fallback: '创建盘点单失败' })
}

export async function fetchStocktakes(status?: string): Promise<ActionResult<{ data: StocktakeSheet[] }>> {
  const params = new URLSearchParams()
  if (status) params.set('status', status)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: StocktakeSheet[] }>(`/api/v1/quality/material/stocktakes${qs}`, { fallback: '获取盘点单失败' })
}

export async function scanStocktake(sheetId: string, containerNo: string): Promise<ActionResult<{ message: string; data: StocktakeItem }>> {
  return qualityFetch<{ message: string; data: StocktakeItem }>(`/api/v1/quality/material/stocktakes/${sheetId}/scan`, { method: 'POST', json: { container_no: containerNo }, fallback: '盘点扫码失败' })
}

export async function finishStocktake(sheetId: string): Promise<ActionResult<{ message: string; data: StocktakeSheet }>> {
  return qualityFetch<{ message: string; data: StocktakeSheet }>(`/api/v1/quality/material/stocktakes/${sheetId}/finish`, { method: 'POST', fallback: '结束盘点失败' })
}

export async function fetchStocktakeDetail(sheetId: string): Promise<ActionResult<{
  data: { sheet: StocktakeSheet; items: StocktakeItem[]; missing: { container_no: string; material_name: string; material_code: string; status: string }[] }
}>> {
  return qualityFetch<{
  data: { sheet: StocktakeSheet; items: StocktakeItem[]; missing: { container_no: string; material_name: string; material_code: string; status: string }[] }
}>(`/api/v1/quality/material/stocktakes/${sheetId}`, { fallback: '获取盘点详情失败' })
}

export async function exportStocktake(sheetId: string): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/material/stocktakes/${sheetId}/export`, { fallback: '盘点导出失败' })
}

export async function fetchMonthlyReport(month: string): Promise<ActionResult<{ data: MonthlyReportItem[] }>> {
  return qualityFetch<{ data: MonthlyReportItem[] }>(`/api/v1/quality/material/monthly-report?month=${encodeURIComponent(month)}`, { fallback: '获取月度报表失败' })
}

export async function exportMonthlyReport(month: string): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/material/monthly-report/export?month=${encodeURIComponent(month)}`, { fallback: '月度报表导出失败' })
}

export async function downloadImportTemplate(kind: 'dict' | 'containers'): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/material/import-template?kind=${kind}`, { fallback: '模板下载失败' })
}

export async function importMaterialDict(file: File): Promise<ActionResult<{ message: string; data: { created: string[]; skipped: string[] } }>> {
  const formData = new FormData()
  formData.append('file', file)
  return qualityFetch<{ message: string; data: { created: string[]; skipped: string[] } }>(`/api/v1/quality/material/dict/import`, { method: 'POST', body: formData, fallback: '物料字典导入失败' })
}

export async function importMaterialContainers(file: File): Promise<ActionResult<{ message: string; data: { created: string[]; skipped: string[] } }>> {
  const formData = new FormData()
  formData.append('file', file)
  return qualityFetch<{ message: string; data: { created: string[]; skipped: string[] } }>(`/api/v1/quality/material/containers/import`, { method: 'POST', body: formData, fallback: '容器导入失败' })
}

export async function fetchSlowMoving(minAge = 30): Promise<ActionResult<{ data: { items: SlowMovingItem[]; total: number } }>> {
  return qualityFetch<{ data: { items: SlowMovingItem[]; total: number } }>(`/api/v1/quality/material/slow-moving?min_age=${minAge}`, { fallback: '获取呆滞库存失败' })
}

export async function updateContainerLocation(containerNo: string, location: string): Promise<ActionResult<{ message: string; data: MaterialContainerItem }>> {
  return qualityFetch<{ message: string; data: MaterialContainerItem }>(`/api/v1/quality/material/containers/${encodeURIComponent(containerNo)}/location`, { method: 'PUT', json: { location }, fallback: '库位更新失败' })
}

export async function createMaterialRequest(input: {
  material_code: string; vendor_code?: string; inbound_batch_no: string; inbound_qty: number; inbound_date?: string
}): Promise<ActionResult<{ message: string; data: MaterialRequestItem }>> {
  return qualityFetch<{ message: string; data: MaterialRequestItem }>(`/api/v1/quality/material/requests`, { method: 'POST', json: input, fallback: '创建请验单失败' })
}

export async function fetchMaterialRequests(status?: string, batchNo?: string): Promise<ActionResult<{ data: MaterialRequestItem[] }>> {
  const params = new URLSearchParams()
  if (status) params.set('status', status)
  if (batchNo) params.set('batch_no', batchNo)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: MaterialRequestItem[] }>(`/api/v1/quality/material/requests${qs}`, { fallback: '获取请验单失败' })
}

export async function sampleMaterialRequest(id: string, input: { sampled_qty?: number; sampled_at?: string }): Promise<ActionResult<{ message: string; data: MaterialRequestItem }>> {
  return qualityFetch<{ message: string; data: MaterialRequestItem }>(`/api/v1/quality/material/requests/${id}/sample`, { method: 'POST', json: input, fallback: '取样登记失败' })
}

export async function createMaterialInspectionTask(id: string): Promise<ActionResult<{ message: string; data: { task_id: string; batch_number: string } }>> {
  return qualityFetch<{ message: string; data: { task_id: string; batch_number: string } }>(`/api/v1/quality/material/requests/${id}/task`, { method: 'POST', fallback: '建检验任务失败' })
}

export async function releaseMaterialRequest(id: string, verdict: 'release' | 'reject' | 'concede', remark?: string): Promise<ActionResult<{ message: string; data: MaterialRequestItem }>> {
  return qualityFetch<{ message: string; data: MaterialRequestItem }>(`/api/v1/quality/material/requests/${id}/release`, { method: 'POST', json: { verdict, remark }, fallback: '放行操作失败' })
}

export async function createMaterialStandard(input: { material_code: string; vendor_code?: string; version?: string }): Promise<ActionResult<{ message: string; data: MaterialStandardRow }>> {
  return qualityFetch<{ message: string; data: MaterialStandardRow }>(`/api/v1/quality/material/standards`, { method: 'POST', json: input, fallback: '创建物料标准失败' })
}

/** 物料质量标准列表。此前没有这个接口：标准库页签只认「新建成功」的回填，一刷新就为空。 */
export async function fetchMaterialStandards(q?: string): Promise<ActionResult<{ data: MaterialStandardRow[] }>> {
  const params = new URLSearchParams()
  if (q) params.set('q', q)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: MaterialStandardRow[] }>(`/api/v1/quality/material/standards${qs}`, { fallback: '获取物料标准失败' })
}

export async function fetchMaterialStandardItems(standardId: string): Promise<ActionResult<{ data: MaterialStandardItemRow[] }>> {
  return qualityFetch<{ data: MaterialStandardItemRow[] }>(`/api/v1/quality/material/standards/${standardId}/items`, { fallback: '获取标准项目失败' })
}

export async function createMaterialStandardItem(standardId: string, input: Partial<MaterialStandardItemRow>): Promise<ActionResult<{ message: string; data: MaterialStandardItemRow }>> {
  return qualityFetch<{ message: string; data: MaterialStandardItemRow }>(`/api/v1/quality/material/standards/${standardId}/items`, { method: 'POST', json: { ...input, standard_id: standardId }, fallback: '添加项目行失败' })
}
