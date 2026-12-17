'use client'

import { App, Button, Popconfirm, Table, Tag, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { usePermission } from '@/hooks/usePermission'
import { resendSafetyExamInvite, safetyArchiveKey } from '@/lib/api/safety'
import { LEVEL_NAMES, type ExamSession, type LevelCode } from '@/types/safety'
import { fmtDateTime } from './shared'

/** 成绩标签：合格绿、不合格红 */
function ResultTag({ result }: { result: ExamSession['result'] }) {
  if (result === '合格') return <Tag color="success">合格</Tag>
  if (result === '不合格') return <Tag color="error">不合格</Tag>
  return <span style={{ color: 'var(--color-steel)' }}>—</span>
}

/**
 * 档案详情里的「考试记录」：每次尝试一行（发出、作答、成绩）；还没作答的场次可以
 * 手动重发一张邀请卡（同 token），有管理权限才显示按钮。
 */
export function ExamSessionTable({ archiveId, sessions }: { archiveId: string; sessions: ExamSession[] }) {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const queryClient = useQueryClient()
  const canManage = hasPermission('safety:archive:manage')

  const resend = useMutation({
    mutationFn: (levelCode: LevelCode) => resendSafetyExamInvite(archiveId, levelCode),
    onSuccess: () => {
      message.success('已重发考试邀请，稍后刷新看结果')
      return queryClient.invalidateQueries({ queryKey: safetyArchiveKey(archiveId) })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const columns: ColumnsType<ExamSession> = [
    {
      title: '级次',
      dataIndex: 'level_code',
      width: 90,
      render: (value: LevelCode) => LEVEL_NAMES[value] ?? value,
    },
    { title: '场次', dataIndex: 'session_no', width: 60, align: 'right' },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (value: ExamSession['status']) => {
        if (value === '已取分') return <Tag color="processing">已取分</Tag>
        if (value === '已作废')
          return (
            <Tooltip title="这场考试已作废（链接重开），以新场次为准；变更记录里可查原因">
              <Tag>已作废</Tag>
            </Tooltip>
          )
        return <Tag>待作答</Tag>
      },
    },
    { title: '邀请发出', dataIndex: 'invited_at', width: 140, render: (value: string | null) => fmtDateTime(value) },
    {
      title: '得分',
      dataIndex: 'score',
      width: 80,
      align: 'right',
      render: (value: string | number | null) => (value === null ? '—' : `${value} 分`),
    },
    { title: '结果', dataIndex: 'result', width: 90, render: (_value, row) => <ResultTag result={row.result} /> },
    { title: '合格线', dataIndex: 'pass_score', width: 70, align: 'right', render: (value: number) => `${value} 分` },
    { title: '答卷提交', dataIndex: 'submitted_at', width: 140, render: (value: string | null) => fmtDateTime(value) },
    { title: '取回时间', dataIndex: 'fetched_at', width: 140, render: (value: string | null) => fmtDateTime(value) },
  ]
  if (canManage) {
    columns.push({
      title: '操作',
      key: 'action',
      width: 90,
      render: (_value, row) =>
        row.status === '待作答' ? (
          <Popconfirm
            title="重发这张考试邀请？"
            description="同一次性链接再发一张给员工；原来那张仍然有效"
            okText="重发"
            cancelText="取消"
            onConfirm={() => resend.mutate(row.level_code)}
          >
            <Button
              type="link"
              size="small"
              loading={resend.isPending && resend.variables === row.level_code}
            >
              重发邀请
            </Button>
          </Popconfirm>
        ) : null,
    })
  }

  return (
    <Table<ExamSession>
      rowKey={(row) => `${row.level_code}-${row.session_no}`}
      size="small"
      pagination={false}
      columns={columns}
      dataSource={sessions}
      scroll={{ x: 1100 }}
      locale={{ emptyText: '还没有考试记录（该级启用考试后，培训完成即自动发起）' }}
    />
  )
}
