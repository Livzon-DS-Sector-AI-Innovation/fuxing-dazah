import { apiDelete, apiGet, apiFetchPaginated, apiPost, apiPut } from '@/lib/http-client'
import type {
  HardwareStockRow,
  HardwareStockFilter,
  HardwareStockSummary,
  HardwareMaterialRecord,
  HardwareMaterialCreateInput,
  HardwareMaterialUpdateInput,
  HardwareLotRow,
  HardwareMovementRecord,
  HardwareMovementFilter,
  HardwareReceiptRecord,
  HardwareReceiptFilter,
  HardwareReceiptCreateInput,
  HardwareReceiptAcceptInput,
  HardwareReceiptParseResult,
  HardwareRequisitionFilter,
  HardwareRequisitionRecord,
  HardwareRequisitionCreateInput,
  HardwareRequisitionIssueInput,
  HardwareLocationRecord,
  HardwareImportStats,
  HardwareStocktakeRecord,
  HardwareStocktakeItemRecord,
  HardwareReturnRecord,
  HardwareReturnCreateResult,
  HardwareReturnFromRequisitionInput,
  HardwareReturnableRow,
  HardwarePlanRecord,
  HardwarePlanItemRecord,
  HardwareEnvLogRecord,
  HardwareScrapRecord,
  HardwareScrapCreateInput,
  HardwareOutboundDocRow,
  HardwareErpImportResult,
  HardwareReconcileDiffs,
} from '@/types/warehouse-hardware'

const SERVER_API = process.env.API_BASE_URL || process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000'
const CLIENT_API = process.env.NEXT_PUBLIC_API_BASE_URL || ''
const BASE = '/api/v1/warehouse/hardware'

function setStockParams(sp: URLSearchParams, params: HardwareStockFilter) {
  if (params.keyword) sp.set('keyword', params.keyword)
  if (params.category) sp.set('category', params.category)
  if (params.managed_class !== undefined) sp.set('managed_class', params.managed_class)
  if (params.low_only) sp.set('low_only', 'true')
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
}

export async function fetchHardwareStock(
  params: HardwareStockFilter = {},
): Promise<PaginatedCompat<HardwareStockRow>> {
  const sp = new URLSearchParams()
  setStockParams(sp, params)
  return apiFetchPaginated<HardwareStockRow>(`${SERVER_API}${BASE}/stock?${sp.toString()}`)
}

export async function fetchHardwareStockClient(
  params: HardwareStockFilter = {},
): Promise<PaginatedCompat<HardwareStockRow>> {
  const sp = new URLSearchParams()
  setStockParams(sp, params)
  return apiFetchPaginated<HardwareStockRow>(`${CLIENT_API}${BASE}/stock?${sp.toString()}`)
}

export async function fetchHardwareStockSummaryClient(): Promise<HardwareStockSummary> {
  return apiGet<HardwareStockSummary>(`${CLIENT_API}${BASE}/stock/summary`)
}

/** 库存明细全量导出 Excel（不随页面筛选，含 direct 类）。 */
export function exportHardwareStockUrl(): string {
  return `${CLIENT_API}${BASE}/stock/export`
}

export interface HardwareStockDetail {
  stock: HardwareStockRow
  lots: HardwareLotRow[]
  recent_movements: HardwareMovementRecord[]
}

export async function fetchHardwareStockDetailClient(
  materialId: string,
): Promise<HardwareStockDetail> {
  return apiGet<HardwareStockDetail>(`${CLIENT_API}${BASE}/stock/${materialId}`)
}

export async function fetchHardwareFifoSuggestionClient(
  materialId: string,
  qty: number | string,
): Promise<Array<{ lot_no?: string; allocate?: number; shortage?: number }>> {
  return apiGet(`${CLIENT_API}${BASE}/stock/${materialId}/fifo-suggestion?qty=${qty}`)
}

export async function fetchHardwareMaterialsClient(
  keyword = '', pageSize = 50,
): Promise<PaginatedCompat<HardwareMaterialRecord>> {
  const sp = new URLSearchParams()
  if (keyword) sp.set('keyword', keyword)
  sp.set('page', '1')
  sp.set('page_size', String(pageSize))
  return apiFetchPaginated<HardwareMaterialRecord>(`${CLIENT_API}${BASE}/materials?${sp.toString()}`)
}

