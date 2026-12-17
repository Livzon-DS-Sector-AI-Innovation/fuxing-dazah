'use client'


import { DatePicker, Drawer, Grid, Input, Modal, Select, Spin, Table, Tag, message } from 'antd'
import { useEffect, useState } from 'react'
import { apiGet } from '@/lib/http-client'
import dayjs, { Dayjs } from 'dayjs'
import {
  AdminAssignment,
  assignLearnCourse,
  fetchLearnAssignments,
  recallLearnAssignment,
  resendLearnAssignmentCard,
  resetLearnAssignment,
  setLearnAssignmentDeadline,
  AssignResult,
} from '@/lib/api/safety-learn'

const ASSIGNMENT_STATUS_LABELS: Record<string, { label: string; color: string }> = {
  not_started: { label: '待开始', color: 'default' },
  in_progress: { label: '进行中', color: 'gold' },
  completed: { label: '已完成', color: 'green' },
  recalled: { label: '已撤回', color: 'red' },
}

const CARD_STATUS_LABELS: Record<string, string> = {
  pending: '待发送',
  sending: '发送中',
  sent: '已发送',
  unreachable: '触达失败',
  failed: '发送失败',
  lost: '丢失',
}

function CardStatusTag({ status }: { status: string | null }) {
  if (status === null) return <Tag>未发卡</Tag>
  return <Tag color={status === 'sent' ? 'green' : status === 'pending' ? 'default' : 'red'}>
    {CARD_STATUS_LABELS[status] ?? status}
  </Tag>
}

