'use client'

import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { useHasPermission } from '@/hooks/hr'
import type { NotificationLog } from '@/types/hr'
import { deleteNotificationLog, deleteNotificationLogs, fetchNotificationLogs } from '@/actions/hr'
import { DeleteOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { useEffect, useReducer, useState } from 'react'
import { App, Button, Card, Popconfirm, Table, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'

const DELETE_HINT = '删除后列表不再显示，已发出的邮件不受影响。'

export default function NotificationsPage() {
  const { message } = App.useApp()
  // 删除与数据管理同口径：要有「管理系统设置」权限，没权限的人不显示勾选框和删除按钮
  const canDelete = useHasPermission('hr:settings:manage')
  const [logs, setLogs] = useState<NotificationLog[]>([])
  const [loading, setLoading] = useState(true)
  // 列表只取最近 100 条：删完要重新取一次，更早的记录才会补进来
  const [reloadSeq, bumpReload] = useReducer((n: number) => n + 1, 0)
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [deletingIds, setDeletingIds] = useState<string[]>([])
  const [batchDeleting, setBatchDeleting] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetchNotificationLogs({ page_size: 100 })
      .then(d => { if (!cancelled) setLogs(d.data || []) })
      .catch((err: unknown) => {
        if (!cancelled) setLogs([])
        message.error((err instanceof Error ? err.message : '') || '通知记录加载失败')
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
    // message 不进依赖数组（App.useApp 的 message 进 deps 会反复请求）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadSeq])

  // 删掉的行先从列表和勾选里摘掉，再重新取数
  const afterDeleted = (ids: string[]) => {
    const gone = new Set(ids)
    setLogs(prev => prev.filter(l => !gone.has(l.id)))
    setSelectedKeys(prev => prev.filter(k => !gone.has(k)))
    bumpReload()
  }
  const handleDelete = async (id: string) => {
    setDeletingIds(prev => [...prev, id])
    const res = await deleteNotificationLog(id)
    setDeletingIds(prev => prev.filter(k => k !== id))
    if (!res.ok) { message.error(res.error); return }
    message.success(res.message)
    afterDeleted([id])
  }
  const handleBatchDelete = async () => {
    setBatchDeleting(true)
    const res = await deleteNotificationLogs(selectedKeys)
    setBatchDeleting(false)
    if (!res.ok) { message.error(res.error); return }
    message.success(res.message)
    afterDeleted(selectedKeys)
  }

  const columns: ColumnsType<NotificationLog> = [
    { title: '时间', dataIndex: 'created_at', width: 170, render: (v: string | null) => (v ? dayjs(v).format('YYYY-MM-DD HH:mm') : '—') },
    { title: '员工', dataIndex: 'employee_name', width: 100 },
    { title: '收件邮箱', dataIndex: 'recipient', width: 200 },
    { title: '类型', dataIndex: 'email_type', width: 100, render: (v: string) => (v === 'offer' ? '录用通知' : v === 'departure_cert' ? '离职证明' : (v ?? '—')) },
    { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <Tag color={v === 'sent' ? 'green' : 'red'}>{v === 'sent' ? '已发送' : '未发送'}</Tag> },
    { title: '主题', dataIndex: 'subject', width: 220, ellipsis: true },
    { title: '失败原因', dataIndex: 'error_message', ellipsis: true },
  ]
  if (canDelete) {
    columns.push({
      title: '操作', key: 'actions', width: 80, fixed: 'right',
      render: (_, row) => (
        <Popconfirm
          title="确认删除这条通知记录？"
          description={DELETE_HINT}
          okText="删除"
          okButtonProps={{ danger: true }}
          onConfirm={() => { void handleDelete(row.id) }}
        >
          <Button type="link" danger size="small" loading={deletingIds.includes(row.id)}>
            删除
          </Button>
        </Popconfirm>
      ),
    })
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="通知记录"
        description="录用通知 / 离职证明邮件发送记录（含失败原因）"
        actions={
          <>
            {canDelete && (
              <Popconfirm
                title={`确认删除选中的 ${selectedKeys.length} 条通知记录？`}
                description={DELETE_HINT}
                okText="删除"
                okButtonProps={{ danger: true }}
                onConfirm={() => { void handleBatchDelete() }}
              >
                <Button
                  danger
                  icon={<DeleteOutlined />}
                  loading={batchDeleting}
                  disabled={!selectedKeys.length}
                >
                  删除选中{selectedKeys.length > 0 ? `（${selectedKeys.length}）` : ''}
                </Button>
              </Popconfirm>
            )}
            <Button aria-label="刷新通知记录" title="刷新" icon={<ReloadOutlined />} onClick={() => bumpReload()} />
            <PageGuideButton />
          </>
        }
      />
      <Card>
        <Table<NotificationLog>
          rowKey="id"
          loading={loading}
          dataSource={logs}
          pagination={{ pageSize: 20 }}
          scroll={{ x: 1100 }}
          rowSelection={canDelete ? {
            selectedRowKeys: selectedKeys,
            onChange: (keys) => setSelectedKeys(keys.map(String)),
            columnWidth: 44,
          } : undefined}
          columns={columns}
        />
      </Card>
    </div>
  )
}
