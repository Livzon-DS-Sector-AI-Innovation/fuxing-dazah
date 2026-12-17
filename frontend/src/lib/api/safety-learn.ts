import { apiDelete, apiGet, apiFetchPaginated, apiPost, apiPut } from '@/lib/http-client'
import type {
  LearnCourse,
  LearnCourseDetail,
  LearnCourseListParams,
  LearnLesson,
  LearnMedia,
  LedgerFilterOptions,
} from '@/types/safety'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const LEARN_BASE = `${API_BASE}/api/v1/safety/learn`

function qs(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === '') return
    search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** 课程列表（分页，按级次/状态/名称筛选；带小节数与处理状态聚合） */
export async function fetchLearnCourses(params: LearnCourseListParams = {}) {
  return apiFetchPaginated<LearnCourse>(`${LEARN_BASE}/courses${qs({ ...params })}`)
}

/** 课程详情（含按顺序的小节与媒体状态） */
export async function fetchLearnCourse(id: string): Promise<LearnCourseDetail> {
  return apiGet<LearnCourseDetail>(`${LEARN_BASE}/courses/${id}`)
}

/** 新建课程（落成草稿） */
export async function createLearnCourse(data: {
  title: string
  level_tag: string
  is_required: boolean
  description?: string | null
}): Promise<LearnCourse> {
  return apiPost<LearnCourse>(`${LEARN_BASE}/courses`, data)
}

/** 改课程信息（已发布课程直接生效） */
export async function updateLearnCourse(
  id: string,
  data: { title?: string; level_tag?: string; is_required?: boolean; description?: string | null },
): Promise<LearnCourse> {
  return apiPut<LearnCourse>(`${LEARN_BASE}/courses/${id}`, data)
}

/** 发布课程（每个小节的媒体就绪/未转码才能发） */
export async function publishLearnCourse(id: string): Promise<LearnCourse> {
  return apiPost<LearnCourse>(`${LEARN_BASE}/courses/${id}/publish`)
}

/** 下架课程 */
export async function unpublishLearnCourse(id: string): Promise<LearnCourse> {
  return apiPost<LearnCourse>(`${LEARN_BASE}/courses/${id}/unpublish`)
}

/** 删除课程（仅草稿/已下架） */
export async function deleteLearnCourse(id: string): Promise<void> {
  await apiDelete(`${LEARN_BASE}/courses/${id}`)
}

/** 新增小节（可先建节后挂媒体） */
export async function addLearnLesson(
  courseId: string,
  data: { title: string; lesson_type: string; media_id?: string | null },
): Promise<LearnLesson> {
  return apiPost<LearnLesson>(`${LEARN_BASE}/courses/${courseId}/lessons`, data)
}

/** 改小节标题；带 media_id 即换媒体（小节版本 +1） */
export async function updateLearnLesson(
  lessonId: string,
  data: { title?: string; media_id?: string | null },
): Promise<LearnLesson> {
  return apiPut<LearnLesson>(`${LEARN_BASE}/lessons/${lessonId}`, data)
}

/** 删除小节（直接生效；媒体释放） */
export async function deleteLearnLesson(lessonId: string): Promise<void> {
  await apiDelete(`${LEARN_BASE}/lessons/${lessonId}`)
}

/** 小节全量重排 */
export async function reorderLearnLessons(courseId: string, lessonIds: string[]): Promise<LearnLesson[]> {
  return apiPost<LearnLesson[]>(`${LEARN_BASE}/courses/${courseId}/lessons/reorder`, {
    lesson_ids: lessonIds,
  })
}

/** 媒体列表（编辑页「选已有的媒体」用） */
export async function fetchLearnMedias(params: {
  media_type?: string
  status?: string
  keyword?: string
  page?: number
  page_size?: number
}) {
  return apiFetchPaginated<LearnMedia>(`${LEARN_BASE}/media${qs({ ...params })}`)
}

/** 媒体详情（处理状态、错误摘要） */
export async function fetchLearnMedia(id: string): Promise<LearnMedia> {
  return apiGet<LearnMedia>(`${LEARN_BASE}/media/${id}`)
}

/** 对媒体重新处理 */
export async function reprocessLearnMedia(id: string): Promise<LearnMedia> {
  return apiPost<LearnMedia>(`${LEARN_BASE}/media/${id}/reprocess`)
}

/**
 * 上传媒体：XHR 直连后端（请求体即文件内容），带进度回调。
 * `<video>` 与页面请求都靠 cookie 登录态（withCredentials），不走 Server Action——
 * 它对请求体有大小上限，也没有上传进度。错误文案与 http-client 的解析口径一致。
 */