/** 指派弹窗：按工号/按部门＋截止时间；提交后展示结果（跳过谁、谁没有平台账号）。 */
export function AssignModal({
  courseId,
  open,
  onClose,
  onDone,
}: {
  courseId: string
  open: boolean
  onClose: () => void
  onDone: () => void
}) {
  const [employeeNos, setEmployeeNos] = useState<string[]>([])
  const [departments, setDepartments] = useState<string[]>([])
  const [deadline, setDeadline] = useState<Dayjs | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [departmentOptions, setDepartmentOptions] = useState<{ value: string; label: string }[]>([])
  const [departmentsLoading, setDepartmentsLoading] = useState(open)

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    apiGet<{ data?: { name: string }[] }>('/api/v1/hr/departments', { signal: controller.signal })
      .then((res) => {
        setDepartmentOptions((res.data ?? []).map((dept) => ({ value: dept.name, label: dept.name })))
        setDepartmentsLoading(false)
      })
      .catch(() => {
        if (!controller.signal.aborted) setDepartmentsLoading(false)
      })
    return () => controller.abort()
  }, [open])
  const [result, setResult] = useState<AssignResult | null>(null)

  async function submit() {
    setSubmitting(true)
    try {
      const outcome = await assignLearnCourse(courseId, {
        employee_nos: employeeNos,
        departments,
        deadline_at: deadline !== null ? deadline.toISOString() : null,
      })
      setResult(outcome)
      onDone()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      title="指派学习"
      open={open}
      onCancel={() => {
        setResult(null)
        onClose()
      }}
      onOk={() => void submit()}
      okText="指派"
      okButtonProps={{ loading: submitting }}
      width={520}
      style={{ maxWidth: 'calc(100vw - 24px)' }} // 手机上不横向溢出（L2 验收 P2-6）
      destroyOnHidden
    >
      {result === null ? (
        <>
          <div style={{ marginBottom: 12 }}>
            <div style={{ marginBottom: 4 }}>按部门（可多选，与工号取并集）</div>
            <Select
              mode="multiple"
              style={{ width: '100%' }}
              placeholder="选择部门"
              value={departments}
              onChange={setDepartments}
              options={departmentOptions}
              loading={departmentsLoading}
            />
          </div>
          <div style={{ marginBottom: 12 }}>
            <div style={{ marginBottom: 4 }}>按工号（逗号或空格分隔，可空）</div>
            <Input.TextArea
              rows={2}
              placeholder="如：L2T-0001, L2T-0002"
              onChange={(event) =>
                setEmployeeNos(
                  event.target.value
                    .split(/[,，\s]+/)
                    .map((item) => item.trim())
                    .filter(Boolean),
                )
              }
            />
          </div>
          <div>
            <div style={{ marginBottom: 4 }}>截止时间（缺省按设置天数）</div>
            <DatePicker
              style={{ width: '100%' }}
              value={deadline}
              onChange={setDeadline}
              showTime={{ defaultValue: dayjs('18:00', 'HH:mm') }}
            />
          </div>
        </>
      ) : (
        <div>
          <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 8 }}>指派结果</div>
          <div>新建 {result.created} 个任务</div>
          {result.skipped.length > 0 && (
            <div style={{ marginTop: 8 }}>
              跳过：
              {result.skipped.map((item) => (
                <Tag key={item.employee_no}>
                  {item.employee_no}（{item.reason}）
                </Tag>
              ))}
            </div>
          )}
          {result.no_account.length > 0 && (
            <div style={{ marginTop: 8, color: '#e03131' }}>
              没有平台账号（任务已建、卡发不出）：
              {result.no_account.map((no) => (
                <Tag key={no} color="red">
                  {no}
                </Tag>
              ))}
            </div>
          )}
          {result.unknown_targets !== undefined && result.unknown_targets.length > 0 && (
            <div style={{ marginTop: 8, color: '#e03131' }}>
              在职名单里找不到 {result.unknown_targets.length} 个（没建任务，请核对工号/部门名）：
              {result.unknown_targets.slice(0, 5).map((item, index) => (
                <Tag key={item.employee_no ?? item.department ?? index} color="red">
                  {item.employee_no ?? item.department}（{item.reason}）
                </Tag>
              ))}
              {result.unknown_targets.length > 5 && (
                <span>等 {result.unknown_targets.length - 5} 个</span>
              )}
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}

/** 已指派抽屉：按人列状态/时长/截止/发卡状态；撤回、重置、重发卡、改截止。 */
export function AssignmentDrawer({
  courseId,
  open,
  onClose,
}: {
  courseId: string
  open: boolean
  onClose: () => void
}) {
  const queryClient = useQueryClientSafe()
  const screens = Grid.useBreakpoint()
  const isMobile = !screens.md
  const [deadlineEdit, setDeadlineEdit] = useState<{ id: string; value: Dayjs | null } | null>(null)
  const listQuery = useAssignmentList(courseId, open, queryClient)

  const columns = [
    { title: '工号', dataIndex: 'employee_no', width: 110 },
    { title: '姓名', dataIndex: 'employee_name', width: 90 },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (status: string) => (
        <Tag color={ASSIGNMENT_STATUS_LABELS[status]?.color ?? 'default'}>
          {ASSIGNMENT_STATUS_LABELS[status]?.label ?? status}
        </Tag>
      ),
    },
    {
      title: '已学',
      dataIndex: 'studied_seconds',
      width: 90,
      render: (seconds: number) => `${Math.round(seconds / 60)} 分钟`,
    },
    {
      title: '截止',
      dataIndex: 'deadline_at',
      width: 110,
      render: (value: string | null, record: AdminAssignment) =>
        deadlineEdit?.id === record.id ? (
          <DatePicker
            size="small"
            value={deadlineEdit.value}
            showTime
            onOk={() => {
              void setLearnAssignmentDeadline(record.id, deadlineEdit.value !== null ? deadlineEdit.value.toISOString() : null)
                .then(() => message.success('截止时间已更新'))
                .catch((error: Error) => message.error(error.message))
              setDeadlineEdit(null)
              queryClient()
            }}
            onChange={(value) => setDeadlineEdit({ id: record.id, value })}
          />
        ) : (
          <span
            style={{ cursor: 'pointer', textDecoration: 'underline dotted' }}
            onClick={() => setDeadlineEdit({ id: record.id, value: value !== null ? dayjs(value) : null })}
          >
            {value !== null ? dayjs(value).format('MM-DD HH:mm') : '不限期'}
          </span>
        ),
    },
    {
      title: '发卡',
      dataIndex: 'card_status',
      width: 90,
      render: (status: string | null, record: AdminAssignment) => (
        <span style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
          <CardStatusTag status={status} />
          <a
            onClick={() =>
              void resendLearnAssignmentCard(record.id)
                .then(() => message.success('已重发任务卡'))
                .catch((error: Error) => message.error(error.message))
                .finally(queryClient)
            }
          >
            重发
          </a>
        </span>
      ),
    },
    {
      title: '操作',
      width: 130,
      render: (_: unknown, record: AdminAssignment) => (
        <span style={{ display: 'inline-flex', gap: 8 }}>
          {record.status !== 'recalled' && record.status !== 'completed' && (
            <a
              onClick={() =>
                void Modal.confirm({
                  title: '撤回这个任务？',
                  content: '任务作废，进行中的会话结束；学习记录保留。',
                  onOk: () =>
                    recallLearnAssignment(record.id)
                      .then(() => message.success('已撤回'))
                      .catch((error: Error) => message.error(error.message))
                      .finally(queryClient),
                })
              }
            >
              撤回
            </a>
          )}
          {record.status === 'in_progress' && (
            <a
              onClick={() =>
                void Modal.confirm({
                  title: '重置这个任务？',
                  content: '进度清零、状态回未开始；旧的学习记录保留。',
                  onOk: () =>
                    resetLearnAssignment(record.id)
                      .then(() => message.success('已重置'))
                      .catch((error: Error) => message.error(error.message))
                      .finally(queryClient),
                })
              }
            >
              重置
            </a>
          )}
        </span>
      ),
    },
  ]

  return (
    // 手机全屏（375px 不横向溢出，L2 验收 P2-6）；桌面保持 720
    <Drawer title="已指派" open={open} onClose={onClose} width={isMobile ? '100%' : 720}>
      {listQuery.isLoading && <Spin style={{ display: 'block', margin: '40px auto' }} />}
      <Table
        size="small"
        rowKey="id"
        columns={columns}
        dataSource={listQuery.data ?? []}
        pagination={{ pageSize: 20, showSizeChanger: false }}
        scroll={{ x: 640 }}
      />
    </Drawer>
  )
}

// ── 小工具：React Query 在抽屉内的轻封装（避免本文件引入过多样板）──

import { useQuery, useQueryClient } from '@tanstack/react-query'

export function useAssignmentList(courseId: string, open: boolean, invalidate: () => void) {
  const query = useQuery({
    queryKey: ['safety', 'learn', 'assignments', courseId],
    queryFn: () => fetchLearnAssignments({ course_id: courseId, page_size: 200 }),
    enabled: open,
  })
  return { data: query.data?.items, isLoading: query.isLoading, invalidate }
}

function useQueryClientSafe() {
  const queryClient = useQueryClient()
  return () => {
    void queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'assignments'] })
    void queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] })
  }
}
