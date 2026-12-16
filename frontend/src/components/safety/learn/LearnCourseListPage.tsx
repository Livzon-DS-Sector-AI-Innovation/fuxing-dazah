'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Button, Card, Input, Pagination, Popconfirm, Select, Table, Tag, Tooltip, Grid, message } from 'antd'
import { AssignModal, AssignmentDrawer } from './AssignDrawer'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, SearchOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { usePermission } from '@/hooks/usePermission'
import {
  deleteLearnCourse,
  fetchLearnCourses,
  publishLearnCourse,
  unpublishLearnCourse,
} from '@/lib/api/safety-learn'
import type { LearnCourse, LearnLevelTag } from '@/types/safety'
import {
  LEARN_LEVEL_LABELS,
  LearnCourseStatusTag,
  LearnLevelTagView,
  formatLearnDateTime,
  formatLearnDuration,
  learnCourseInFlight,
  learnCoursePublishBlockReason,
} from './shared'

const { useBreakpoint } = Grid

interface ListQuery {
  level?: string
  status?: string
  keyword?: string
  page: number
  page_size: number
}

/** 课程的「状态」列：还有媒体在转码时显示「转码中 n/m」，否则显示课程状态 */
function courseStatusView(course: LearnCourse) {
  const inFlight = learnCourseInFlight(course)
  if (course.lesson_count > 0 && inFlight > 0) {
    return (
      <Tag color="gold">
        转码中 {inFlight}/{course.lesson_count}
      </Tag>
    )
  }
  return <LearnCourseStatusTag status={course.status} />
}

