'use server'

import { qualityFetch } from './_http'
import type { ActionResult, StandardDocument, StandardImportDraft, StandardImportDraftItem, StandardItem } from '@/types/quality'

export async function fetchStandardDocuments(): Promise<ActionResult<{ data: StandardDocument[] }>> {
  return qualityFetch<{ data: StandardDocument[] }>(`/api/v1/quality/standards/documents`, { fallback: '获取标准文档失败' })
}

export async function createStandardDocument(data: Partial<StandardDocument>): Promise<ActionResult<{ data: { id: string } }>> {
  return qualityFetch<{ data: { id: string } }>(`/api/v1/quality/standards/documents`, { method: 'POST', json: data, fallback: '创建标准文档失败' })
}

export async function updateStandardDocument(id: string, data: Partial<StandardDocument>): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/standards/documents/${id}`, { method: 'PUT', json: data, fallback: '更新标准文档失败' })
}

export async function deleteStandardDocument(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/standards/documents/${id}`, { method: 'DELETE', fallback: '删除标准文档失败' })
}

export async function fetchStandardItems(docId: string): Promise<ActionResult<{ data: StandardItem[] }>> {
  return qualityFetch<{ data: StandardItem[] }>(`/api/v1/quality/standards/documents/${docId}/items`, { fallback: '获取标准行失败' })
}

export async function createStandardItem(docId: string, data: Partial<StandardItem>): Promise<ActionResult<{ data: { id: string } }>> {
  return qualityFetch<{ data: { id: string } }>(`/api/v1/quality/standards/documents/${docId}/items`, { method: 'POST', json: data, fallback: '新增标准行失败' })
}

export async function updateStandardItem(id: string, data: Partial<StandardItem>): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/standards/items/${id}`, { method: 'PUT', json: data, fallback: '更新标准行失败' })
}

export async function deleteStandardItem(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/standards/items/${id}`, { method: 'DELETE', fallback: '删除标准行失败' })
}

export async function importStandardDocPreview(formData: FormData): Promise<ActionResult<{ message: string; data: StandardImportDraft }>> {
  return qualityFetch<{ message: string; data: StandardImportDraft }>(`/api/v1/quality/standards/import-doc/preview`, { method: 'POST', body: formData, fallback: '解析失败' })
}

export async function importStandardDocConfirm(document: StandardImportDraft['document'], items: StandardImportDraftItem[]): Promise<ActionResult<{ message: string; data: { id: string; file_no: string; created_items: number; skipped_items: number; overwritten: boolean } }>> {
  return qualityFetch<{ message: string; data: { id: string; file_no: string; created_items: number; skipped_items: number; overwritten: boolean } }>(`/api/v1/quality/standards/import-doc/confirm`, { method: 'POST', json: { document, items }, fallback: '确认导入失败' })
}