export async function createHardwareMaterialClient(
  payload: HardwareMaterialCreateInput,
): Promise<HardwareMaterialRecord> {
  return apiPost<HardwareMaterialRecord>(`${CLIENT_API}${BASE}/materials`, payload)
}

export async function updateHardwareMaterialClient(
  materialId: string,
  payload: HardwareMaterialUpdateInput,
): Promise<HardwareMaterialRecord> {
  return apiPut<HardwareMaterialRecord>(`${CLIENT_API}${BASE}/materials/${materialId}`, payload)
}

export async function deleteHardwareMaterialClient(
  materialId: string,
): Promise<HardwareMaterialRecord> {
  return apiDelete<HardwareMaterialRecord>(`${CLIENT_API}${BASE}/materials/${materialId}`)
}

export async function fetchHardwareLocationsClient(): Promise<HardwareLocationRecord[]> {
  return apiGet<HardwareLocationRecord[]>(`${CLIENT_API}${BASE}/locations`)
}

export async function importHardwareMaterials(file: File): Promise<HardwareImportStats> {
  const form = new FormData()
  form.append('file', file)
  const base = process.env.API_BASE_URL || process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000'
  const resp = await fetch(`${base}${BASE}/materials/import`, {
    method: 'POST',
    body: form,
    credentials: 'include',
  })
  if (!resp.ok) {
    const body = await resp.json().catch(() => null)
    throw new Error(body?.message || `导入失败 (${resp.status})`)
  }
  const json = await resp.json()
  return (json as { data?: HardwareImportStats })?.data ?? (json as HardwareImportStats)
}

function setReceiptParams(sp: URLSearchParams, params: HardwareReceiptFilter) {
  if (params.status) sp.set('status', params.status)
  if (params.source) sp.set('source', params.source)
  if (params.keyword) sp.set('keyword', params.keyword)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
}

export async function fetchHardwareReceiptsClient(
  params: HardwareReceiptFilter = {},
): Promise<PaginatedCompat<HardwareReceiptRecord>> {
  const sp = new URLSearchParams()
  setReceiptParams(sp, params)
  return apiFetchPaginated<HardwareReceiptRecord>(`${CLIENT_API}${BASE}/receipts?${sp.toString()}`)
}

/** 入库单详情（含逐行明细）：「详情」按钮打开时取最新——确认入账后批次号/批次剩余量以最新为准。 */
export async function fetchHardwareReceiptClient(
  receiptId: string,
): Promise<HardwareReceiptRecord> {
  return apiGet<HardwareReceiptRecord>(`${CLIENT_API}${BASE}/receipts/${receiptId}`)
}

export async function createHardwareReceiptClient(
  payload: HardwareReceiptCreateInput,
): Promise<HardwareReceiptRecord> {
  return apiPost<HardwareReceiptRecord>(`${CLIENT_API}${BASE}/receipts`, payload)
}

export async function parseHardwareReceiptExcelClient(
  file: File,
): Promise<HardwareReceiptParseResult> {
  const form = new FormData()
  form.append('file', file)
  const resp = await fetch(`${CLIENT_API}${BASE}/receipts/excel/parse`, {
    method: 'POST',
    body: form,
    credentials: 'include',
  })
  const json = await resp.json().catch(() => null)
  if (!resp.ok || !json?.data) {
    throw new Error(json?.message || `解析失败 (${resp.status})`)
  }
  return json.data as HardwareReceiptParseResult
}

export function exportRequisitionsUrl(params: {
  status?: string
  dept_name?: string
  req_type?: string
  keyword?: string
}): string {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  if (params.dept_name) sp.set('dept_name', params.dept_name)
  if (params.req_type) sp.set('req_type', params.req_type)
  if (params.keyword) sp.set('keyword', params.keyword)
  const qs = sp.toString()
  return `${CLIENT_API}${BASE}/requisitions/export${qs ? `?${qs}` : ''}`
}

export async function acceptHardwareReceiptClient(
  receiptId: string,
  payload: HardwareReceiptAcceptInput,
): Promise<HardwareReceiptRecord> {
  return apiPost<HardwareReceiptRecord>(`${CLIENT_API}${BASE}/receipts/${receiptId}/accept`, payload)
}

