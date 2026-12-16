'use client'

// 招聘：文件上传类请求（浏览器直连后端）；同域其余接口见 actions/hr/recruitment.ts。

import { fetchHrUpload } from './_http'
import type { AiActionResult, ResumeParseResult, ResumeScreeningResultItem } from '@/types/hr'

/** 简历解析（上传简历 PDF，规则抽取 + LLM 补全；字段见 ResumeParseResult） */
export async function parseResumeAction(formData: FormData): Promise<{ data: ResumeParseResult }> {
  return fetchHrUpload('/hr/candidates/parse-resume', formData, '简历解析失败')
}

/** AI 筛选一份简历（前端逐份调用展示进度）。 */
export async function screenResumeAction(
  jdId: string,
  file: File,
): Promise<AiActionResult<ResumeScreeningResultItem>> {
  const formData = new FormData()
  formData.append('file', file)
  try {
    const res = await fetchHrUpload<{ data: ResumeScreeningResultItem }>(
      `/hr/resume-screening/${jdId}`,
      formData,
      `「${file.name}」筛选失败`,
    )
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : `「${file.name}」筛选失败` }
  }
}
