'use client'

import dayjs from 'dayjs'
import { Input, Tag } from 'antd'
import type React from 'react'
import type { LearnCourse, LearnCourseStatus, LearnLevelTag, LearnMediaStatus } from '@/types/safety'
import { resetLearnFaceProfile } from '@/lib/api/safety-learn'

/** 工人端主色（frontend/DESIGN.md 的 Notion 紫；LearnTabBar/LessonView/MyLearnings 共用） */
export const LEARN_PRIMARY = '#5645d4'

/** 级次标签的中文名与配色（对照模拟图：公司级紫、部门级蓝、班组级橙、通用灰） */
export const LEARN_LEVEL_LABELS: Record<LearnLevelTag, { label: string; color: string }> = {
  company: { label: '公司级', color: 'purple' },
  department: { label: '部门级', color: 'blue' },
  team: { label: '班组级', color: 'orange' },
  common: { label: '通用', color: 'default' },
}

export const LEARN_COURSE_STATUS_LABELS: Record<
  LearnCourseStatus,
  { label: string; color: string }
> = {
  draft: { label: '草稿', color: 'default' },
  published: { label: '已发布', color: 'green' },
  unpublished: { label: '已下架', color: 'red' },
}

export const LEARN_MEDIA_STATUS_LABELS: Record<LearnMediaStatus, { label: string; color: string }> =
  {
    uploading: { label: '上传中', color: 'default' },
    pending: { label: '待处理', color: 'default' },
    processing: { label: '转码中', color: 'gold' },
    ready: { label: '就绪', color: 'green' },
    untranscoded: { label: '未转码', color: 'blue' },
    failed: { label: '失败', color: 'red' },
  }

/** 媒体处理的终态：到齐就停止轮询 */
export const MEDIA_TERMINAL_STATUSES = new Set(['ready', 'untranscoded', 'failed'])

/** 还在处理链路里走的小节数（转码中 n/m 与轮询判断；不含 failed 与未挂媒体） */
export function learnCourseInFlight(course: LearnCourse): number {
  const counts = course.lesson_status_counts ?? {}
  return (counts.uploading ?? 0) + (counts.pending ?? 0) + (counts.processing ?? 0)
}

/** 发布按钮置灰的原因；null 表示可发布（与后端发布校验同口径） */
export function learnCoursePublishBlockReason(course: LearnCourse): string | null {
  if (course.lesson_count === 0) return '课程还没有小节'
  if ((course.lesson_status_counts?.unassigned ?? 0) > 0) return '还有小节没挂媒体'
  if (learnCourseInFlight(course) > 0) return '还有小节的媒体没就绪'
  if ((course.lesson_status_counts?.failed ?? 0) > 0) return '有媒体处理失败，先处理再发布'
  return null
}

export function LearnLevelTagView({ level }: { level: LearnLevelTag }) {
  const meta = LEARN_LEVEL_LABELS[level] ?? { label: level, color: 'default' }
  return <Tag color={meta.color}>{meta.label}</Tag>
}

export function LearnCourseStatusTag({ status }: { status: LearnCourseStatus }) {
  const meta = LEARN_COURSE_STATUS_LABELS[status] ?? { label: status, color: 'default' }
  return <Tag color={meta.color}>{meta.label}</Tag>
}

export function LearnMediaStatusTag({ status }: { status: LearnMediaStatus | null }) {
  if (!status) return <Tag>未挂媒体</Tag>
  const meta = LEARN_MEDIA_STATUS_LABELS[status] ?? { label: status, color: 'default' }
  return <Tag color={meta.color}>{meta.label}</Tag>
}

/** 秒 → 「N 分钟」（不足 1 分钟按 1 分钟） */
export function formatLearnDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  return `${Math.max(1, Math.round(seconds / 60))} 分钟`
}

/**
 * ISO 时间 → 本地时区「MM-DD HH:mm」。
 * 接口回的是带 Z 的 UTC 时间，直接 slice 字符串会慢 8 小时（L1 验收 P2-2）。
 */
export function formatLearnDateTime(value: string | null | undefined): string {
  return value ? dayjs(value).format('MM-DD HH:mm') : '—'
}

/** 字节数 → 展示文本 */
export function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

/** 「重置底照」确认弹窗（台账列表行与记录详情抽屉共用；必填原因，留痕）。 */
export function confirmResetFaceProfile(
  modal: { confirm: (config: {
    title: string
    content: React.ReactNode
    onOk: () => Promise<void>
  }) => unknown },
  personName: string,
  employeeNo: string,
  onDone: () => void,
  onError: (message: string) => void,
): void {
  let reason = ''
  modal.confirm({
    title: `重置 ${personName} 的底照`,
    content: (
      <div>
        <div style={{ marginBottom: 8 }}>重置后这个人可以重新注册底照。必须填写原因（留痕）：</div>
        <Input.TextArea rows={2} onChange={(event) => { reason = event.target.value }} />
      </div>
    ),
    onOk: () =>
      resetLearnFaceProfile(employeeNo, reason)
        .then(onDone)
        .catch((error: Error) => {
          onError(error.message)
          throw error
        }),
  })
}
