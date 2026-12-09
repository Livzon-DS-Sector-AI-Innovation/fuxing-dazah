import { apiFetchPaginated, apiGet, apiPost } from '@/lib/http-client'
import type { LevelCode, SafetyArchive, SafetyArchiveDetail, SafetyArchiveListParams } from '@/types/safety'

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

/** 档案列表（分页，按状态 / 部门 / 当前级次 / 关键字筛选） */
export async function fetchSafetyArchives(params: SafetyArchiveListParams = {}) {
  return apiFetchPaginated<SafetyArchive>(`${SAFETY_BASE}/archives${qs({ ...params })}`)
}

/** 档案详情：主表＋三级进度＋变更记录＋卡片投递＋授权状态 */
export async function fetchSafetyArchive(id: string): Promise<SafetyArchiveDetail> {
  return apiGet<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}`)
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
