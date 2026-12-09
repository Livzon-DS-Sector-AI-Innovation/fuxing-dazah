'use server'

import { revalidatePath } from 'next/cache'
import type {
  QaAssessment,
  QaAssessmentScore,
  QaAssessmentCreateInput,
  QaScoreSaveInput,
  QuestionBankItem,
  ExamGenerateResponse,
  ExamExportData,
} from '@/types/hr'
import { fetchHrApi, fetchHrDownload } from './_helpers'
import { buildQueryString, API_BASE } from './_utils'
import { getAuthHeaders } from '@/lib/auth'

// ─── 问答/实操考核 ───

export async function fetchQaAssessments(params?: {
  department?: string; keyword?: string; page?: number; page_size?: number
}): Promise<{ data: QaAssessment[]; meta?: { total: number } }> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 20 })
  return fetchHrApi(`/hr/qa-assessments${qs}`, { errorMessage: '获取考核场次列表失败' })
}

export async function fetchQaAssessmentDetail(id: string): Promise<{
  data: { assessment: QaAssessment; scores: QaAssessmentScore[]; statistics: Record<string, unknown> }
}> {
  return fetchHrApi(`/hr/qa-assessments/${id}`, { errorMessage: '获取考核详情失败' })
}

export async function createQaAssessment(data: QaAssessmentCreateInput) {
  return fetchHrApi('/hr/qa-assessments', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建考核场次失败',
  })
}

export async function saveQaAssessmentScores(id: string, data: QaScoreSaveInput) {
  return fetchHrApi(`/hr/qa-assessments/${id}/scores`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '保存成绩失败',
  })
}

export async function deleteQaAssessment(id: string) {
  const res = await fetchHrApi(`/hr/qa-assessments/${id}`, {
    method: 'DELETE',
    errorMessage: '删除考核场次失败',
  })
  revalidatePath('/hr/training/notification')
  return res
}

/** 同步考核成绩到培训台账 */
export async function syncQaAssessmentLedger(id: string) {
  return fetchHrApi<{ code: number; message: string; data?: unknown }>(`/hr/qa-assessments/${id}/sync-ledger`, {
    method: 'POST',
    errorMessage: '同步失败',
  })
}

/** 按优秀/合格比例随机赋分（返回生成结果，供矩阵内继续调整） */
export async function randomizeQaScores(
  id: string,
  params?: { excellent_ratio?: number; pass_ratio?: number; excellent_line?: number; pass_line?: number }
): Promise<{
  code: number; message: string
  data: { generated: number; scores: { employee_name: string; employee_number: string; wrong_questions: number[]; total_score: number; grade: string; result_text: string; assessed_date: string }[] }
}> {
  const qs = buildQueryString({
    excellent_ratio: params?.excellent_ratio,
    pass_ratio: params?.pass_ratio,
    excellent_line: params?.excellent_line,
    pass_line: params?.pass_line,
  })
  return fetchHrApi(`/hr/qa-assessments/${id}/random-scores${qs}`, {
    method: 'POST',
    errorMessage: '随机赋分失败',
  })
}

/** 下载问答实操记录表（docx） */
export async function downloadQaAssessmentRecord(id: string): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/qa-assessments/${id}/export-record`)
  return { base64, filename: filename || '问答实操记录表.docx' }
}

/** 下载培训效果评估表（docx） */
export async function downloadQaAssessmentEvaluation(id: string, expectedCount?: number): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString({ expected_count: expectedCount })
  const { base64, filename } = await fetchHrDownload(`/hr/qa-assessments/${id}/export-evaluation${qs}`)
  return { base64, filename: filename || '培训效果评估表.docx' }
}

/** 下载考核成绩单（docx） */
export async function downloadQaAssessmentScores(id: string): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/qa-assessments/${id}/export-scores`, {
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || '成绩单.docx' }
}

// ─── 题库 ───

export async function fetchQuestionBank(params?: {
  file_no?: string; keyword?: string; department?: string; page?: number; page_size?: number
}): Promise<{ data: QuestionBankItem[]; meta?: { total: number } }> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 50 })
  return fetchHrApi(`/hr/question-bank${qs}`, { errorMessage: '题库检索失败' })
}

export async function addQuestionBankItems(items: {
  file_no?: string; subject?: string; question: string; answer?: string; score?: number; department?: string
}[], source = '手工录入') {
  return fetchHrApi('/hr/question-bank', {
    method: 'POST',
    body: JSON.stringify({ items, source }),
    errorMessage: '题目入库失败',
  })
}

