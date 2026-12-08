'use client'

import { App, Button, Popconfirm, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { usePermission } from '@/hooks/usePermission'
import { resendSafetyCard, safetyArchiveKey } from '@/lib/api/safety'
import type { CardDelivery, CardDeliveryStatus } from '@/types/safety'
import { AUDIENCE_NAMES, DeliveryPill, cardTitle, fmtDateTime } from './shared'

/** 这些状态下的卡才要人手动重发：发不出去的再试一次，发过的再发一张 */
const RESENDABLE: Record<CardDeliveryStatus, boolean> = {
  pending: false,
  sending: false,
  sent: true,
  unreachable: true,
  failed: true,
  lost: true,
  superseded: false,
}

function Recipient({ card }: { card: CardDelivery }) {
  const audience = AUDIENCE_NAMES[card.audience] ?? card.audience
  if (!card.recipient_feishu_user_id) {
    return <span style={{ color: 'var(--color-steel)' }}>{audience}（还没发出）</span>
  }
  return (
    <span>
      {audience} · {card.recipient_feishu_user_id}
    </span>
  )
}

/** 档案详情里的「卡片投递」：每张卡发给谁、发没发出去；有管理权限才能重发。 */
export function CardDeliveryTable({ archiveId, cards }: { archiveId: string; cards: CardDelivery[] }) {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const queryClient = useQueryClient()
  const canManage = hasPermission('safety:archive:manage')

  const resend = useMutation({
    mutationFn: (deliveryId: string) => resendSafetyCard(archiveId, deliveryId),
    onSuccess: () => {
      message.success('已安排重发，稍后刷新看结果')
      return queryClient.invalidateQueries({ queryKey: safetyArchiveKey(archiveId) })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const columns: ColumnsType<CardDelivery> = [
    { title: '卡片', key: 'card', width: 180, render: (_value, row) => cardTitle(row) },
    { title: '收件人', key: 'recipient', width: 220, render: (_value, row) => <Recipient card={row} /> },
    { title: '状态', key: 'status', width: 100, render: (_value, row) => <DeliveryPill card={row} /> },
    { title: '尝试', dataIndex: 'attempts', width: 60, align: 'right' },
    { title: '入队时间', dataIndex: 'created_at', width: 140, render: (value: string) => fmtDateTime(value) },
    { title: '发送时间', dataIndex: 'sent_at', width: 140, render: (value: string | null) => fmtDateTime(value) },
    { title: '下次尝试', dataIndex: 'next_attempt_at', width: 140, render: (value: string | null) => fmtDateTime(value) },
    {
      title: '出错信息',
      dataIndex: 'error',
      width: 240,
      ellipsis: true,
      render: (value: string | null) => value ?? '—',
    },
  ]
  if (canManage) {
    columns.push({
      title: '操作',
      key: 'action',
      width: 80,
      render: (_value, row) =>
        RESENDABLE[row.status] ? (
          <Popconfirm
            title="重发这张卡？"
            description={row.status === 'sent' ? '已经发过一次，会再发一张一模一样的' : '会马上再试一次'}
            okText="重发"
            cancelText="取消"
            onConfirm={() => resend.mutate(row.id)}
          >
            <Button type="link" size="small" loading={resend.isPending && resend.variables === row.id}>
              重发
            </Button>
          </Popconfirm>
        ) : null,
    })
  }

  return (
    <Table<CardDelivery>
      rowKey="id"
      size="small"
      pagination={false}
      columns={columns}
      dataSource={cards}
      scroll={{ x: 1300 }}
      locale={{ emptyText: '还没有排过卡' }}
    />
  )
}
