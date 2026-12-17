'use client'

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, App, Button, DatePicker, Descriptions, Drawer, Input, Space, Tag } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import {
  fetchLearnLedgerDetail,
  learnSnapshotImageUrl,
  recallLearnAssignment,
  remindLearnAssignment,
  resetLearnAssignment,
  resetLearnFaceProfile,
  resolveLearnAssignmentAbnormal,
  resendLearnAssignmentCard,
  setLearnAssignmentDeadline,
} from '@/lib/api/safety-learn'
import { fmtDateTime } from '@/components/safety/shared'
import type { LedgerDetailSnapshot } from '@/types/safety'

const EVENT_LABELS: Record<string, string> = {
  session_started: '开始学习',
  session_ended: '离开',
  preempted: '被其它设备顶掉',
  challenge_issued: '发出点按验证',
  challenge_passed: '点按验证通过',
  challenge_timeout: '点按验证超时',
  abnormal_seek: '疑似快进',
  daily_cap_reached: '单日上限',
  lesson_completed: '小节完成',
  course_completed: '课程完成',
  assignment_recalled: '任务撤回',
  assignment_reset: '任务重置',
  face_issued: '发出人脸核验',
  face_passed: '人脸核验通过',
  face_failed: '人脸核验未通过',
  face_timeout: '人脸核验超时',
}

/** 状态中文（与台账列表同口径：异常/暂停优先显示） */
const STATUS_TEXT: Record<string, string> = {
  not_started: '未开始',
  in_progress: '进行中',
  completed: '已完成',
  paused: '已暂停',
  abnormal: '异常待处理',
}

/** 暂停/异常原因中文（后端存的是键） */
const REASON_TEXT: Record<string, string> = {
  face_failed: '人脸未通过',
  face_timeout: '人脸超时',
  challenge_timeout: '验证超时',
}

function reasonText(value: string | null): string {
  if (!value) return '—'
  return REASON_TEXT[value] ?? value
}

interface Props {
  open: boolean
  assignmentId: string | null
  canManage: boolean
  onClose: () => void
  onChanged: () => void
}

/** 抓拍缩略格：只有有 manage 权限的人能看到；点击才加载图片接口（每次打开后端留痕）。 */
function SnapshotThumb({ snap }: { snap: LedgerDetailSnapshot }) {
  const [revealed, setRevealed] = useState(false)
  const frame = {
    width: 96,
    height: 96,
    borderRadius: 8,
  } as const
  if (!snap.has_image) {
    return (
      <div
        style={{
          ...frame,
          border: '1px dashed #c8c4be',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: '#a4a097',
        }}
      >
        无图
      </div>
    )
  }
  if (!revealed) {
    return (
      <Button
        style={{ ...frame, display: 'flex', flexDirection: 'column', gap: 2, whiteSpace: 'normal' }}
        onClick={() => setRevealed(true)}
      >
        查看大图
        <span style={{ fontSize: 11, color: 'var(--color-steel)' }}>（会留查看痕迹）</span>
      </Button>
    )
  }
  // raw <img>：图片接口只认 cookie，next/image 代理带不了凭证
  return (
    <a href={learnSnapshotImageUrl(snap.id)} target="_blank" rel="noreferrer">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={learnSnapshotImageUrl(snap.id)}
        alt={`抓拍 ${fmtDateTime(snap.created_at)}`}
        style={{ ...frame, objectFit: 'cover', border: '1px solid #e5e3df' }}
      />
    </a>
  )
}

