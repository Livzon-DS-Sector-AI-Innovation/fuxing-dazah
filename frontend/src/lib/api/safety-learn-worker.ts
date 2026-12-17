import { apiFetchPaginated, apiGet, apiPost } from '@/lib/http-client'
import { buildLoginHref } from '@/lib/safe-next'
import type {
  FaceConsentView,
  WorkerAssignment,
  WorkerAssignmentDetail,
  WorkerChallenge,
  WorkerHeartbeatView,
  WorkerLessonState,
  WorkerMe,
  WorkerRecordItem,
  WorkerRecords,
  WorkerSessionView,
} from '@/types/safety'

// 工人端类型定义在 types/safety.ts（L3 验收 P3-15：类型归位）；这里按既有 import
// 路径 re-export，组件侧不用改
export type {
  FaceConsentView,
  WorkerAssignment,
  WorkerAssignmentDetail,
  WorkerChallenge,
  WorkerLessonState,
  WorkerMe,
  WorkerRecordItem,
  WorkerRecords,
}
export type SessionView = WorkerSessionView
export type HeartbeatView = WorkerHeartbeatView

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const ME_BASE = `${API_BASE}/api/v1/safety/learn/me`

/** 工人端接口：只认 cookie（credentials: 'include' 由 http-client 统一带上）。 */

/** 秒 → 「X 小时 Y 分」（不足 1 分钟显示秒） */
export function formatStudySeconds(seconds: number | null | undefined): string {
  if (seconds == null || seconds <= 0) return '0 分钟'
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  const rest = seconds % 60
  if (hours > 0) return `${hours} 小时 ${minutes} 分`
  if (minutes > 0) return `${minutes} 分钟`
  return `${Math.round(rest)} 秒`
}

export async function fetchWorkerMe(): Promise<WorkerMe> {
  return apiGet<WorkerMe>(`${ME_BASE}`)
}

/** 我的学习任务列表（按页取；后端默认每页 20 条，不分页时超过 20 条的任务看不到） */
export async function fetchWorkerAssignments(
  status?: string, page = 1, pageSize = 20,
): Promise<{ items: WorkerAssignment[]; total: number }> {
  const params = new URLSearchParams()
  if (status) params.set('status', status)
  params.set('page', String(page))
  params.set('page_size', String(pageSize))
  // 分页接口的 data 是数组、total 在外层 meta：apiGet 会把信封拆掉，用分页版取两样
  const result = await apiFetchPaginated<WorkerAssignment>(
    `${ME_BASE}/assignments?${params.toString()}`,
  )
  return { items: result.items, total: result.total }
}

export async function fetchWorkerAssignment(id: string): Promise<WorkerAssignmentDetail> {
  return apiGet<WorkerAssignmentDetail>(`${ME_BASE}/assignments/${id}`)
}

/**
 * 开会话：409 响应的 detail 是机器错误码（face_not_enrolled＝必做模式
 * 未注册 → 引导去注册页）。http-client 只给消息文本，这里自己发请求把码带上。
 */
export async function startSessionChecked(
  assignmentId: string,
  lessonId: string,
): Promise<WorkerSessionView> {
  const res = await fetch(
    `${ME_BASE}/assignments/${assignmentId}/lessons/${lessonId}/sessions`,
    { method: 'POST', credentials: 'include' },
  )
  const body: unknown = await res.json().catch(() => null)
  if (!res.ok) {
    const payload = (body ?? {}) as { message?: string; detail?: string }
    const err = new Error(payload.message || '开会话失败') as Error & { code?: string; status?: number }
    err.code = payload.detail
    err.status = res.status
    throw err
  }
  return unwrap<WorkerSessionView>(body)
}

/** 剥掉 { code, message, data } 外壳取 data；不是外壳就原样返回。 */
function unwrap<T>(body: unknown): T {
  const payload = (body ?? {}) as { data?: T | null }
  return (payload.data ?? (body as T)) as T
}

/** 心跳非 2xx 时抛的错误：带上响应里的 data（会话状态、当前验证），页面据此显示遮罩或「继续学习」。 */
export type HeartbeatError = Error & { status?: number; data?: WorkerHeartbeatView | null }

/**
 * 心跳：不走 apiPost——非 2xx 时要把响应里的 data 带给页面（等验证／已暂停的 409 都在
 * data 里说明会话状态），http-client 的错误只带 status。401 的处理与 http-client 一致。
 */
