'use server'

import type {
  DepartureExportColumnCatalog,
  DepartureExportLog,
  DepartureLedgerFilterOptions,
  DepartureLedgerFilters,
  DepartureLedgerQueryParams,
  DepartureLedgerRow,
  DepartureSavedView,
} from '@/types/hr'
import { fetchHrApi, fetchHrDownload } from './_helpers'

const JSON_HEADERS = { 'Content-Type': 'application/json' }

// ─── 离职台账（筛选 / 勾选导出 / 保存视图 / 导出留痕）───
// 补开证明的请求在 lib/api/hr/departureCertificate.ts（浏览器直连，要取 PDF 和签名图）。

/** 台账查询：十类筛选；分页信息在 meta */
export async function queryDepartureLedger(params: DepartureLedgerQueryParams = {}): Promise<{
  code: number
  message: string
  data: DepartureLedgerRow[]
  meta?: { page: number; page_size: number; total: number }
}> {
  return fetchHrApi('/hr/departure-ledger/query', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify(params),
    errorMessage: '加载离职台账失败',
  })
}

/** 筛选下拉选项：各部门 / 岗位 / 类型 / 学历等现有取值聚合（跟随飞书源表变化） */
export async function fetchDepartureLedgerFilterOptions(): Promise<DepartureLedgerFilterOptions> {
  const res = await fetchHrApi<{ code: number; message: string; data: DepartureLedgerFilterOptions }>(
    '/hr/departure-ledger/filter-options',
    { errorMessage: '获取筛选选项失败' },
  )
  return res.data || {}
}

/** 可导出字段清单（分组）与默认勾选 */
export async function fetchDepartureExportColumns(): Promise<DepartureExportColumnCatalog> {
  const res = await fetchHrApi<{ code: number; message: string; data: DepartureExportColumnCatalog }>(
    '/hr/departure-ledger/export-columns',
    { errorMessage: '获取导出字段失败' },
  )
  return res.data || { columns: [], default_keys: [] }
}

/** 按筛选 + 勾选字段导出 Excel（后端写导出留痕） */
export async function exportDepartureLedger(
  filters: DepartureLedgerFilters,
  columns: string[],
  sort: { sort_by?: string; sort_order?: string } = {},
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/departure-ledger/export', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify({ ...filters, ...sort, columns }),
    errorMessage: '导出失败',
  })
  const stamp = new Date().toISOString().slice(0, 10)
  return { base64, filename: filename || `离职台账_${stamp}.xlsx` }
}

/** 导出记录（操作人 / 时间 / 条件 / 条数） */
export async function fetchDepartureExportLogs(): Promise<DepartureExportLog[]> {
  const res = await fetchHrApi<{ code: number; message: string; data: DepartureExportLog[] }>(
    '/hr/departure-ledger/export-logs',
    { errorMessage: '获取导出记录失败' },
  )
  return res.data || []
}

/** 我的保存视图 */
export async function fetchDepartureSavedViews(): Promise<DepartureSavedView[]> {
  const res = await fetchHrApi<{ code: number; message: string; data: DepartureSavedView[] }>(
    '/hr/departure-ledger/saved-views',
    { errorMessage: '获取保存视图失败' },
  )
  return res.data || []
}

export async function saveDepartureView(payload: {
  name: string
  filters: DepartureLedgerFilters
  columns: string[]
  is_default?: boolean
}): Promise<{ code: number; message: string; data: DepartureSavedView }> {
  return fetchHrApi('/hr/departure-ledger/saved-views', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify(payload),
    errorMessage: '保存视图失败',
  })
}

export async function updateDepartureView(
  id: string,
  payload: { name: string; filters: DepartureLedgerFilters; columns: string[]; is_default?: boolean },
): Promise<{ code: number; message: string; data: DepartureSavedView }> {
  return fetchHrApi(`/hr/departure-ledger/saved-views/${id}`, {
    method: 'PUT',
    headers: JSON_HEADERS,
    body: JSON.stringify(payload),
    errorMessage: '更新视图失败',
  })
}

export async function deleteDepartureView(id: string): Promise<{ ok: true; data: unknown } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/departure-ledger/saved-views/${id}`, {
      method: 'DELETE',
      errorMessage: '删除视图失败',
    })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除视图失败' }
  }
}