export async function rejectHardwareReceiptClient(
  receiptId: string,
  reason: string,
): Promise<HardwareReceiptRecord> {
  return apiPost<HardwareReceiptRecord>(`${CLIENT_API}${BASE}/receipts/${receiptId}/reject`, { reason })
}

function setRequisitionParams(sp: URLSearchParams, params: HardwareRequisitionFilter) {
  if (params.status) sp.set('status', params.status)
  if (params.dept_name) sp.set('dept_name', params.dept_name)
  if (params.req_type) sp.set('req_type', params.req_type)
  if (params.keyword) sp.set('keyword', params.keyword)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
}

export async function fetchHardwareRequisitionsClient(
  params: HardwareRequisitionFilter = {},
): Promise<PaginatedCompat<HardwareRequisitionRecord>> {
  const sp = new URLSearchParams()
  setRequisitionParams(sp, params)
  return apiFetchPaginated<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions?${sp.toString()}`)
}

export async function createHardwareRequisitionClient(
  payload: HardwareRequisitionCreateInput,
): Promise<HardwareRequisitionRecord> {
  return apiPost<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions`, payload)
}

export interface HardwareApproverCandidate {
  user_id: string
  name: string
  department: string | null
  position: string | null
  supervisor: boolean
}

export async function fetchRequisitionApproversClient(
  params: { keyword?: string; limit?: number } = {},
): Promise<HardwareApproverCandidate[]> {
  const sp = new URLSearchParams()
  if (params.keyword) sp.set('keyword', params.keyword)
  if (params.limit) sp.set('limit', String(params.limit))
  const res = await apiGet<{ items: HardwareApproverCandidate[] }>(
    `${CLIENT_API}${BASE}/requisition-approvers?${sp.toString()}`,
  )
  return res?.items ?? []
}

export async function submitHardwareRequisitionClient(id: string): Promise<HardwareRequisitionRecord> {
  return apiPost<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions/${id}/submit`, {})
}

export async function approveHardwareRequisitionClient(
  id: string, approver: string, note?: string,
): Promise<HardwareRequisitionRecord> {
  return apiPost<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions/${id}/approve`, { approver, note })
}

export async function rejectHardwareRequisitionClient(
  id: string, approver: string, reason: string,
): Promise<HardwareRequisitionRecord> {
  return apiPost<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions/${id}/reject`, { approver, reason })
}

export async function cancelHardwareRequisitionClient(id: string): Promise<HardwareRequisitionRecord> {
  return apiPost<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions/${id}/cancel`, {})
}

export async function issueHardwareRequisitionClient(
  id: string, payload: HardwareRequisitionIssueInput,
): Promise<HardwareRequisitionRecord> {
  return apiPost<HardwareRequisitionRecord>(`${CLIENT_API}${BASE}/requisitions/${id}/issue`, payload)
}

export function fetchHardwareMovementsClient(
  params: HardwareMovementFilter = {},
): Promise<PaginatedCompat<HardwareMovementRecord>> {
  const sp = new URLSearchParams()
  if (params.direction) sp.set('direction', params.direction)
  if (params.business_type) sp.set('business_type', params.business_type)
  if (params.keyword) sp.set('keyword', params.keyword)
  if (params.dept_name) sp.set('dept_name', params.dept_name)
  if (params.erp_status) sp.set('erp_status', params.erp_status)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
  return apiFetchPaginated<HardwareMovementRecord>(`${CLIENT_API}${BASE}/movements?${sp.toString()}`)
}

export async function markHardwareMovementsEnteredClient(
  movementIds: string[], erpOperator?: string,
): Promise<{ marked: number }> {
  return apiPost<{ marked: number }>(`${CLIENT_API}${BASE}/movements/mark-entered`, {
    movement_ids: movementIds,
    erp_operator: erpOperator,
  })
}

interface PaginatedCompat<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface HardwareStocktakeFilter {
  status?: string
  take_type?: string
  page?: number
  pageSize?: number
}

export async function fetchHardwareStocktakesClient(
  params: HardwareStocktakeFilter = {},
): Promise<PaginatedCompat<HardwareStocktakeRecord>> {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  if (params.take_type) sp.set('take_type', params.take_type)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
  return apiFetchPaginated<HardwareStocktakeRecord>(`${CLIENT_API}${BASE}/stocktakes?${sp.toString()}`)
}

