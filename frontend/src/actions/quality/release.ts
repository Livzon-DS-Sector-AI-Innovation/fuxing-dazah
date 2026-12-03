'use server'

import { qualityFetch } from './_http'
import type { ActionResult, BatchRelease } from '@/types/quality'

export async function fetchBatchReleases(params?: { batchNo?: string; status?: string }): Promise<ActionResult<{ data: BatchRelease[] }>> {
  const q = new URLSearchParams()
  if (params?.batchNo) q.set('batch_no', params.batchNo)
  if (params?.status) q.set('status', params.status)
  const qs = q.toString() ? `?${q}` : ''
  return qualityFetch<{ data: BatchRelease[] }>(`/api/v1/quality/release-records${qs}`, { fallback: '获取放行记录失败' })
}

export async function createBatchRelease(input: { task_id: string; remark?: string }): Promise<ActionResult<{ message: string; data: BatchRelease }>> {
  return qualityFetch<{ message: string; data: BatchRelease }>(`/api/v1/quality/release-records`, { method: 'POST', json: input, fallback: '发起放行失败' })
}

export async function releaseBatchRecord(id: string, input: { release_remark?: string }): Promise<ActionResult<{ message: string; data: BatchRelease }>> {
  return qualityFetch<{ message: string; data: BatchRelease }>(`/api/v1/quality/release-records/${id}/release`, { method: 'POST', json: input, fallback: '放行失败' })
}
