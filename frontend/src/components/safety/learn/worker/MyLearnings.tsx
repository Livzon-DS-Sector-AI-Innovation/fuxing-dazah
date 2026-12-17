'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Card, Pagination, Spin, Tag } from 'antd'
import { useQuery } from '@tanstack/react-query'
import {
  fetchWorkerAssignments,
  fetchWorkerMe,
  formatStudySeconds,
  type WorkerAssignment,
} from '@/lib/api/safety-learn-worker'
import { LEARN_LEVEL_LABELS, LEARN_PRIMARY } from '../shared'

type TabKey = '进行中' | '待开始' | '已完成'

const TAB_STATUS: Record<TabKey, string> = {
  进行中: 'in_progress',
  待开始: 'not_started',
  已完成: 'completed',
}

const PAGE_SIZE = 20

function deadlineText(assignment: WorkerAssignment): string {
  if (!assignment.deadline_at) return '不限期'
  const date = new Date(assignment.deadline_at)
  return `截止 ${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')}`
}

function AssignmentCard({ assignment }: { assignment: WorkerAssignment }) {
  const router = useRouter()
  const overdue =
    assignment.deadline_at != null &&
    assignment.status !== 'completed' &&
    new Date(assignment.deadline_at) < new Date()
  const buttonLabel =
    assignment.status === 'not_started' ? '开始学习' : assignment.status === 'completed' ? '回看' : '继续学习'
  return (
    <Card
      size="small"
      style={{ borderRadius: 12, marginBottom: 12 }}
      onClick={() => router.push(`/learn/assignments/${assignment.id}`)}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
        <span style={{ display: 'inline-flex', gap: 8 }}>
          <Tag color={LEARN_LEVEL_LABELS[assignment.level_tag as keyof typeof LEARN_LEVEL_LABELS]?.color ?? 'default'}>
            {LEARN_LEVEL_LABELS[assignment.level_tag as keyof typeof LEARN_LEVEL_LABELS]?.label ?? assignment.level_tag}
          </Tag>
          {assignment.is_required ? <Tag color="red">必修</Tag> : <Tag>选修</Tag>}
        </span>
        <span style={{ color: overdue ? '#e03131' : '#5d5b54', fontSize: 13 }}>
          {overdue ? '逾期 · ' : ''}
          {deadlineText(assignment)}
        </span>
      </div>
      <div style={{ fontSize: 17, fontWeight: 600, marginBottom: 8 }}>{assignment.course_title}</div>
      <div style={{ color: '#5d5b54', fontSize: 13, marginBottom: 12 }}>
        已学 {formatStudySeconds(assignment.studied_seconds)}
        {assignment.last_lesson_position > 0 ? ` · 学到第 ${assignment.last_lesson_position} 节` : ''}
      </div>
      <button
        type="button"
        style={{
          width: '100%',
          height: 44,
          borderRadius: 8,
          border: 'none',
          background: LEARN_PRIMARY,
          color: '#fff',
          fontSize: 15,
          fontWeight: 500,
        }}
      >
        {buttonLabel}
      </button>
    </Card>
  )
}

/** 我的学习（模拟图①）：顶部身份、三个数、状态筛选、任务卡片。 */
export function MyLearnings() {
  const [tab, setTab] = useState<TabKey>('进行中')
  // 分页：一个页签下超过一页的任务要能翻到（原先只拿第一页的 20 条）
  const [page, setPage] = useState(1)
  const meQuery = useQuery({ queryKey: ['worker', 'me'], queryFn: fetchWorkerMe })
  const listQuery = useQuery({
    queryKey: ['worker', 'assignments', tab, page],
    queryFn: () => fetchWorkerAssignments(TAB_STATUS[tab], page, PAGE_SIZE),
  })

  if (meQuery.isError) {
    return (
      <Alert
        type="error"
        showIcon
        title={`加载失败：${(meQuery.error as Error).message}`}
        style={{ margin: 24 }}
      />
    )
  }
  const me = meQuery.data

  return (
    <div style={{ padding: 16 }}>
      <div style={{ marginBottom: 16 }}>
        <div style={{ fontSize: 20, fontWeight: 600 }}>{me?.name ?? ''}</div>
        <div style={{ color: '#5d5b54', fontSize: 13, marginTop: 2 }}>
          {me?.department ?? ''} · 工号 {me?.employee_no ?? ''}
        </div>
      </div>
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(3, 1fr)',
          gap: 8,
          marginBottom: 16,
        }}
      >
        {[
          { label: '今日', value: formatStudySeconds(me?.today_seconds ?? 0) },
          { label: '累计学习', value: formatStudySeconds(me?.total_seconds ?? 0) },
          { label: '待学完', value: `${me?.pending_count ?? 0} 门` },
        ].map((item) => (
          <div
            key={item.label}
            style={{ background: '#fff', borderRadius: 12, padding: '12px 8px', textAlign: 'center' }}
          >
            <div style={{ fontSize: 15, fontWeight: 600 }}>{item.value}</div>
            <div style={{ color: '#787671', fontSize: 12, marginTop: 2 }}>{item.label}</div>
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8, marginBottom: 16, overflowX: 'auto' }}>
        {(Object.keys(TAB_STATUS) as TabKey[]).map((key) => {
          const active = tab === key
          return (
            <button
              key={key}
              type="button"
              onClick={() => {
                setTab(key)
                setPage(1)
              }}
              style={{
                minWidth: 64,
                height: 44,
                padding: '0 16px',
                borderRadius: 9999,
                border: active ? `1px solid ${LEARN_PRIMARY}` : '1px solid #e5e3df',
                background: active ? LEARN_PRIMARY : 'transparent',
                color: active ? '#fff' : '#5d5b54',
                fontSize: 14,
                whiteSpace: 'nowrap',
              }}
            >
              {key}
            </button>
          )
        })}
      </div>
      {listQuery.isLoading && <Spin style={{ display: 'block', margin: '40px auto' }} />}
      {listQuery.isError && (
        <Alert type="error" showIcon title={`任务加载失败：${(listQuery.error as Error).message}`} />
      )}
      {(listQuery.data?.items ?? []).length === 0 && !listQuery.isLoading && (
        <Card style={{ textAlign: 'center', color: '#787671', borderRadius: 12 }}>
          这个页签下还没有任务
        </Card>
      )}
      {(listQuery.data?.items ?? []).map((assignment) => (
        <AssignmentCard key={assignment.id} assignment={assignment} />
      ))}
      {(listQuery.data?.total ?? 0) > PAGE_SIZE && (
        <div style={{ display: 'flex', justifyContent: 'center', marginTop: 8 }}>
          <Pagination
            current={page}
            pageSize={PAGE_SIZE}
            total={listQuery.data?.total ?? 0}
            showSizeChanger={false}
            showTotal={(total) => `共 ${total} 门`}
            onChange={setPage}
          />
        </div>
      )}
    </div>
  )
}