export async function fetchHardwareStocktakeClient(id: string): Promise<HardwareStocktakeRecord> {
  return apiGet<HardwareStocktakeRecord>(`${CLIENT_API}${BASE}/stocktakes/${id}`)
}

export async function createHardwareStocktakeClient(
  takeType: string, note?: string,
): Promise<HardwareStocktakeRecord> {
  return apiPost<HardwareStocktakeRecord>(`${CLIENT_API}${BASE}/stocktakes`, {
    take_type: takeType,
    note,
  })
}

export async function fillHardwareStocktakeItemClient(
  takeId: string, itemId: string, actualQty: number, explanation?: string,
): Promise<HardwareStocktakeItemRecord> {
  return apiPut<HardwareStocktakeItemRecord>(
    `${CLIENT_API}${BASE}/stocktakes/${takeId}/items/${itemId}`,
    { actual_qty: actualQty, explanation },
  )
}

export async function reviewHardwareStocktakeClient(
  takeId: string, explainedBy: string, note?: string,
): Promise<HardwareStocktakeRecord> {
  return apiPost<HardwareStocktakeRecord>(`${CLIENT_API}${BASE}/stocktakes/${takeId}/review`, {
    explained_by: explainedBy,
    note,
  })
}

export async function confirmHardwareStocktakeClient(
  takeId: string, confirmedBy: string,
): Promise<HardwareStocktakeRecord> {
  return apiPost<HardwareStocktakeRecord>(`${CLIENT_API}${BASE}/stocktakes/${takeId}/confirm`, {
    confirmed_by: confirmedBy,
  })
}

export async function cancelHardwareStocktakeClient(id: string): Promise<HardwareStocktakeRecord> {
  return apiPost<HardwareStocktakeRecord>(`${CLIENT_API}${BASE}/stocktakes/${id}/cancel`, {})
}

export function hardwareStocktakeExportUrl(takeId: string): string {
  return `${CLIENT_API}${BASE}/stocktakes/${takeId}/export`
}

export async function fetchHardwareReturnsClient(
  params: { status?: string; dept_name?: string; page?: number; pageSize?: number } = {},
): Promise<PaginatedCompat<HardwareReturnRecord>> {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  if (params.dept_name) sp.set('dept_name', params.dept_name)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
  return apiFetchPaginated<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns?${sp.toString()}`)
}

export interface HardwareReturnCreateInput {
  dept_name: string
  returned_by: string
  remark?: string
  items: Array<{
    material_id: string
    quantity: number
    preferred_lot_id?: string
  }>
}

export async function createHardwareReturnClient(
  payload: HardwareReturnCreateInput,
): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns`, payload)
}

export async function signHardwareReturnClient(
  id: string, leader: string,
): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns/${id}/sign`, { leader })
}

export async function acceptHardwareReturnClient(
  id: string, acceptedBy: string,
): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns/${id}/accept`, {
    accepted_by: acceptedBy,
  })
}

export async function rejectHardwareReturnClient(
  id: string, reason: string,
): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns/${id}/reject`, { reason })
}

// ── 平台退料链路（2026-11-26：从已发料领料单发起，审批→仓管验收回加）──

export async function fetchReturnApproversClient(
  params: { keyword?: string; limit?: number } = {},
): Promise<HardwareApproverCandidate[]> {
  const sp = new URLSearchParams()
  if (params.keyword) sp.set('keyword', params.keyword)
  sp.set('limit', String(params.limit ?? 50))
  const data = await apiGet<{ items: HardwareApproverCandidate[] }>(
    `${CLIENT_API}${BASE}/return-approvers?${sp.toString()}`,
  )
  return data.items ?? []
}

export async function fetchReturnableQtyClient(
  requisitionId: string,
): Promise<{ items: HardwareReturnableRow[]; requisition_status: string }> {
  return apiGet(`${CLIENT_API}${BASE}/requisitions/${requisitionId}/returnable`)
}

/** 从已发料领料单发起退料：创建并提交审批（多物资走飞书自动按物料拆单） */
export async function createReturnFromRequisitionClient(
  payload: HardwareReturnFromRequisitionInput,
): Promise<HardwareReturnCreateResult> {
  return apiPost<HardwareReturnCreateResult>(
    `${CLIENT_API}${BASE}/returns/from-requisition`,
    payload,
  )
}

export async function submitHardwareReturnClient(id: string): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns/${id}/submit`, {})
}