export function LearnCourseListPage() {
  const router = useRouter()
  const queryClient = useQueryClient()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('safety:learn:manage')
  const screens = useBreakpoint()
  const isMobile = !screens.md
  const [messageApi, messageContext] = message.useMessage()

  const [query, setQuery] = useState<ListQuery>({ page: 1, page_size: 20 })
  const [keywordDraft, setKeywordDraft] = useState('')
  const [assignCourse, setAssignCourse] = useState<LearnCourse | null>(null)
  const [drawerCourse, setDrawerCourse] = useState<LearnCourse | null>(null)

  const listQuery = useQuery({
    queryKey: ['safety', 'learn', 'courses', query],
    queryFn: () => fetchLearnCourses(query),
    // 有课程还在转码时自动轮询，全部到终态就停（未挂媒体不算转码中）
    refetchInterval: (queryInstance) => {
      const rows = (queryInstance.state.data?.items ?? []) as LearnCourse[]
      const busy = rows.some((course) => learnCourseInFlight(course) > 0)
      return busy ? 2000 : false
    },
  })

  const publishMutation = useMutation({
    mutationFn: (course: LearnCourse) => publishLearnCourse(course.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] }),
    onError: (error) => messageApi.error((error as Error).message),
  })
  const unpublishMutation = useMutation({
    mutationFn: (course: LearnCourse) => unpublishLearnCourse(course.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] }),
    onError: (error) => messageApi.error((error as Error).message),
  })
  const deleteMutation = useMutation({
    mutationFn: (course: LearnCourse) => deleteLearnCourse(course.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] }),
    onError: (error) => messageApi.error((error as Error).message),
  })

  const actionButtons = (course: LearnCourse) => {
    const reason = learnCoursePublishBlockReason(course)
    const actions = (
      <>
        <Button
          type="link"
          size="small"
          style={{ padding: 0 }}
          onClick={() => router.push(`/safety/learn/courses/${course.id}`)}
        >
          编辑
        </Button>
        {course.status === 'published' ? (
          <Popconfirm
            title="下架后学员不能再打开这门课，确定下架？"
            onConfirm={() => unpublishMutation.mutate(course)}
          >
            <Button type="link" size="small" danger style={{ padding: 0 }}>
              下架
            </Button>
          </Popconfirm>
        ) : (
          <Tooltip title={reason ?? undefined}>
            {/* 禁用按钮不触发鼠标事件：外包一层 span 让 Tooltip 能弹出（L1 验收 P2-5） */}
            <span style={{ display: 'inline-flex' }}>
              <Button
                type="link"
                size="small"
                style={{ padding: 0 }}
                disabled={reason !== null}
                onClick={() => publishMutation.mutate(course)}
              >
                发布
              </Button>
            </span>
          </Tooltip>
        )}
        {course.status !== 'published' && (
          <Popconfirm
            title="删除课程会连带删除小节并释放媒体，确定删除？"
            onConfirm={() => deleteMutation.mutate(course)}
          >
            <Button type="link" size="small" danger style={{ padding: 0 }}>
              删除
            </Button>
          </Popconfirm>
        )}
      </>
    )
    if (!canManage) return null
    return (
      <span style={{ display: 'inline-flex', gap: 12 }}>
        {actions}
        <a
          onClick={() => setDrawerCourse(course)}
          style={{ fontSize: 14, color: '#0075de' }}
        >
          已指派
        </a>
        {course.status === 'published' && (
          <a
            onClick={() => setAssignCourse(course)}
            style={{ fontSize: 14, color: '#0075de' }}
          >
            指派
          </a>
        )}
      </span>
    )
  }

  const columns: ColumnsType<LearnCourse> = [
    { title: '课程名称', dataIndex: 'title', ellipsis: true },
    {
      title: '级次',
      dataIndex: 'level_tag',
      width: 100,
      render: (level: LearnLevelTag) => <LearnLevelTagView level={level} />,
    },
    {
      title: '小节',
      width: 130,
      render: (_: unknown, course: LearnCourse) => `${course.lesson_count} 节`,
    },
    {
      title: '总时长',
      width: 100,
      render: (_: unknown, course: LearnCourse) => formatLearnDuration(course.total_duration_seconds),
    },
    {
      title: '学习 / 完成',
      width: 110,
      render: (_: unknown, course: LearnCourse & { assigned_count?: number; assignment_completed_count?: number }) =>
        (course.assigned_count ?? 0) > 0
          ? `${course.assigned_count ?? 0} / ${course.assignment_completed_count ?? 0} 人`
          : '—',
    },
    { title: '状态', width: 120, render: (_: unknown, course: LearnCourse) => courseStatusView(course) },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 140,
      render: (value: string) => formatLearnDateTime(value),
    },
    {
      title: '操作',
      width: 240,
      render: (_: unknown, course: LearnCourse) => actionButtons(course),
    },
  ]

  const filterSelects = (
    <div
      style={{
        display: 'flex',
        flexWrap: 'wrap',
        gap: 8,
        alignItems: 'center',
        marginBottom: 16,
      }}
    >
      {isMobile ? (
        // 手机：筛选变可横向滑动的胶囊（级次+状态，模拟图 ⑩）＋ 名称输入
        <div style={{ marginBottom: 16 }}>
          <div style={{ display: 'flex', gap: 8, overflowX: 'auto', paddingBottom: 4 }}>
            {[
              { value: undefined, label: '全部' },
              ...(Object.keys(LEARN_LEVEL_LABELS) as LearnLevelTag[]).map((level) => ({
                value: level,
                label: LEARN_LEVEL_LABELS[level].label,
              })),
            ].map((option) => (
              <Tag.CheckableTag
                key={`level-${option.label}`}
                checked={query.level === option.value}
                onChange={() => setQuery((prev) => ({ ...prev, level: option.value, page: 1 }))}
                style={{ fontSize: 14, lineHeight: '20px', padding: '12px 16px', whiteSpace: 'nowrap' }}
              >
                {option.label}
              </Tag.CheckableTag>
            ))}
          </div>
          <div style={{ display: 'flex', gap: 8, overflowX: 'auto', paddingBottom: 4, marginTop: 8 }}>
            {[
              { value: undefined, label: '全部状态' },
              { value: 'draft', label: '草稿' },
              { value: 'published', label: '已发布' },
              { value: 'unpublished', label: '已下架' },
            ].map((option) => (
              <Tag.CheckableTag
                key={`status-${option.label}`}
                checked={query.status === option.value}
                onChange={() => setQuery((prev) => ({ ...prev, status: option.value, page: 1 }))}
                style={{ fontSize: 14, lineHeight: '20px', padding: '12px 16px', whiteSpace: 'nowrap' }}
              >
                {option.label}
              </Tag.CheckableTag>
            ))}
          </div>
          <Input
            style={{ marginTop: 8, height: 40 }}
            placeholder="课程名称"
            prefix={<SearchOutlined />}
            value={keywordDraft}
            onChange={(event) => setKeywordDraft(event.target.value)}
            onPressEnter={() => setQuery((prev) => ({ ...prev, keyword: keywordDraft || undefined, page: 1 }))}
          />
        </div>
      ) : (
        <>
          <span>级次</span>
          <Select
            style={{ width: 140 }}
            value={query.level ?? 'all'}
            onChange={(value) => setQuery((prev) => ({ ...prev, level: value === 'all' ? undefined : value, page: 1 }))}
            options={[
              { value: 'all', label: '全部' },
              ...(Object.keys(LEARN_LEVEL_LABELS) as LearnLevelTag[]).map((level) => ({
                value: level,
                label: LEARN_LEVEL_LABELS[level].label,
              })),
            ]}
          />
          <span>状态</span>
          <Select
            style={{ width: 140 }}
            value={query.status ?? 'all'}
            onChange={(value) =>
              setQuery((prev) => ({ ...prev, status: value === 'all' ? undefined : value, page: 1 }))
            }
            options={[
              { value: 'all', label: '全部' },
              { value: 'draft', label: '草稿' },
              { value: 'published', label: '已发布' },
              { value: 'unpublished', label: '已下架' },
            ]}
          />
          <Input
            style={{ width: 220 }}
            placeholder="课程名称"
            prefix={<SearchOutlined />}
            value={keywordDraft}
            onChange={(event) => setKeywordDraft(event.target.value)}
            onPressEnter={() => setQuery((prev) => ({ ...prev, keyword: keywordDraft || undefined, page: 1 }))}
          />
          <Button type="primary" onClick={() => setQuery((prev) => ({ ...prev, keyword: keywordDraft || undefined, page: 1 }))}>
            查询
          </Button>
        </>
      )}
    </div>
  )

  const createButton = canManage ? (
    <Button
      type="primary"
      icon={<PlusOutlined />}
      style={{ height: 40, minWidth: isMobile ? 96 : 120 }}
      onClick={() => router.push('/safety/learn/courses/new')}
    >
      新建课程
    </Button>
  ) : null

  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'flex-start',
          flexWrap: 'wrap',
          gap: 12,
          marginBottom: 16,
        }}
      >
        <div>
          <h1 style={{ fontSize: 24, fontWeight: 600, margin: 0 }}>课程库</h1>
          <p style={{ color: '#787671', margin: '4px 0 0' }}>
            上传视频与教材、编排小节；发布后可以指派学习
          </p>
        </div>
        {createButton}
      </div>

      {listQuery.isError && (
        <Alert type="error" showIcon title={`课程列表加载失败：${(listQuery.error as Error).message}`} style={{ marginBottom: 16 }} />
      )}

      {filterSelects}

      {isMobile ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {(listQuery.data?.items ?? []).map((course) => (
            <Card
              key={course.id}
              size="small"
              style={{ borderRadius: 12 }}
              styles={{ body: { padding: 16 } }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                <LearnLevelTagView level={course.level_tag} />
                {courseStatusView(course)}
              </div>
              <div style={{ fontSize: 18, fontWeight: 600, marginBottom: 8 }}>{course.title}</div>
              <div style={{ color: '#5d5b54', marginBottom: 4 }}>
                {course.lesson_count} 节 · {formatLearnDuration(course.total_duration_seconds)}
              </div>
              <div style={{ color: '#5d5b54', marginBottom: 12 }}>
                更新于 {formatLearnDateTime(course.updated_at)}
              </div>
              {canManage && (
                <div style={{ display: 'flex', gap: 12 }}>
                  <Button
                    block
                    onClick={() => router.push(`/safety/learn/courses/${course.id}`)}
                    style={{ height: 44 }}
                  >
                    编辑
                  </Button>
                  {course.status === 'published' ? (
                    <Popconfirm
                      title="下架后学员不能再打开这门课，确定下架？"
                      onConfirm={() => unpublishMutation.mutate(course)}
                    >
                      <Button block danger style={{ height: 44 }}>
                        下架
                      </Button>
                    </Popconfirm>
                  ) : (
                    <Tooltip title={learnCoursePublishBlockReason(course) ?? undefined}>
                      <span style={{ display: 'block', flex: 1 }}>
                        <Button
                          block
                          disabled={learnCoursePublishBlockReason(course) !== null}
                          onClick={() => publishMutation.mutate(course)}
                          style={{ height: 44 }}
                        >
                          发布
                        </Button>
                      </span>
                    </Tooltip>
                  )}
                </div>
              )}
              {/* 手机上也能指派（L2 验收 P2-6：入口原来只在桌面表格行里） */}
              {canManage && (
                <div style={{ display: 'flex', gap: 12, marginTop: 8 }}>
                  {course.status === 'published' && (
                    <Button block style={{ height: 44 }} onClick={() => setAssignCourse(course)}>
                      指派
                    </Button>
                  )}
                  <Button block style={{ height: 44 }} onClick={() => setDrawerCourse(course)}>
                    已指派
                  </Button>
                </div>
              )}
            </Card>
          ))}
          {(listQuery.data?.items ?? []).length === 0 && !listQuery.isLoading && (
            <Card style={{ textAlign: 'center', color: '#787671' }}>还没有课程，点右上角「新建课程」开始。</Card>
          )}
          {(listQuery.data?.total ?? 0) > query.page_size && (
            <Pagination
              simple
              current={query.page}
              pageSize={query.page_size}
              total={listQuery.data?.total ?? 0}
              onChange={(page) => setQuery((prev) => ({ ...prev, page }))}
              style={{ marginTop: 16, textAlign: 'center' }}
            />
          )}
        </div>
      ) : (
        <Table<LearnCourse>
          rowKey="id"
          columns={columns}
          dataSource={listQuery.data?.items ?? []}
          loading={listQuery.isLoading}
          scroll={{ x: 960 }} // 768–900px 宽度下横向滚动，不撑破容器（L1 验收 P3）
          pagination={{
            current: query.page,
            pageSize: query.page_size,
            total: listQuery.data?.total ?? 0,
            showSizeChanger: false,
            onChange: (page) => setQuery((prev) => ({ ...prev, page })),
          }}
        />
      )}
      {messageContext}
      {assignCourse !== null && (
        <AssignModal
          courseId={assignCourse.id}
          open
          onClose={() => setAssignCourse(null)}
          onDone={() => {
            void queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] })
          }}
        />
      )}
      {drawerCourse !== null && (
        <AssignmentDrawer
          courseId={drawerCourse.id}
          open
          onClose={() => setDrawerCourse(null)}
        />
      )}
    </div>
  )
}
