'use server'

import { qualityFetch, qualityFetchBlob } from './_http'
import type { ActionResult, TemplateNode } from '@/types/quality'

export async function fetchTemplates(): Promise<ActionResult<TemplateNode[]>> {
  return qualityFetch<TemplateNode[]>(`/api/v1/quality/templates`, { fallback: '获取模板列表失败' })
}

export async function uploadTemplate(folder: string, formData: FormData): Promise<ActionResult<{ filename: string; folder: string; path: string; bound: boolean; matched: { doc_id: string; file_no: string; product_code: string } | null }>> {
  formData.append('folder', folder)
  return qualityFetch<{ filename: string; folder: string; path: string; bound: boolean; matched: { doc_id: string; file_no: string; product_code: string } | null }>(`/api/v1/quality/templates/upload`, { method: 'POST', body: formData, fallback: '上传模板失败' })
}

export async function createTemplateFolder(name: string): Promise<ActionResult<{ name: string }>> {
  return qualityFetch<{ name: string }>(`/api/v1/quality/templates/folders`, { method: 'POST', json: { name }, fallback: '创建文件夹失败' })
}

export async function deleteTemplateFolder(name: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/templates/folders`, { method: 'DELETE', json: { name }, fallback: '删除文件夹失败' })
}

export async function bindTemplate(template_path: string, standard_document_id: string, replaceExisting = false, description?: string): Promise<ActionResult<{ message: string; data: { template_path: string; sop_no: string | null; standard_document_id: string | null } }>> {
  return qualityFetch<{ message: string; data: { template_path: string; sop_no: string | null; standard_document_id: string | null } }>(`/api/v1/quality/templates/bindings`, { method: 'POST', json: { template_path, standard_document_id, replace_existing: replaceExisting, description }, fallback: '绑定模板失败' })
}

export async function deleteTemplateFile(path: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/templates/file`, { method: 'DELETE', json: { path }, fallback: '删除模板失败' })
}

/** 下载 COA 模板文件（带鉴权；后端端点已加 require_permission）。 */
export async function downloadTemplateFile(path: string): Promise<ActionResult<Blob>> {
  return qualityFetchBlob(`/api/v1/quality/templates/${encodeURIComponent(path).replace(/%2F/g, '/')}/download`, { fallback: '下载模板失败' })
}

/** 简易维护：上传计算表自动识别同版式模板（返回候选，无需会写 JSON）。 */
export async function autoDetectTemplate(file: File, password?: string): Promise<ActionResult<{
  data: { table_no: string; candidates: { template_table_no: string; product_name: string; description: string; component_count: number; value_count: number; blank?: boolean; name_shift: number; value_shift: number; step: number | null; samples: { name: string; value: number | null }[] }[] }
}>> {
  const form = new FormData()
  form.append('file', file)
  if (password) form.append('password', password)
  return qualityFetch<{
  data: { table_no: string; candidates: { template_table_no: string; product_name: string; description: string; component_count: number; value_count: number; blank?: boolean; name_shift: number; value_shift: number; step: number | null; samples: { name: string; value: number | null }[] }[] }
}>(`/api/v1/quality/lc/templates/auto-detect`, { method: 'POST', body: form, fallback: '自动识别失败' })
}

/** 简易维护：按同版式模板一键生成新表号配置（shifts 为版式列偏移，随候选回传）。 */
export async function autoCreateTemplate(table_no: string, template_table_no: string, shifts?: { name_shift?: number; value_shift?: number; step?: number }): Promise<ActionResult<{ message: string; data: { id: string; table_no: string } }>> {
  return qualityFetch<{ message: string; data: { id: string; table_no: string } }>(`/api/v1/quality/lc/templates/auto-create`, { method: 'POST', json: { table_no, template_table_no, ...shifts }, fallback: '生成配置失败' })
}
