'use client'

import { useQuery } from '@tanstack/react-query'
import { App, Button, DatePicker, Descriptions, Drawer, Space, Tag } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import {
  fetchLearnLedgerDetail,
  learnSnapshotImageUrl,
  recallLearnAssignment,
  resetLearnAssignment,
  resendLearnAssignmentCard,
  setLearnAssignmentDeadline,
} from '@/lib/api/safety-learn'
import { confirmResetFaceProfile } from './shared'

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

function fmt(value: string | null): string {
  if (!value) return '—'
  return value.slice(0, 19).replace('T', ' ')
}

interface Props {
  open: boolean
  assignmentId: string | null
  canManage: boolean
  onClose: () => void
  onChanged: () => void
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

  const doResetFace = () => {
    const record = detail.data
    if (!record) return
    confirmResetFaceProfile(modal, record.employee_name, record.employee_no, () => {
      message.success('已重置底照')
      onChanged()
      void detail.refetch()
    }, message.error)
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
            <Button size="small" onClick={() => runAction('重发任务卡', () => resendLearnAssignmentCard(record.id))}>
              重发卡
            </Button>
            <Button size="small" onClick={doDeadline}>
              改截止
            </Button>
            <Button size="small" danger onClick={() => runAction('重置任务', () => resetLearnAssignment(record.id))}>
              重置任务
            </Button>
            <Button size="small" danger onClick={() => runAction('撤回任务', () => recallLearnAssignment(record.id))}>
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
      {record === undefined ? (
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
              { key: 'status', label: '状态', children: record.status },
              { key: 'deadline', label: '截止', children: fmt(record.deadline_at) },
              { key: 'started', label: '开始学习', children: fmt(record.started_at) },
              { key: 'completed', label: '完成时间', children: fmt(record.completed_at) },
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
                    <span style={{ color: 'var(--color-steel)', marginRight: 8 }}>{fmt(event.created_at)}</span>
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
            <div style={{ fontWeight: 600, marginBottom: 6 }}>抓拍（有 manage 权限可查看大图）</div>
            {record.snapshots.length === 0 ? (
              <div style={{ color: 'var(--color-steel)', fontSize: 12 }}>还没有抓拍</div>
            ) : (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {record.snapshots.map((snap) => (
                  <div key={snap.id} style={{ fontSize: 12, textAlign: 'center' }}>
                    {snap.has_image ? (
                      // 有 manage 权限的人点击才加载图片接口；每次打开后端留痕。
                      // raw <img>：图片接口只认 cookie，next/image 代理带不了凭证
                      <a href={learnSnapshotImageUrl(snap.id)} target="_blank" rel="noreferrer">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img
                          src={learnSnapshotImageUrl(snap.id)}
                          alt={`抓拍 ${fmt(snap.created_at)}`}
                          style={{ width: 96, height: 96, objectFit: 'cover', borderRadius: 8, border: '1px solid #e5e3df' }}
                        />
                      </a>
                    ) : (
                      <div
                        style={{
                          width: 96,
                          height: 96,
                          borderRadius: 8,
                          border: '1px dashed #c8c4be',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          color: '#a4a097',
                        }}
                      >
                        无图
                      </div>
                    )}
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
