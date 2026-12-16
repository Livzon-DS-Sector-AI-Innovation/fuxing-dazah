import { apiGet, apiPost } from '@/lib/http-client'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const ME_BASE = `${API_BASE}/api/v1/safety/learn/me`

/** 工人端接口：只认 cookie（credentials: 'include' 由 http-client 统一带上）。 */

export interface WorkerMe {
  name: string
  department: string | null
  employee_no: string
  today_seconds: number
  total_seconds: number
  pending_count: number
}

export interface WorkerAssignment {
  id: string
  course_id: string
  course_title: string
  level_tag: string
  is_required: boolean
  status: string
  deadline_at: string | null
  completed_at: string | null
  studied_seconds: number
}

export interface WorkerLessonState {
  lesson_id: string
  title: string
  lesson_type: 'video' | 'doc'
  position: number
  version: number
  studied_seconds: number
  completed: boolean
  unlocked: boolean
  review_mode: boolean
}

export interface WorkerAssignmentDetail extends WorkerAssignment {
  archive_id: string | null
  archive_level: string | null
  card_status: string | null
  lessons: WorkerLessonState[]
}

export interface SessionView {
  session_token: string
  status: string
  review_mode?: boolean
  boundary?: number | null
  page?: number | null
  challenge: { challenge_id: string; remaining_seconds: number } | null
}

export interface HeartbeatView {
  session_status: string
  recorded_seconds: number
  boundary: number | null
  page: number | null
  challenge: { challenge_id: string; remaining_seconds: number } | null
  lesson_completed: boolean
  abnormal: boolean
}

export interface WorkerRecordItem {
  date: string
  course_title: string
  lesson_title: string
  record_type: 'video' | 'doc'
  recorded_seconds: number
  completed: boolean
}

export interface WorkerRecords {
  summary: Record<string, { video: number; doc: number }>
  challenge_stats: { issued: number; passed: number; timeout: number; all_responded: boolean }
  items: WorkerRecordItem[]
  total: number
}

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

export async function startSession(assignmentId: string, lessonId: string): Promise<SessionView> {
  return apiPost<SessionView>(
    `${ME_BASE}/assignments/${assignmentId}/lessons/${lessonId}/sessions`,
  )
}

export async function sendHeartbeat(
  token: string,
  body: { position?: number; page?: number },
): Promise<HeartbeatView> {
  return apiPost<HeartbeatView>(`${ME_BASE}/sessions/${token}/heartbeat`, body)
}

export async function resumeSession(token: string): Promise<SessionView> {
  return apiPost<SessionView>(`${ME_BASE}/sessions/${token}/resume`)
}

export async function endSession(token: string): Promise<void> {
  await apiPost(`${ME_BASE}/sessions/${token}/end`)
}

export async function passChallenge(challengeId: string): Promise<SessionView> {
  return apiPost<SessionView>(`${ME_BASE}/challenges/${challengeId}/pass`)
}

export async function finishReading(assignmentId: string, lessonId: string): Promise<{ completed: boolean }> {
  return apiPost<{ completed: boolean }>(
    `${ME_BASE}/assignments/${assignmentId}/lessons/${lessonId}/finish-reading`,
  )
}

export async function fetchWorkerRecords(): Promise<WorkerRecords> {
  return apiGet<WorkerRecords>(`${ME_BASE}/records`)
}

/** 工人端取流地址（<video>/阅读器用；只认 cookie） */
export function workerMediaUrl(lessonId: string, variant: 'video' | 'file' | 'cover'): string {
  return `${ME_BASE}/lessons/${lessonId}/media/${variant}`
}

/** 离开页面的最后一次心跳/结束：sendBeacon + fetch keepalive 双保险（探针退路） */
export function beaconPost(url: string, body: Record<string, unknown>): boolean {
  if (typeof navigator !== 'undefined' && typeof navigator.sendBeacon === 'function') {
    const blob = new Blob([JSON.stringify(body)], { type: 'application/json' })
    const ok = navigator.sendBeacon(url, blob)
    if (ok) return true
  }
  if (typeof fetch === 'function') {
    void fetch(url, {
      method: 'POST',
      credentials: 'include',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
  }
  return false
}