/** 记录详情抽屉（模拟图⑧的「记录」）：任务信息、每节进度、事件时间线、验证与抓拍。 */
export function LedgerDetailDrawer({ open, assignmentId, canManage, onClose, onChanged }: Props) {
  const { message, modal } = App.useApp()
  const detail = useQuery({
    queryKey: ['learn', 'ledger-detail', assignmentId],
    queryFn: () => fetchLearnLedgerDetail(assignmentId ?? ''),
    enabled: open && assignmentId !== null,
  })

  const runAction = (label: string, action: () => Promise<unknown>) => {
    action()
      .then(() => {
        message.success(`${label}成功`)
        onChanged()
        void detail.refetch()
      })
      .catch((error: Error) => message.error(error.message))
  }

  const doDeadline = () => {
    const record = detail.data
    if (!record) return
    let value: Dayjs | null = record.deadline_at ? dayjs(record.deadline_at) : null
    modal.confirm({
      title: '改截止时间',
      content: (
        <div>
          <div style={{ marginBottom: 8 }}>留空＝不设限：</div>
          <DatePicker
            showTime
            defaultValue={record.deadline_at ? dayjs(record.deadline_at) : undefined}
            onChange={(next) => {
              value = next
            }}
          />
        </div>
      ),
      onOk: () =>
        setLearnAssignmentDeadline(record.id, value !== null ? value.toISOString() : null)
          .then(() => {
            message.success('已改截止时间')
            onChanged()
            void detail.refetch()
          })
          .catch((error: Error) => {
            message.error(error.message)
            throw error
          }),
    })
  }

  const doResetAssignment = () => {
    const record = detail.data
    if (!record) return
    modal.confirm({
      title: '重置这个学习任务？',
      content: `重置后 ${record.employee_name} 的《${record.course_title}》进度清零、回到未开始，要重新学一遍（学习记录保留）。`,
      okText: '重置',
      okButtonProps: { danger: true },
      onOk: () =>
        resetLearnAssignment(record.id)
          .then(() => {
            message.success('已重置任务')
            onChanged()
            void detail.refetch()
          })
          .catch((error: Error) => {
            message.error(error.message)
            throw error
          }),
    })
  }

  const doRecallAssignment = () => {
    const record = detail.data
    if (!record) return
    modal.confirm({
      title: '撤回这个学习任务？',
      content: `撤回后《${record.course_title}》任务作废：进行中的学习立即结束，不再出现在台账，且不可恢复（学习记录保留在工人端与档案）。`,
      okText: '撤回',
      okButtonProps: { danger: true },
      onOk: () =>
        recallLearnAssignment(record.id)
          .then(() => {
            message.success('已撤回任务')
            onChanged()
            onClose()
          })
          .catch((error: Error) => {
            message.error(error.message)
            throw error
          }),
    })
  }

  const doResetFace = () => {
    const record = detail.data
    if (!record) return
    let reason = ''
    modal.confirm({
      title: `重置 ${record.employee_name} 的底照`,
      content: (
        <div>
          <div style={{ marginBottom: 8 }}>重置后这个人可以重新注册底照。必须填写原因（留痕）：</div>
          <Input.TextArea rows={2} onChange={(event) => { reason = event.target.value }} />
        </div>
      ),
      okButtonProps: { danger: true },
      onOk: () => {
        if (!reason.trim()) {
          message.error('请填写重置原因')
          return Promise.reject(new Error('重置原因为空'))
        }
        return resetLearnFaceProfile(record.employee_no, reason.trim())
          .then(() => {
            message.success('已重置底照')
            onChanged()
            void detail.refetch()
          })
          .catch((error: Error) => {
            message.error(error.message)
            throw error
          })
      },
    })
  }

  const record = detail.data
  const verification = record?.verification ?? {}
  return (
    <Drawer
      title="学习记录详情"
      open={open}
      onClose={onClose}
      width={isNarrow() ? '100%' : 640}
      footer={
        canManage && record ? (
          <Space size={8} wrap>
            {/* 已完成的任务后端不再重发卡（409），入口一并对齐 */}
            {(record.status === 'not_started' || record.status === 'in_progress') && (
              <Button size="small" onClick={() => runAction('重发任务卡', () => resendLearnAssignmentCard(record.id))}>
                重发卡
              </Button>
            )}
            <Button size="small" onClick={doDeadline}>
              改截止
            </Button>
            {record.status === 'abnormal' && (
              <Button
                size="small"
                type="primary"
                onClick={() => runAction('处理异常', () => resolveLearnAssignmentAbnormal(record.id))}
              >
                处理异常
              </Button>
            )}
            {(record.status === 'not_started' || record.status === 'in_progress') && (
              <Button size="small" onClick={() => runAction('催办', () => remindLearnAssignment(record.id))}>
                催办
              </Button>
            )}
            <Button size="small" danger onClick={doResetAssignment}>
              重置任务
            </Button>
            <Button size="small" danger onClick={doRecallAssignment}>
              撤回任务
            </Button>
            {(verification.face_issued ?? 0) > 0 && (
              <Button size="small" danger onClick={doResetFace}>
                重置底照
              </Button>
            )}
          </Space>
        ) : null
      }
    >
      {detail.isError ? (
        <div style={{ padding: 24 }}>
          <Alert
            type="error"
            showIcon
            title={`加载失败：${(detail.error as Error).message}`}
            action={
              <Button size="small" onClick={() => void detail.refetch()}>
                重试
              </Button>
            }
          />
        </div>
      ) : record === undefined ? (
        <div style={{ textAlign: 'center', padding: 48, color: 'var(--color-steel)' }}>加载中…</div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <Descriptions
            size="small"
            column={2}
            items={[
              { key: 'name', label: '姓名', children: record.employee_name },
              { key: 'no', label: '工号', children: record.employee_no },
              { key: 'course', label: '课程', children: record.course_title, span: 2 },
              {
                key: 'status',
                label: '状态',
                children: (
                  <Tag
                    color={
                      record.status === 'abnormal'
                        ? 'error'
                        : record.status === 'paused'
                          ? 'warning'
                          : record.status === 'completed'
                            ? 'success'
                            : record.status === 'in_progress'
                              ? 'processing'
                              : 'default'
                    }
                  >
                    {STATUS_TEXT[record.status] ?? record.status}
                  </Tag>
                ),
              },
              { key: 'deadline', label: '截止', children: fmtDateTime(record.deadline_at) },
              { key: 'started', label: '开始学习', children: fmtDateTime(record.started_at) },
              { key: 'completed', label: '完成时间', children: fmtDateTime(record.completed_at) },
              ...(record.paused_reason
                ? [{ key: 'pause_reason', label: '暂停原因', children: reasonText(record.paused_reason) }]
                : []),
              ...(record.abnormal_reason
                ? [{ key: 'abnormal_reason', label: '异常原因', children: reasonText(record.abnormal_reason) }]
                : []),
              ...(record.resolved_at
                ? [{ key: 'resolved_at', label: '异常处理时间', children: fmtDateTime(record.resolved_at) }]
                : []),
              {
                key: 'face',
                label: '人脸核验',
                children: `${verification.face_passed ?? 0} / ${verification.face_issued ?? 0} 通过（未通过 ${(verification.face_failed ?? 0)} 次）`,
              },
              {
                key: 'tap',
                label: '点按验证',
                children: `通过 ${verification.tap_passed ?? 0} / 发出 ${verification.tap_issued ?? 0} / 超时 ${verification.tap_timeout ?? 0}`,
              },
            ]}
          />
          <div>
            <div style={{ fontWeight: 600, marginBottom: 6 }}>每节进度</div>
            {record.lessons.map((lesson) => (
              <div
                key={lesson.lesson_id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  padding: '6px 0',
                  borderBottom: '1px solid #f0eeec',
                  fontSize: 13,
                }}
              >
                <span>
                  {lesson.position}. {lesson.title}（{lesson.lesson_type === 'doc' ? '教材' : '视频'}）
                </span>
                <span>
                  {lesson.completed ? (
                    <Tag color="green">本节已学完</Tag>
                  ) : (
                    <Tag color="orange">未学完</Tag>
                  )}
                  <span style={{ color: 'var(--color-steel)' }}>
                    {Math.max(1, Math.round(lesson.studied_seconds / 60))} 分钟
                  </span>
                </span>
              </div>
            ))}
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 6 }}>学习时间线</div>
            <div style={{ maxHeight: 260, overflowY: 'auto', fontSize: 12 }}>
              {record.events.length === 0 ? (
                <div style={{ color: 'var(--color-steel)' }}>还没有学习事件</div>
              ) : (
                record.events.map((event, index) => (
                  <div key={`${event.created_at}-${index}`} style={{ padding: '4px 0', borderBottom: '1px solid #f0eeec' }}>
                    <span style={{ color: 'var(--color-steel)', marginRight: 8 }}>{fmtDateTime(event.created_at)}</span>
                    {EVENT_LABELS[event.event_type] ?? event.event_type}
                    {event.detail ? (
                      <span style={{ color: 'var(--color-steel)' }}> · {event.detail.slice(0, 80)}</span>
                    ) : null}
                  </div>
                ))
              )}
            </div>
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 6 }}>抓拍{canManage ? '' : '（仅有管理权限的人可查看）'}</div>
            {!canManage ? (
              <div style={{ color: 'var(--color-steel)', fontSize: 12 }}>抓拍图片需要管理权限，且每次查看都会留痕</div>
            ) : record.snapshots.length === 0 ? (
              <div style={{ color: 'var(--color-steel)', fontSize: 12 }}>还没有抓拍</div>
            ) : (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {record.snapshots.map((snap) => (
                  <div key={snap.id} style={{ fontSize: 12, textAlign: 'center' }}>
                    <SnapshotThumb snap={snap} />
                    <div style={{ color: 'var(--color-steel)' }}>
                      {snap.kind === 'enroll' ? '注册' : '核验'}
                      {snap.score != null ? ` ${snap.score.toFixed(0)}分` : ''}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </Drawer>
  )
}

function isNarrow(): boolean {
  return typeof window !== 'undefined' && window.innerWidth < 768
}
