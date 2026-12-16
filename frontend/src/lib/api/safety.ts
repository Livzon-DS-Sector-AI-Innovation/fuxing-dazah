import { apiFetchPaginated, apiGet, apiPost } from '@/lib/http-client'
import type {
  LevelCode,
  SafetyArchive,
  SafetyArchiveDetail,
  SafetyArchiveListParams,
  SafetyTrainingRecords,
} from '@/types/safety'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const SAFETY_BASE = `${API_BASE}/api/v1/safety`

function qs(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === '') return
    search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** 档案详情的查询键：重发卡、重试授权之后按它刷新 */
export const safetyArchiveKey = (id: string) => ['safety', 'archive', id] as const
export const safetyTrainingRecordsKey = (id: string) => ['safety', 'archive', id, 'training-records'] as const

/** 档案列表（分页，按状态 / 部门 / 当前级次 / 关键字筛选） */
export async function fetchSafetyArchives(params: SafetyArchiveListParams = {}) {
  const { required_pending, ...rest } = params
  return apiFetchPaginated<SafetyArchive>(
    `${SAFETY_BASE}/archives${qs({ ...rest, required_pending: required_pending ? 'true' : undefined })}`,
  )
}

/** 档案详情：主表＋三级进度＋变更记录＋卡片投递＋授权状态 */
export async function fetchSafetyArchive(id: string): Promise<SafetyArchiveDetail> {
  return apiGet<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}`)
}

/** 培训记录：每一级的线下培训日＋线上学习条目（按时间排序） */
export async function fetchSafetyTrainingRecords(id: string): Promise<SafetyTrainingRecords> {
  return apiGet<SafetyTrainingRecords>(`${SAFETY_BASE}/archives/${id}/training-records`)
}

/** 重发一张卡：发不出去的清零重试，已发过的原样再发一张；返回最新的档案详情 */
export async function resendSafetyCard(id: string, deliveryId: string): Promise<SafetyArchiveDetail> {
  return apiPost<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}/cards/${deliveryId}/resend`)
}

/** 重试授权：把重试次数清零，下一轮调度再给本人开通；返回最新的档案详情 */
export async function retrySafetyArchiveAccess(id: string): Promise<SafetyArchiveDetail> {
  return apiPost<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}/access/retry`)
}

/** 重发考试邀请：对该级当前待作答的场次再发一张（同 token）；返回最新的档案详情 */
export async function resendSafetyExamInvite(id: string, levelCode: LevelCode): Promise<SafetyArchiveDetail> {
  return apiPost<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}/exam/resend`, { level_code: levelCode })
}

/** 重发签字卡：该签字点再发一张（深链同）；返回最新的档案详情 */
export async function resendSafetySignCard(id: string, signatureId: string): Promise<SafetyArchiveDetail> {
  return apiPost<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}/signatures/${signatureId}/resend`)
}

/** 签名图 URL（走带权限的代理接口，页面缩略图用） */
export function safetySignatureImageUrl(id: string, signatureId: string): string {
  return `${SAFETY_BASE}/archives/${id}/signatures/${signatureId}/image`
}

/** 按需导出：拿档案的 PDF 文件流（带电子签名；未归档的每页带「未归档·预览」） */
export async function exportSafetyArchivePdf(id: string): Promise<Blob> {
  const response = await fetch(`${SAFETY_BASE}/archives/${id}/export`, {
    credentials: 'include',
  })
  await throwResponseError(response)
  return response.blob()
}

/** 浏览器侧触发下载（QA 的 COA 下载同款三件套） */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function throwResponseError(response: Response): Promise<void> {
  if (response.ok) return
  let message = `${response.status}`
  try {
    const body = (await response.json()) as { message?: string }
    if (body.message) message = body.message
  } catch {
    // 非 JSON 错误体：就用状态码
  }
  throw new Error(message)
}