export async function deleteQuestionBankItem(id: string) {
  return fetchHrApi(`/hr/question-bank/${id}`, {
    method: 'DELETE',
    errorMessage: '删除题目失败',
  })
}

/** 按文件编号批量统计题库题数（精确匹配，同材料打包口径；无题编号返回 0） */
export async function fetchQuestionBankCounts(fileNos: string[]): Promise<{
  data: { counts: Record<string, number> }
}> {
  return fetchHrApi(`/hr/question-bank/counts?file_nos=${encodeURIComponent(fileNos.join(','))}`, {
    errorMessage: '题库计数失败',
  })
}

/** 从历史记录表（docx）导入题目 */
export async function importQuestionBankDocx(formData: FormData) {
  return fetchHrApi<{ code: number; message: string; data?: unknown }>('/hr/question-bank/import-docx', {
    method: 'POST',
    body: formData,
    errorMessage: '导入失败',
  })
}

// ─── 笔试试卷 ───

export async function fetchExamPapers(params?: {
  department?: string; keyword?: string; page?: number; page_size?: number
}): Promise<{ data: unknown[]; meta?: { total: number } }> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 20 })
  return fetchHrApi(`/hr/exam-papers${qs}`, { errorMessage: '获取考卷列表失败' })
}

export async function saveExamPaper(payload: Record<string, unknown>): Promise<{ code: number; message: string; data: unknown }> {
  return fetchHrApi('/hr/exam-papers', {
    method: 'POST',
    body: JSON.stringify(payload),
    errorMessage: '保存考卷失败',
  })
}

/** 下载考卷（docx） */
export async function downloadExamPaper(id: string): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/exam-papers/${id}/download`)
  return { base64, filename: filename || '考卷.docx' }
}

// ─── AI 出题 ───

/**
 * AI 生成笔试题（单选/判断/多选/填空）。FormData 里除了 file 和各题型数量，
 * 还可以带 subject（培训主题）、save_to_bank（'false' = 只返回题目不入题库，选题弹窗自己决定存不存）。
 * 不带 file = 不传材料、按培训主题出题。
 */
export async function generateExamQuestions(formData: FormData): Promise<ExamGenerateResponse> {
  return fetchHrApi('/hr/exam/generate', { method: 'POST', body: formData, errorMessage: '出题失败' })
}

/** AI 问答考核出题（简短问答，不落题库）；不上传文件时按 FormData 里的 subject 出题 */
export async function generateQaQuestions(formData: FormData): Promise<{
  message?: string
  data: { title: string; total_score: number; questions: { type: string; question: string; answer: string; score: number }[] }
}> {
  return fetchHrApi('/hr/exam/generate-qa', {
    method: 'POST', body: formData, errorMessage: '问答出题失败',
  })
}

/** 解析上传的题目文件（.docx / .xlsx / .txt），只返回题目供预览修改，不入库 */
export async function parseQuestionFile(formData: FormData): Promise<{
  message?: string
  data: { subject: string; questions: { question: string; answer: string; score: number; type?: string; file_no?: string | null }[] }
}> {
  return fetchHrApi('/hr/exam/parse-questions', {
    method: 'POST', body: formData, errorMessage: '解析题目文件失败',
  })
}

/**
 * 题目同步到题库（同编号 + 同题干不重复入库）。
 * file_no 传 undefined = 老写法，拿主题当编号（AI 出题页）；传 '' = 不设编号，靠主题检索。
 * source 是题库里的「来源」（上传 / 手工录入），不传按 AI 生成记。
 */
export async function syncQaToBank(payload: {
  file_no?: string; subject?: string; source?: string
  questions: { question: string; answer: string; score?: number; options?: { label: string; text: string }[] }[]
}): Promise<{ data: { inserted: number }; message?: string }> {
  return fetchHrApi('/hr/exam/sync-qa-to-bank', {
    method: 'POST',
    body: JSON.stringify(payload),
    errorMessage: '同步题库失败',
  })
}

/** 导出试卷（docx） */
export async function exportExam(data: ExamExportData): Promise<{ base64: string; filename: string }> {
  const headers = await getAuthHeaders()
  const res = await fetch(`${API_BASE}/hr/exam/export`, {
    method: 'POST',
    headers,
    body: JSON.stringify(data),
  })
  if (!res.ok) {
    const text = await res.text()
    throw new Error(`导出失败: ${res.status} ${text}`)
  }
  const buffer = Buffer.from(await res.arrayBuffer())
  const safeTitle = data.title.replace(/[\\/:*?"<>|]/g, '_')
  return { base64: buffer.toString('base64'), filename: `${safeTitle}.docx` }
}
