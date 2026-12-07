'use client'

import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import dayjs from 'dayjs'
import { useEffect, useState } from 'react'
import { App, Card, Table, Tag } from 'antd'

import { fetchNotificationLogs } from '@/actions/hr'

interface NotificationLogRow {
  id: string
  created_at: string | null
  employee_name: string | null
  recipient: string
  email_type: string
  subject: string
  status: string
  error_message: string | null
}

export default function NotificationsPage() {
  const { message } = App.useApp()
  const [logs, setLogs] = useState<NotificationLogRow[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    fetchNotificationLogs({ page_size: 100 })
      .then(d => { if (!cancelled) setLogs((d.data || []) as NotificationLogRow[]) })
      .catch((err: unknown) => {
        if (!cancelled) setLogs([])
        message.error((err instanceof Error ? err.message : '') || '通知记录加载失败')
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
    // message 不进依赖数组（App.useApp 的 message 进 deps 会反复请求）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return (
    <div className="space-y-4">
      <PageHeader title="通知记录" description="录用通知 / 离职证明邮件发送记录（含失败原因）" actions={<PageGuideButton />} />
      <Card>
        <Table rowKey="id" loading={loading} dataSource={logs} pagination={{ pageSize: 20 }}
          columns={[
            { title: '时间', dataIndex: 'created_at', width: 170, render: (v: string | null) => (v ? dayjs(v).format('YYYY-MM-DD HH:mm') : '—') },
            { title: '员工', dataIndex: 'employee_name', width: 100 },
            { title: '收件邮箱', dataIndex: 'recipient', width: 200 },
            { title: '类型', dataIndex: 'email_type', width: 100, render: (v: string) => (v === 'offer' ? '录用通知' : v === 'departure_cert' ? '离职证明' : (v ?? '—')) },
            { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <Tag color={v === 'sent' ? 'green' : 'red'}>{v === 'sent' ? '已发送' : '未发送'}</Tag> },
            { title: '主题', dataIndex: 'subject', width: 220, ellipsis: true },
            { title: '失败原因', dataIndex: 'error_message', ellipsis: true },
          ]} />
      </Card>
    </div>
  )
}
