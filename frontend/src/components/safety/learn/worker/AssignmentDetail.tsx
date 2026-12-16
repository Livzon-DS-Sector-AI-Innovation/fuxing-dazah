'use client'

import { use } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Card, Spin, Tag } from 'antd'
import { useQuery } from '@tanstack/react-query'
import {
  fetchWorkerAssignment,
  formatStudySeconds,
  type WorkerLessonState,
} from '@/lib/api/safety-learn-worker'
import { LEARN_LEVEL_LABELS } from '../shared'

interface Props {
  params: Promise<{ assignmentId: string }>
}

function LessonRow({
  assignmentId,
  lesson,
}: {
  assignmentId: string
  lesson: WorkerLessonState
}) {
  const router = useRouter()
  return (
    <button
      type="button"
      disabled={!lesson.unlocked}
      onClick={() => router.push(`/learn/assignments/${assignmentId}/lessons/${lesson.lesson_id}`)}
      style={{
        width: '100%',
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        gap: 12,
        padding: 14,
        marginBottom: 8,
        borderRadius: 12,
        border: '1px solid #e5e3df',
        background: lesson.unlocked ? '#fff' : '#f0eeec',
        opacity: lesson.unlocked ? 1 : 0.6,
        cursor: lesson.unlocked ? 'pointer' : 'not-allowed',
        minHeight: 56,
        textAlign: 'left',
      }}
    >
      <span style={{ minWidth: 0 }}>
        <span style={{ display: 'block', fontWeight: 500 }}>
          {lesson.position}. {lesson.title}
          {lesson.completed ? ' ✅' : ''}
        </span>
        <span style={{ color: '#787671', fontSize: 12 }}>
          {lesson.lesson_type === 'video' ? '视频' : '教材'} · 已学{' '}
          {formatStudySeconds(lesson.studied_seconds)}
          {lesson.review_mode ? ' · 复习' : ''}
        </span>
      </span>
      <span style={{ color: '#787671', fontSize: 18, flexShrink: 0 }}>
        {lesson.unlocked ? '›' : '🔒'}
      </span>
    </button>
  )
}

/** 任务详情：小节按顺序解锁；点进未学完的小节开始学习。 */
export function AssignmentDetail({ params }: Props) {
  const { assignmentId } = use(params)
  const detailQuery = useQuery({
    queryKey: ['worker', 'assignment', assignmentId],
    queryFn: () => fetchWorkerAssignment(assignmentId),
  })

  if (detailQuery.isLoading) {
    return <Spin style={{ display: 'block', margin: '80px auto' }} />
  }
  if (detailQuery.isError || detailQuery.data === undefined) {
    return (
      <Alert
        type="error"
        showIcon
        title={`任务加载失败：${(detailQuery.error as Error)?.message ?? '未知错误'}`}
        style={{ margin: 24 }}
      />
    )
  }
  const detail = detailQuery.data

  return (
    <div style={{ padding: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
        <span style={{ display: 'inline-flex', gap: 8 }}>
          <Tag color={LEARN_LEVEL_LABELS[detail.level_tag as keyof typeof LEARN_LEVEL_LABELS]?.color ?? 'default'}>
            {LEARN_LEVEL_LABELS[detail.level_tag as keyof typeof LEARN_LEVEL_LABELS]?.label ?? detail.level_tag}
          </Tag>
          {detail.is_required ? <Tag color="red">必修</Tag> : <Tag>选修</Tag>}
        </span>
        {detail.deadline_at && (
          <span style={{ color: '#5d5b54', fontSize: 13 }}>
            截止 {new Date(detail.deadline_at).toLocaleDateString('zh-CN')}
          </span>
        )}
      </div>
      <h1 style={{ fontSize: 20, fontWeight: 600, margin: '4px 0 4px' }}>{detail.course_title}</h1>
      <div style={{ color: '#787671', fontSize: 13, marginBottom: 16 }}>
        已学 {formatStudySeconds(detail.studied_seconds)}
      </div>
      {detail.lessons.map((lesson) => (
        <LessonRow key={lesson.lesson_id} assignmentId={assignmentId} lesson={lesson} />
      ))}
      {detail.lessons.length === 0 && (
        <Card style={{ textAlign: 'center', color: '#787671', borderRadius: 12 }}>
          这门课还没有排内容
        </Card>
      )}
    </div>
  )
}
