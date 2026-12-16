import { apiGet, apiPost } from '@/lib/http-client'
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

export async function fetchWorkerAssignments(status?: string): Promise<{ items: WorkerAssignment[]; total: number }> {
  const query = status ? `?status=${encodeURIComponent(status)}` : ''
  const envelope = await apiGet<{ data?: WorkerAssignment[]; meta?: { total?: number } }>(
    `${ME_BASE}/assignments${query}`,
  )
  return {
    items: envelope.data ?? [],
    total: envelope.meta?.total ?? 0,
  }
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
  return unwrap(body)
}

function unwrap(body: unknown): WorkerSessionView {
  const payload = (body ?? {}) as { data?: WorkerSessionView | null }
  return payload.data ?? (body as WorkerSessionView)
}

export async function sendHeartbeat(
  token: string,
  body: { position?: number; page?: number },
): Promise<WorkerHeartbeatView> {
  return apiPost<WorkerHeartbeatView>(`${ME_BASE}/sessions/${token}/heartbeat`, body)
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
      onView(data as WorkerHeartbeatView)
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
