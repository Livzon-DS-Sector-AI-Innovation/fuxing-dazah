'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, RetainedSample } from '@/types/quality'

export async function fetchRetainedSamples(params?: {
  sourceType?: string; batchNo?: string; status?: string
}): Promise<ActionResult<{ data: RetainedSample[] }>> {
  const q = new URLSearchParams()
  if (params?.sourceType) q.set('source_type', params.sourceType)
  if (params?.batchNo) q.set('batch_no', params.batchNo)
  if (params?.status) q.set('status', params.status)
  const qs = q.toString() ? `?${q}` : ''
  return qualityFetch<{ data: RetainedSample[] }>(`/api/v1/quality/retained-samples${qs}`, { fallback: '获取留样台账失败' })
}

export async function createRetainedSample(input: Partial<RetainedSample>): Promise<ActionResult<{ message: string; data: RetainedSample }>> {
  return qualityFetch<{ message: string; data: RetainedSample }>(`/api/v1/quality/retained-samples`, { method: 'POST', json: input, fallback: '留样登记失败' })
}

export async function updateRetainedSample(id: string, input: Partial<RetainedSample>): Promise<ActionResult<{ message: string; data: RetainedSample }>> {
  return qualityFetch<{ message: string; data: RetainedSample }>(`/api/v1/quality/retained-samples/${id}`, { method: 'PUT', json: input, fallback: '更新失败' })
}

export async function destroyRetainedSample(id: string, input: { destroyed_at: string; remark?: string }): Promise<ActionResult<{ message: string; data: RetainedSample }>> {
  return qualityFetch<{ message: string; data: RetainedSample }>(`/api/v1/quality/retained-samples/${id}/destroy`, { method: 'POST', json: input, fallback: '销毁登记失败' })
}

export async function deleteRetainedSample(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/retained-samples/${id}`, { method: 'DELETE', fallback: '删除失败' })
}

export async function exportRetainedSamples(params?: {
  sourceType?: string; batchNo?: string; status?: string
}): Promise<ActionResult<Blob>> {
  const q = new URLSearchParams()
  if (params?.sourceType) q.set('source_type', params.sourceType)
  if (params?.batchNo) q.set('batch_no', params.batchNo)
  if (params?.status) q.set('status', params.status)
  const qs = q.toString() ? `?${q}` : ''
  return qualityFetchBlob(`/api/v1/quality/retained-samples/export${qs}`, { fallback: '导出失败' })
}
