'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, DailyReportItem, MonthlyReportSummary, QualityAlerts, QualityDashboard, SummaryMatrix, SummaryTrend } from '@/types/quality'

/** 已检验产品列表 */
export async function fetchSummaryProducts(): Promise<ActionResult<string[]>> {
  return qualityFetch<string[]>(`/api/v1/quality/summary/products`, { pick: 'data', fallback: '获取产品列表失败' })
}

export async function fetchSummaryMatrix(product_name?: string, date_from?: string, date_to?: string, include_in_progress?: boolean): Promise<ActionResult<{ data: SummaryMatrix }>> {
  const qs = new URLSearchParams()
  if (product_name) qs.set('product_name', product_name)
  if (date_from) qs.set('date_from', date_from)
  if (date_to) qs.set('date_to', date_to)
  if (include_in_progress) qs.set('include_in_progress', 'true')
  return qualityFetch<{ data: SummaryMatrix }>(`/api/v1/quality/summary/matrix?${qs.toString()}`, { fallback: '获取汇总矩阵失败' })
}

export async function exportSummaryMatrix(product_name?: string, date_from?: string, date_to?: string, include_in_progress?: boolean): Promise<ActionResult<Blob>> {
  const qs = new URLSearchParams()
  if (product_name) qs.set('product_name', product_name)
  if (date_from) qs.set('date_from', date_from)
  if (date_to) qs.set('date_to', date_to)
  if (include_in_progress) qs.set('include_in_progress', 'true')
  return qualityFetchBlob(`/api/v1/quality/summary/matrix/export?${qs.toString()}`, { fallback: '导出失败' })
}

export async function fetchItemTrend(itemName: string, product_name?: string, limit = 50): Promise<ActionResult<{ data: SummaryTrend }>> {
  const qs = new URLSearchParams({ item_name: itemName, limit: String(limit) })
  if (product_name) qs.set('product_name', product_name)
  return qualityFetch<{ data: SummaryTrend }>(`/api/v1/quality/summary/trend?${qs.toString()}`, { fallback: '获取趋势数据失败' })
}

export async function fetchQualityDashboard(): Promise<ActionResult<{ data: QualityDashboard }>> {
  return qualityFetch<{ data: QualityDashboard }>(`/api/v1/quality/dashboard/summary`, { fallback: '获取总览失败' })
}

export async function fetchDailyReports(date?: string, productName?: string): Promise<ActionResult<{ data: DailyReportItem[] }>> {
  const qp = new URLSearchParams()
  if (date) qp.set('date', date)
  if (productName) qp.set('product_name', productName)
  const qs = qp.toString() ? `?${qp}` : ''
  return qualityFetch<{ data: DailyReportItem[] }>(`/api/v1/quality/summary/daily-reports${qs}`, { fallback: '获取报告单汇总失败' })
}

/** 按月汇总报告单流水（月末归档对账）。 */
export async function fetchMonthlyReports(month?: string, productName?: string): Promise<ActionResult<{ data: MonthlyReportSummary }>> {
  const qp = new URLSearchParams()
  if (month) qp.set('month', month)
  if (productName) qp.set('product_name', productName)
  const qs = qp.toString() ? `?${qp}` : ''
  return qualityFetch<{ data: MonthlyReportSummary }>(`/api/v1/quality/summary/monthly-reports${qs}`, { fallback: '获取月度汇总失败' })
}

export async function fetchDashboardTrend(days = 7): Promise<ActionResult<{ data: { date: string; reports: number; completed_tasks: number }[] }>> {
  return qualityFetch<{ data: { date: string; reports: number; completed_tasks: number }[] }>(`/api/v1/quality/dashboard/trend?days=${days}`, { fallback: '获取看板趋势失败' })
}

export async function fetchDashboardAlerts(): Promise<ActionResult<{ data: QualityAlerts }>> {
  return qualityFetch<{ data: QualityAlerts }>(`/api/v1/quality/dashboard/alerts`, { fallback: '获取提醒中心失败' })
}