/** 审批人在平台点通过（与飞书审批单任选其一） */
export async function approveHardwareReturnClient(id: string): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns/${id}/approve`, {})
}

export async function cancelHardwareReturnClient(id: string): Promise<HardwareReturnRecord> {
  return apiPost<HardwareReturnRecord>(`${CLIENT_API}${BASE}/returns/${id}/cancel`, {})
}

export async function fetchHardwarePlansClient(
  page = 1, pageSize = 20,
): Promise<PaginatedCompat<HardwarePlanRecord>> {
  const sp = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  return apiFetchPaginated<HardwarePlanRecord>(`${CLIENT_API}${BASE}/plans?${sp.toString()}`)
}

export async function fetchHardwarePlanClient(planMonth: string): Promise<HardwarePlanRecord> {
  return apiGet<HardwarePlanRecord>(`${CLIENT_API}${BASE}/plans/${planMonth}`)
}

export async function generateHardwarePlanClient(
  planMonth?: string, annotate = true,
): Promise<HardwarePlanRecord> {
  return apiPost<HardwarePlanRecord>(`${CLIENT_API}${BASE}/plans/generate`, {
    plan_month: planMonth, annotate,
  })
}

export async function updateHardwarePlanItemClient(
  planMonth: string, itemId: string,
  payload: { purchase_qty?: number; remark?: string; ai_note?: string },
): Promise<HardwarePlanItemRecord> {
  return apiPut<HardwarePlanItemRecord>(
    `${CLIENT_API}${BASE}/plans/${planMonth}/items/${itemId}`, payload,
  )
}

export function hardwarePlanExportUrl(planMonth: string): string {
  return `${CLIENT_API}${BASE}/plans/${planMonth}/export`
}

export async function upsertHardwareEnvLogClient(
  payload: {
    log_date: string
    temperature?: number
    humidity?: number
    checked_by?: string
    abnormal_note?: string
  },
): Promise<HardwareEnvLogRecord> {
  return apiPost<HardwareEnvLogRecord>(`${CLIENT_API}${BASE}/env-logs`, payload)
}

export async function fetchHardwareEnvLogsClient(days = 30): Promise<HardwareEnvLogRecord[]> {
  const data = await apiGet<HardwareEnvLogRecord[]>(
    `${CLIENT_API}${BASE}/env-logs?days=${days}`,
  )
  return data ?? []
}

export function hardwareMovementsExportUrl(params: {
  direction?: string
  business_type?: string
  keyword?: string
  dept_name?: string
  erp_status?: string
} = {}): string {
  const sp = new URLSearchParams()
  if (params.direction) sp.set('direction', params.direction)
  if (params.business_type) sp.set('business_type', params.business_type)
  if (params.keyword) sp.set('keyword', params.keyword)
  if (params.dept_name) sp.set('dept_name', params.dept_name)
  if (params.erp_status) sp.set('erp_status', params.erp_status)
  const qs = sp.toString()
  return `${CLIENT_API}${BASE}/movements/export${qs ? `?${qs}` : ''}`
}

export async function fetchHardwareScrapsClient(
  params: { status?: string; scrap_reason?: string; page?: number; pageSize?: number } = {},
): Promise<PaginatedCompat<HardwareScrapRecord>> {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  if (params.scrap_reason) sp.set('scrap_reason', params.scrap_reason)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
  return apiFetchPaginated<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps?${sp.toString()}`)
}

export async function fetchHardwareScrapClient(id: string): Promise<HardwareScrapRecord> {
  return apiGet<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps/${id}`)
}

export async function createHardwareScrapClient(
  payload: HardwareScrapCreateInput,
): Promise<HardwareScrapRecord> {
  return apiPost<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps`, payload)
}

