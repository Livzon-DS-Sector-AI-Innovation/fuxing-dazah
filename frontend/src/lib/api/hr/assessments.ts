'use client'

// 考核 / 题库：文件上传类请求（浏览器直连后端）；同域其余接口见 actions/hr/assessments.ts。

import { fetchHrUpload } from './_http'
import type { ExamGenerateResponse } from '@/types/hr'

/** 从历史记录表（docx）导入题目 */
export async function importQuestionBankDocx(formData: FormData) {
  return fetchHrUpload<{ code: number; message: string; data?: unknown }>('/hr/question-bank/import-docx', formData, '导入失败')
}

/**
 * AI 生成笔试题（单选/判断/多选/填空）。FormData 里除了 file 和各题型数量，
 * 还可以带 subject（培训主题）、save_to_bank（'false' = 只返回题目不入题库，选题弹窗自己决定存不存）。
 * 不带 file = 不传材料、按培训主题出题。
 */
export async function generateExamQuestions(formData: FormData): Promise<ExamGenerateResponse> {
  return fetchHrUpload('/hr/exam/generate', formData, '出题失败')
}

/** AI 问答考核出题（简短问答，不落题库）；不上传文件时按 FormData 里的 subject 出题 */
export async function generateQaQuestions(formData: FormData): Promise<{
  message?: string
  data: { title: string; total_score: number; questions: { type: string; question: string; answer: string; score: number }[] }
}> {
  return fetchHrUpload('/hr/exam/generate-qa', formData, '问答出题失败')
}

/** 解析上传的题目文件（.docx / .xlsx / .txt），只返回题目供预览修改，不入库 */
export async function parseQuestionFile(formData: FormData): Promise<{
  message?: string
  data: { subject: string; questions: { question: string; answer: string; score: number; type?: string; file_no?: string | null }[] }
}> {
  return fetchHrUpload('/hr/exam/parse-questions', formData, '解析题目文件失败')
}