export function uploadLearnMedia(
  file: File,
  onProgress?: (percent: number, speedText: string) => void,
): { promise: Promise<LearnMedia>; xhr: XMLHttpRequest } {
  const xhr = new XMLHttpRequest()
  const promise = new Promise<LearnMedia>((resolve, reject) => {
    const startedAt = Date.now()
    xhr.open('POST', `${LEARN_BASE}/media?filename=${encodeURIComponent(file.name)}`)
    xhr.withCredentials = true
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.responseType = 'json'
    xhr.upload.onprogress = (event) => {
      if (!onProgress || !event.lengthComputable) return
      const percent = Math.round((event.loaded / event.total) * 100)
      const seconds = Math.max((Date.now() - startedAt) / 1000, 0.1)
      const mbPerSecond = event.loaded / seconds / (1024 * 1024)
      const speedText =
        mbPerSecond >= 1 ? `${mbPerSecond.toFixed(1)} MB/s` : `${Math.round(mbPerSecond * 1024)} KB/s`
      onProgress(percent, speedText)
    }
    xhr.onerror = () => reject(new Error('网络错误，上传失败'))
    xhr.onabort = () => reject(new Error('上传已取消'))
    xhr.onload = () => {
      const body = (xhr.response ?? {}) as {
        data?: LearnMedia
        message?: string
        detail?: unknown
      }
      if (xhr.status >= 200 && xhr.status < 300 && body.data) {
        resolve(body.data)
        return
      }
      const detailText = typeof body.detail === 'string' ? `（${body.detail}）` : ''
      reject(new Error(body.message || `上传失败（HTTP ${xhr.status}）${detailText}`))
    }
    xhr.send(file)
  })
  return { promise, xhr }
}

// ── 学习任务（L2 指派，管理端）──

// 类型统一定义在 types/safety.ts（L2 验收 P3-14）；这里沿用旧名 re-export 保持引用稳定
import type {
  LearnAdminAssignment as AdminAssignment,
  LearnAssignResult as AssignResult,
} from '@/types/safety'
import type { LedgerDetail, LedgerRow, SnapshotRow } from '@/types/safety'

export type { AdminAssignment, AssignResult }

/** 批量指派（一门课＋若干工号／部门） */
export async function assignLearnCourse(
  courseId: string,
  data: { employee_nos?: string[]; departments?: string[]; deadline_at?: string | null },
): Promise<AssignResult> {
  return apiPost<AssignResult>(`${LEARN_BASE}/assignments`, {
    course_id: courseId,
    ...data,
  })
}

/** 任务列表（分页＋筛选） */
export async function fetchLearnAssignments(params: {
  course_id?: string
  status?: string
  keyword?: string
  page?: number
  page_size?: number
}) {
  return apiFetchPaginated<AdminAssignment>(`${LEARN_BASE}/assignments${qs({ ...params })}`)
}

export async function recallLearnAssignment(id: string): Promise<void> {
  await apiPost(`${LEARN_BASE}/assignments/${id}/recall`)
}

export async function resetLearnAssignment(id: string): Promise<void> {
  await apiPost(`${LEARN_BASE}/assignments/${id}/reset`)
}

export async function resendLearnAssignmentCard(id: string): Promise<void> {
  await apiPost(`${LEARN_BASE}/assignments/${id}/resend-card`)
}

export async function setLearnAssignmentDeadline(id: string, deadlineAt: string | null): Promise<void> {
  await apiPut(`${LEARN_BASE}/assignments/${id}/deadline`, { deadline_at: deadlineAt })
}

// ── 学习台账（L4-05）──

export interface LedgerListParams {
  department?: string
  course_id?: string
  status?: string
  keyword?: string
  study_from?: string
  study_to?: string
  page?: number
  page_size?: number
}

export async function fetchLearnLedger(params: LedgerListParams = {}) {
  return apiFetchPaginated<LedgerRow>(`${LEARN_BASE}/ledger${qs({ ...params })}`)
}

export async function fetchLearnLedgerDetail(id: string): Promise<LedgerDetail> {
  return apiGet<LedgerDetail>(`${LEARN_BASE}/ledger/${id}`)
}

/** 台账筛选选项（出现过的部门与课程全量；不含已撤回任务） */
export async function fetchLearnLedgerFilterOptions(): Promise<LedgerFilterOptions> {
  return apiGet<LedgerFilterOptions>(`${LEARN_BASE}/ledger/filters`)
}

/** 导出台账 Excel（与列表同一套筛选） */
export async function exportLearnLedger(params: LedgerListParams = {}): Promise<Blob> {
  const response = await fetch(`${LEARN_BASE}/ledger/export${qs({ ...params })}`, {
    credentials: 'include',
  })
  if (!response.ok) {
    const text = await response.text().catch(() => '')
    throw new Error(text.slice(0, 200) || `导出失败: ${response.status}`)
  }
  return response.blob()
}

/** 催办（立刻给员工发学习提醒） */
export async function remindLearnAssignment(id: string): Promise<{ queued: boolean }> {
  return apiPost<{ queued: boolean }>(`${LEARN_BASE}/assignments/${id}/remind`)
}

/** 处理异常（清掉异常待处理标记，留痕） */
export async function resolveLearnAssignmentAbnormal(
  id: string,
): Promise<{ resolved_at: string | null }> {
  return apiPost(`${LEARN_BASE}/assignments/${id}/resolve`)
}

/** 重置底照（必填原因，留痕；之后工人可重注册） */
export async function resetLearnFaceProfile(employeeNo: string, reason: string): Promise<void> {
  await apiPost(`${LEARN_BASE}/face-profiles/${employeeNo}/reset`, { reason })
}

// ── 抓拍审计（L4-04）──

export async function fetchLearnSnapshots(params: {
  keyword?: string
  result?: string
  date_from?: string
  date_to?: string
  page?: number
  page_size?: number
}) {
  return apiFetchPaginated<SnapshotRow>(`${LEARN_BASE}/snapshots${qs({ ...params })}`)
}

/** 抓拍图片地址（<img>/新窗口打开；manage 权限，每次查看后端留痕） */
export function learnSnapshotImageUrl(id: string): string {
  return `${LEARN_BASE}/snapshots/${id}/image`
}
