'use client'

// 培训：文件上传类请求（浏览器直连后端）；同域其余接口见 actions/hr/training.ts。

import { fetchHrUpload } from './_http'
import type { TrainingTemplateVersion } from '@/types/hr/trainingTemplates'
import type { PlanUploadBatchSync } from '@/types/hr/factoryTraining'

/** AI 生成考核内容（上传培训材料，FormData 转发） */
export async function generateAssessmentQuestions(formData: FormData): Promise<{ data: unknown }> {
  return fetchHrUpload('/hr/training-notification/generate-assessment', formData, '生成失败')
}

/**
 * 上传年度计划明细（Excel）
 *
 * 失败不抛错而是结构化返回：这条契约定在走 Server Action 的时期（那时抛出的错误在生产构建里
 * 会被 Next 脱敏，后端的中文提示到不了用户眼前）；调用方按 ok 分支，改直连后保持不变。
 */
export async function uploadAnnualTrainingPlans(
  formData: FormData,
): Promise<
  { ok: true; message: string; batchSync?: PlanUploadBatchSync } | { ok: false; error: string }
> {
  try {
    const res = await fetchHrUpload<{
      message?: string; data?: { batch_sync?: PlanUploadBatchSync } | null
    }>('/hr/annual-training-plans/upload', formData, '上传失败')
    // batchSync：重传带到培训执行的汇总（有项目没带过去时页面弹窗逐条说明）
    return { ok: true, message: res.message || '上传成功', batchSync: res.data?.batch_sync ?? undefined }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '上传失败' }
  }
}

export async function uploadTrainers(formData: FormData): Promise<{ code: number; message: string; data: { created: number; updated: number } }> {
  return fetchHrUpload('/hr/trainers/upload', formData, '上传失败')
}

export async function uploadDeptTrainingPersonnel(formData: FormData): Promise<{ code: number; message: string; data: { created: number; updated: number } }> {
  return fetchHrUpload('/hr/dept-training-personnel/upload', formData, '上传失败')
}

/** 上传向导预检：自动识别 docx 里实际出现的 {占位符}（只识别，不校验） */
export async function inspectTrainingExportTemplate(formData: FormData): Promise<{
  code: number; message: string; data: { markers: string[] }
}> {
  return fetchHrUpload('/hr/training-export-templates/inspect', formData, '识别占位符失败')
}

/** 上传向导：按标签对照自动生成缺失的 {占位符}（返回改好的文件，未入库） */
export async function autofillTrainingExportTemplate(key: string, formData: FormData): Promise<{
  code: number; message: string; data: {
    file_base64: string | null
    placements: { marker: string; where: string }[]
    missing: string[]
    message?: string
  }
}> {
  return fetchHrUpload(`/hr/training-export-templates/autofill`, formData, '自动生成占位符失败')
}

export async function uploadTrainingExportTemplate(key: string, formData: FormData): Promise<{
  code: number; message: string; data: TrainingTemplateVersion
}> {
  return fetchHrUpload(`/hr/training-export-templates/${encodeURIComponent(key)}/upload`, formData, '上传失败')
}
