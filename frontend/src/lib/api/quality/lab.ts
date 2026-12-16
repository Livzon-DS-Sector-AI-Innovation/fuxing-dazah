'use client'

import { qualityFetch, qualityFetchBlob } from './_http'
import { getErrMsg } from '@/lib/quality'
import type { ActionResult, InspectionPlan, LabItem, MicroRecord } from '@/types/quality'

export async function fetchLabItems(itemType?: string, q?: string): Promise<ActionResult<{ data: LabItem[] }>> {
  const params = new URLSearchParams()
  if (itemType) params.set('item_type', itemType)
  if (q) params.set('q', q)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: LabItem[] }>(`/api/v1/quality/lab-items${qs}`, { fallback: '获取台账失败' })
}

export async function createLabItem(input: Partial<LabItem>): Promise<ActionResult<{ message: string; data: LabItem }>> {
  return qualityFetch<{ message: string; data: LabItem }>(`/api/v1/quality/lab-items`, { method: 'POST', json: input, fallback: '新增失败' })
}

export async function updateLabItem(id: string, input: Partial<LabItem>): Promise<ActionResult<{ message: string; data: LabItem }>> {
  return qualityFetch<{ message: string; data: LabItem }>(`/api/v1/quality/lab-items/${id}`, { method: 'PUT', json: input, fallback: '更新失败' })
}

export async function deleteLabItem(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/lab-items/${id}`, { method: 'DELETE', fallback: '删除失败' })
}

export async function fetchInspectionPlans(date?: string, department?: string): Promise<ActionResult<{ data: InspectionPlan[] }>> {
  const params = new URLSearchParams()
  if (date) params.set('date', date)
  if (department) params.set('department', department)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: InspectionPlan[] }>(`/api/v1/quality/inspection-plans${qs}`, { fallback: '获取请检计划失败' })
}

export async function createInspectionPlan(input: Partial<InspectionPlan>): Promise<ActionResult<{ message: string; data: InspectionPlan }>> {
  return qualityFetch<{ message: string; data: InspectionPlan }>(`/api/v1/quality/inspection-plans`, { method: 'POST', json: input, fallback: '新增失败' })
}

export async function updateInspectionPlanStatus(id: string, status: 'pending' | 'inspected', plan_time?: string): Promise<ActionResult<{ message: string; data: InspectionPlan }>> {
  return qualityFetch<{ message: string; data: InspectionPlan }>(`/api/v1/quality/inspection-plans/${id}/status`, { method: 'PUT', json: { status, plan_time }, fallback: '状态更新失败' })
}

export async function importInspectionPlans(file: File): Promise<ActionResult<{ message: string; data: { created: string[]; skipped: string[] } }>> {
  const formData = new FormData()
  formData.append('file', file)
  return qualityFetch<{ message: string; data: { created: string[]; skipped: string[] } }>(`/api/v1/quality/inspection-plans/import`, { method: 'POST', body: formData, fallback: '导入失败' })
}

export async function downloadInspectionPlanTemplate(): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/inspection-plans/template`, { fallback: '模板下载失败' })
}

export async function fetchMicroRecords(batchNo?: string): Promise<ActionResult<{ data: MicroRecord[] }>> {
  const params = new URLSearchParams()
  if (batchNo) params.set('batch_no', batchNo)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetch<{ data: MicroRecord[] }>(`/api/v1/quality/micro-records${qs}`, { fallback: '获取登记失败' })
}

export async function createMicroRecord(input: Partial<MicroRecord>): Promise<ActionResult<{ message: string; data: MicroRecord }>> {
  return qualityFetch<{ message: string; data: MicroRecord }>(`/api/v1/quality/micro-records`, { method: 'POST', json: input, fallback: '保存失败' })
}

export async function updateMicroRecord(id: string, input: Partial<MicroRecord>): Promise<ActionResult<{ message: string; data: MicroRecord }>> {
  return qualityFetch<{ message: string; data: MicroRecord }>(`/api/v1/quality/micro-records/${id}`, { method: 'PUT', json: input, fallback: '更新失败' })
}

export async function deleteMicroRecord(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/micro-records/${id}`, { method: 'DELETE', fallback: '删除失败' })
}

export async function uploadMicroPhotos(recordId: string, files: File[]): Promise<ActionResult<{ message: string; data: { photo_keys: string[] } }>> {
  const formData = new FormData()
  for (const f of files) formData.append('files', f)
  return qualityFetch<{ message: string; data: { photo_keys: string[] } }>(`/api/v1/quality/micro-records/${recordId}/photos`, { method: 'POST', body: formData, fallback: '照片上传失败' })
}

/** 把 Blob 读成 data URL。读取过程自包含，用标准的 Promise 包装即可；没有类型的 Blob 补 image/jpeg，否则 data URL 的 MIME 为空、浏览器不会当图片渲染。 */
function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error ?? new Error('读取照片失败'))
    reader.readAsDataURL(blob.type ? blob : new Blob([blob], { type: 'image/jpeg' }))
  })
}

/** 取微生物照片并转成 data URL 供预览。 */
export async function fetchMicroPhotoDataUrl(recordId: string, key: string): Promise<ActionResult<string>> {
  const res = await qualityFetchBlob(`/api/v1/quality/micro-records/${recordId}/photos/${encodeURIComponent(key)}`, { fallback: '照片加载失败' })
  if (!res.success) return res
  try {
    return { success: true, data: await blobToDataUrl(res.data) }
  } catch (err) {
    return { success: false, error: getErrMsg(err) }
  }
}

export async function exportMicroRecords(batchNo?: string): Promise<ActionResult<Blob>> {
  const params = new URLSearchParams()
  if (batchNo) params.set('batch_no', batchNo)
  const qs = params.toString() ? `?${params}` : ''
  return qualityFetchBlob(`/api/v1/quality/micro-records/export${qs}`, { fallback: '导出失败' })
}