export async function submitHardwareScrapClient(id: string): Promise<HardwareScrapRecord> {
  return apiPost<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps/${id}/submit`, {})
}

/** 审批人在平台点通过（与飞书审批单任选其一）；审批人取当前登录用户 */
export async function approveHardwareScrapClient(id: string): Promise<HardwareScrapRecord> {
  return apiPost<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps/${id}/approve`, {})
}

/** 仓管出库（待出库 → 已出库，实扣）；操作人取当前登录用户 */
export async function executeHardwareScrapClient(id: string): Promise<HardwareScrapRecord> {
  return apiPost<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps/${id}/execute`, {
    executed_by: 'web',
  })
}

export async function fetchScrapApproversClient(
  params: { keyword?: string; limit?: number } = {},
): Promise<HardwareApproverCandidate[]> {
  const sp = new URLSearchParams()
  if (params.keyword) sp.set('keyword', params.keyword)
  sp.set('limit', String(params.limit ?? 50))
  const data = await apiGet<{ items: HardwareApproverCandidate[] }>(
    `${CLIENT_API}${BASE}/scrap-approvers?${sp.toString()}`,
  )
  return data.items ?? []
}

export async function rejectHardwareScrapClient(
  id: string,
  reason: string,
): Promise<HardwareScrapRecord> {
  return apiPost<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps/${id}/reject`, {
    reason,
  })
}

export async function cancelHardwareScrapClient(id: string): Promise<HardwareScrapRecord> {
  return apiPost<HardwareScrapRecord>(`${CLIENT_API}${BASE}/scraps/${id}/cancel`, {})
}

/**
 * 「申请单据」合并列表：领料单 + 报废单同一分页，状态同名同义
 * （pending 待审批 / approved 待发料·待出库 / issued 已发料·已出库）。
 */
export async function fetchHardwareOutboundDocsClient(
  params: { status?: string; page?: number; pageSize?: number } = {},
): Promise<PaginatedCompat<HardwareOutboundDocRow>> {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
  return apiFetchPaginated<HardwareOutboundDocRow>(`${CLIENT_API}${BASE}/outbound-docs?${sp.toString()}`)
}

export async function photoScreenHardwareReceiptClient(
  receiptId: string,
  photos: Array<{ file_token?: string; image_b64: string; content_type?: string }>,
  operator?: string,
): Promise<{ screened: boolean; reason?: string; flagged_rows: number; rows: unknown[] }> {
  return apiPost(`${CLIENT_API}${BASE}/receipts/${receiptId}/photo-screening`, {
    photos,
    operator,
  })
}

export async function importHardwareErpFile(file: File): Promise<HardwareErpImportResult> {
  const form = new FormData()
  form.append('file', file)
  const base = process.env.API_BASE_URL || process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000'
  const resp = await fetch(`${base}${BASE}/erp/import`, {
    method: 'POST',
    body: form,
    credentials: 'include',
  })
  if (!resp.ok) {
    const body = await resp.json().catch(() => null)
    throw new Error(body?.message || body?.detail || `ERP 导入失败 (${resp.status})`)
  }
  const json = await resp.json()
  return (json as { data?: HardwareErpImportResult })?.data ?? (json as HardwareErpImportResult)
}

export async function fetchHardwareErpReceiptsClient(
  params: { reconcile_status?: string; page?: number; pageSize?: number } = {},
): Promise<PaginatedCompat<HardwareReceiptRecord>> {
  const sp = new URLSearchParams()
  if (params.reconcile_status) sp.set('reconcile_status', params.reconcile_status)
  sp.set('page', String(params.page ?? 1))
  sp.set('page_size', String(params.pageSize ?? 20))
  return apiFetchPaginated<HardwareReceiptRecord>(
    `${CLIENT_API}${BASE}/erp/receipts?${sp.toString()}`,
  )
}

export async function fetchHardwareReconcileDiffsClient(
  days = 30,
): Promise<HardwareReconcileDiffs> {
  return apiGet<HardwareReconcileDiffs>(`${CLIENT_API}${BASE}/erp/reconcile-diffs?days=${days}`)
}

export async function reconcileHardwareReceiptClient(
  receiptId: string,
): Promise<{ receipt_id: string; reconcile_status: string }> {
  return apiPost(`${CLIENT_API}${BASE}/receipts/${receiptId}/reconcile`, {})
}
