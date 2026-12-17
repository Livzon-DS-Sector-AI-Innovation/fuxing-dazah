import { apiFetchPaginated, apiGet, apiPost, apiPut } from '@/lib/http-client'
import type {
  LevelCode,
  SafetyArchive,
  SafetyArchiveDetail,
  SafetyArchiveListParams,
  SafetyCorrectionPayload,
  SafetyDeptOfficer,
  SafetyDeptOfficerInput,
  SafetyDispatchStats,
  SafetyFollowupRoundStats,
  SafetyScanStats,
  SafetyTrainingContent,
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

/** 档案更正（权限 safety:archive:manage）：原因必填、逐字段留痕；前置条件不符后端回 400 */
export async function correctSafetyArchive(id: string, payload: SafetyCorrectionPayload): Promise<SafetyArchiveDetail> {
  return apiPost<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}/corrections`, payload)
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

// ── 手动操作与配置（设置页「手动操作／部门安全员／培训内容」页签、档案列表页）──

/** 手动触发一轮建档扫描（权限 safety:archive:manage）；上一轮没跑完会返回 409 */
export async function runSafetyArchiveScan(): Promise<SafetyScanStats> {
  return apiPost<SafetyScanStats>(`${SAFETY_BASE}/archives/scan`)
}

/** 立即跑一轮调度：补正回填 → 授权 → 发卡 → 待补正卡 → 同步中转表 → 重试回调（权限 safety:archive:manage）；上一轮没跑完会返回 409 */
export async function runSafetyCardsDispatch(): Promise<SafetyDispatchStats> {
  return apiPost<SafetyDispatchStats>(`${SAFETY_BASE}/cards/dispatch`)
}

/** 手动触发一轮跟进（催办与停滞刷新；重复间隔的闸仍然生效，权限 safety:archive:manage）；上一轮没跑完会返回 409 */
export async function runSafetyFollowup(): Promise<SafetyFollowupRoundStats> {
  return apiPost<SafetyFollowupRoundStats>(`${SAFETY_BASE}/followup/run`)
}

/** 培训内容清单（只读，按级次分组，取该级最新版本；权限 safety:config:read） */
export async function fetchSafetyTrainingContents(): Promise<SafetyTrainingContent[]> {
  return apiGet<SafetyTrainingContent[]>(`${SAFETY_BASE}/training-contents`)
}

/** 部门安全员配置列表（按部门名排序，可按部门名或任一姓名关键字筛选；权限 safety:config:read） */
export async function fetchSafetyDeptOfficers(keyword?: string): Promise<SafetyDeptOfficer[]> {
  return apiGet<SafetyDeptOfficer[]>(`${SAFETY_BASE}/dept-officers${qs({ keyword })}`)
}

/** 新增或覆盖一个部门的配置（没传的字段保持原值，传 null 清空；后端对有变化的字段逐条留痕；权限 safety:config:manage） */
export async function upsertSafetyDeptOfficer(payload: SafetyDeptOfficerInput): Promise<SafetyDeptOfficer> {
  return apiPut<SafetyDeptOfficer>(`${SAFETY_BASE}/dept-officers`, payload)
}