export async function sendHeartbeat(
  token: string,
  body: { position?: number; page?: number },
): Promise<WorkerHeartbeatView> {
  const res = await fetch(`${ME_BASE}/sessions/${token}/heartbeat`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const parsed: unknown = await res.json().catch(() => null)
  if (!res.ok) {
    if (typeof window !== 'undefined' && res.status === 401) {
      window.location.href = buildLoginHref(window.location.pathname + window.location.search)
      throw new Error('登录已过期，正在跳转...') as HeartbeatError
    }
    const payload = (parsed ?? {}) as { message?: string; data?: WorkerHeartbeatView | null }
    const err = new Error(payload.message || `心跳失败: ${res.status}`) as HeartbeatError
    err.status = res.status
    err.data = payload.data ?? null
    throw err
  }
  return unwrap<WorkerHeartbeatView>(parsed)
}

export async function resumeSession(token: string): Promise<WorkerSessionView> {
  return apiPost<WorkerSessionView>(`${ME_BASE}/sessions/${token}/resume`)
}

export async function endSession(token: string): Promise<void> {
  await apiPost(`${ME_BASE}/sessions/${token}/end`)
}

export async function passChallenge(challengeId: string): Promise<WorkerSessionView> {
  return apiPost<WorkerSessionView>(`${ME_BASE}/challenges/${challengeId}/pass`)
}

/** 字节 → Base64（分块避开 String.fromCharCode 参数上限；照片上传共用）。 */
function bytesToBase64(bytes: Uint8Array): string {
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

/** 提交人脸核验照（L4-03）：失败抛错（422 可重试 / 409 已暂停）。 */
export async function passFaceChallenge(
  challengeId: string,
  image: Uint8Array,
): Promise<WorkerSessionView> {
  return apiPost<WorkerSessionView>(`${ME_BASE}/challenges/${challengeId}/face`, {
    image_base64: bytesToBase64(image),
  })
}

// ── 底照注册（L4-02）──

export async function fetchFaceConsent(): Promise<FaceConsentView> {
  return apiGet<FaceConsentView>(`${ME_BASE}/face/consent`)
}

export async function acceptFaceConsent(): Promise<{ version: string }> {
  return apiPost<{ version: string }>(`${ME_BASE}/face/consent`, {})
}

export async function enrollFace(
  image: Uint8Array,
  idFields?: { id_name: string; id_number: string },
): Promise<{ enrolled: boolean; enrolled_at: string; id_check_done: boolean }> {
  return apiPost(`${ME_BASE}/face/enroll`, {
    image_base64: bytesToBase64(image),
    content_type: 'image/jpeg',
    ...(idFields ? { id_name: idFields.id_name, id_number: idFields.id_number } : {}),
  })
}

export async function finishReading(assignmentId: string, lessonId: string): Promise<{ completed: boolean }> {
  return apiPost<{ completed: boolean }>(
    `${ME_BASE}/assignments/${assignmentId}/lessons/${lessonId}/finish-reading`,
  )
}

export async function fetchWorkerRecords(page = 1, pageSize = 20): Promise<WorkerRecords> {
  return apiGet<WorkerRecords>(`${ME_BASE}/records?page=${page}&page_size=${pageSize}`)
}

/** 工人端取流地址（<video>/阅读器用；只认 cookie） */
export function workerMediaUrl(lessonId: string, variant: 'video' | 'file' | 'cover'): string {
  return `${ME_BASE}/lessons/${lessonId}/media/${variant}`
}

/**
 * 离开页面的最后一次心跳/结束：只走 fetch keepalive（L3 验收 P3-9——原先同时发
 * sendBeacon，跨域时带 JSON 过不了预检、静默失败），请求失败才退 sendBeacon。
 * 绝对地址不依赖部署时 rewrite 指向哪里。返回响应 JSON（sendBeacon 路径读不到，给 null）。
 */
async function beaconPostJson(url: string, body: Record<string, unknown>): Promise<unknown | null> {
  const payload = JSON.stringify(body)
  if (typeof fetch === 'function') {
    try {
      const res = await fetch(url, {
        method: 'POST',
        credentials: 'include',
        keepalive: true,
        headers: { 'Content-Type': 'application/json' },
        body: payload,
      })
      if (res.ok) {
        return (await res.json().catch(() => null)) as unknown
      }
    } catch {
      // fetch 失败（页面正在卸载/网络切换）：退 sendBeacon
    }
  }
  if (typeof navigator !== 'undefined' && typeof navigator.sendBeacon === 'function') {
    const blob = new Blob([payload], { type: 'application/json' })
    navigator.sendBeacon(url, blob)
  }
  return null
}

/** 离开补发的心跳；响应回来时回调（回前台对齐用补发那一拍的位置，L3 验收 P3-13）。 */
export function beaconHeartbeat(
  token: string,
  body: { position?: number; page?: number },
  onView?: (view: WorkerHeartbeatView) => void,
): void {
  void beaconPostJson(`${ME_BASE}/sessions/${token}/heartbeat`, body).then((data) => {
    if (onView !== undefined && data !== null && typeof data === 'object') {
      // 成功响应是 { code, message, data } 外壳：剥掉再交给页面（原先把外壳当成视图，
      // 读不到分界线，读 challenge 字段时还会抛错）
      onView(unwrap<WorkerHeartbeatView>(data))
    }
  })
}

/** 探针「离开补发」：与正式补发同一条通道（fetch keepalive 为主，sendBeacon 退路） */
export function beaconProbeEcho(body: Record<string, unknown>): void {
  void beaconPostJson(`${ME_BASE}/probe/echo`, body)
}

/** 探针回读最近一条补发请求（后端进程内存，重启即清） */
export async function fetchProbeLatest(): Promise<string | null> {
  const view = await apiGet<{ latest: string | null }>(`${ME_BASE}/probe/latest`)
  return view.latest ?? null
}
