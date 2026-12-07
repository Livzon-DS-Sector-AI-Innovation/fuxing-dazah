'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, EnvPlan, EnvPoint, EnvRecord, EnvTrend } from '@/types/quality'

export async function fetchEnvPoints(params?: {
  room?: string; monitorType?: string; status?: string; keyword?: string
}): Promise<ActionResult<{ data: EnvPoint[] }>> {
  const q = new URLSearchParams()
  if (params?.room) q.set('room', params.room)
  if (params?.monitorType) q.set('monitor_type', params.monitorType)
  if (params?.status) q.set('status', params.status)
  if (params?.keyword) q.set('keyword', params.keyword)
  const qs = q.toString() ? `?${q}` : ''
  return qualityFetch<{ data: EnvPoint[] }>(`/api/v1/quality/env/points${qs}`, { fallback: '获取监测点失败' })
}

export async function createEnvPoint(input: Partial<EnvPoint>): Promise<ActionResult<{ message: string; data: EnvPoint }>> {
  return qualityFetch<{ message: string; data: EnvPoint }>(`/api/v1/quality/env/points`, { method: 'POST', json: input, fallback: '监测点保存失败' })
}

export async function updateEnvPoint(id: string, input: Partial<EnvPoint>): Promise<ActionResult<{ message: string; data: EnvPoint }>> {
  return qualityFetch<{ message: string; data: EnvPoint }>(`/api/v1/quality/env/points/${id}`, { method: 'PUT', json: input, fallback: '监测点更新失败' })
}

export async function deleteEnvPoint(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/env/points/${id}`, { method: 'DELETE', fallback: '删除失败' })
}

export async function fetchEnvRecords(params?: {
  pointId?: string; judge?: string; dateFrom?: string; dateTo?: string; handleStatus?: string
}): Promise<ActionResult<{ data: EnvRecord[] }>> {
  const q = new URLSearchParams()
  if (params?.pointId) q.set('point_id', params.pointId)
  if (params?.judge) q.set('judge', params.judge)
  if (params?.dateFrom) q.set('date_from', params.dateFrom)
  if (params?.dateTo) q.set('date_to', params.dateTo)
  if (params?.handleStatus) q.set('handle_status', params.handleStatus)
  const qs = q.toString() ? `?${q}` : ''
  return qualityFetch<{ data: EnvRecord[] }>(`/api/v1/quality/env/records${qs}`, { fallback: '获取监测记录失败' })
}

export async function createEnvRecord(input: {
  point_id: string; record_date: string; result_value: number | null; remark?: string
}): Promise<ActionResult<{ message: string; data: EnvRecord | null }>> {
  return qualityFetch<{ message: string; data: EnvRecord | null }>(`/api/v1/quality/env/records`, { method: 'POST', json: input, fallback: '记录保存失败' })
}

export async function deleteEnvRecord(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/env/records/${id}`, { method: 'DELETE', fallback: '删除失败' })
}

export async function exportEnvRecords(params?: {
  pointId?: string; judge?: string; dateFrom?: string; dateTo?: string; handleStatus?: string
}): Promise<ActionResult<Blob>> {
  const q = new URLSearchParams()
  if (params?.pointId) q.set('point_id', params.pointId)
  if (params?.judge) q.set('judge', params.judge)
  if (params?.dateFrom) q.set('date_from', params.dateFrom)
  if (params?.dateTo) q.set('date_to', params.dateTo)
  if (params?.handleStatus) q.set('handle_status', params.handleStatus)
  const qs = q.toString() ? `?${q}` : ''
  return qualityFetchBlob(`/api/v1/quality/env/records/export${qs}`, { fallback: '导出失败' })
}

export async function fetchEnvTrend(pointId: string, days = 90): Promise<ActionResult<{ data: EnvTrend }>> {
  return qualityFetch<{ data: EnvTrend }>(`/api/v1/quality/env/trend?point_id=${pointId}&days=${days}`, { fallback: '获取趋势失败' })
}

export async function fetchEnvPlans(date?: string): Promise<ActionResult<{ data: { date: string; items: EnvPlan[] } }>> {
  const q = date ? `?date=${encodeURIComponent(date)}` : ''
  return qualityFetch<{ data: { date: string; items: EnvPlan[] } }>(`/api/v1/quality/env/plans${q}`, { fallback: '获取周期计划失败' })
}

export async function handleEnvRecord(recordId: string, input: { handled_remark?: string }): Promise<ActionResult<{ message: string; data: EnvRecord }>> {
  return qualityFetch<{ message: string; data: EnvRecord }>(`/api/v1/quality/env/records/${recordId}/handle`, { method: 'POST', json: input, fallback: '标记处理失败' })
}

export async function downloadEnvImportTemplate(type: 'points' | 'records'): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/env/import-template?type=${type}`, { fallback: '模板下载失败' })
}

export async function importEnvPoints(file: File): Promise<ActionResult<{ message: string; data: { created: number; skipped: number; errors: { row: number; reason: string }[] } }>> {
  const formData = new FormData()
  formData.append('file', file)
  return qualityFetch<{ message: string; data: { created: number; skipped: number; errors: { row: number; reason: string }[] } }>(`/api/v1/quality/env/points/import`, { method: 'POST', body: formData, fallback: '导入失败' })
}

export async function importEnvRecords(file: File): Promise<ActionResult<{ message: string; data: { created: number; errors: { row: number; reason: string }[] } }>> {
  const formData = new FormData()
  formData.append('file', file)
  return qualityFetch<{ message: string; data: { created: number; errors: { row: number; reason: string }[] } }>(`/api/v1/quality/env/records/import`, { method: 'POST', body: formData, fallback: '导入失败' })
}
