'use client'

import { App, Button, Image, Popconfirm, Table, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { usePermission } from '@/hooks/usePermission'
import {
  resendSafetySignCard,
  safetyArchiveKey,
  safetySignatureImageUrl,
} from '@/lib/api/safety'
import { LEVEL_NAMES, type SignRecord } from '@/types/safety'
import { fmtDateTime } from './shared'

/** 签字点名称：级次＋角色面（上岗证点级次写「上岗证」） */
function pointLabel(row: SignRecord): string {
  const role =
    row.sign_role === 'educatee' ? '受教育人' : row.sign_role === 'educator' ? '教育人' : '部门经理'
  const level =
    row.level_code === 'work_cert' ? '上岗证' : (LEVEL_NAMES as Record<string, string>)[row.level_code] ?? row.level_code
  return `${level} · ${role}`
}

/** 状态标签：已取证绿、不一致红、待签蓝、待建行/已作废灰 */
function StatusTag({ status }: { status: SignRecord['status'] }) {
  if (status === '已取证') return <Tag color="success">已取证</Tag>
  if (status === '不一致') return <Tag color="error">不一致</Tag>
  if (status === '待签') return <Tag color="processing">待签</Tag>
  return <Tag>{status}</Tag>
}

/**
 * 档案详情里的「签字存证」：七个签字点每个一行（状态、应签人、签字时间、缩略图、
 * 退回次数、判定不确定标记）；待签/不一致的可以手动重发签字卡，有管理权限才显示按钮。
 */
export function SignatureTable({ archiveId, records }: { archiveId: string; records: SignRecord[] }) {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const queryClient = useQueryClient()
  const canManage = hasPermission('safety:archive:manage')

  const resend = useMutation({
    mutationFn: (signatureId: string) => resendSafetySignCard(archiveId, signatureId),
    onSuccess: () => {
      message.success('已重发签字卡，稍后刷新看结果')
      return queryClient.invalidateQueries({ queryKey: safetyArchiveKey(archiveId) })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const columns: ColumnsType<SignRecord> = [
    {
      title: '签字点',
      key: 'point',
      width: 150,
      render: (_value, row) => pointLabel(row),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (value: SignRecord['status'], row) => (
        <>
          <StatusTag status={value} />
          {row.uncertain && <Tag color="warning">判定不确定</Tag>}
          {row.status === '待签' && row.error && (
            <Tag color="error" title={row.error}>
              取证异常
            </Tag>
          )}
        </>
      ),
    },
    { title: '应签人', dataIndex: 'signee_name', width: 100, render: (value: string | null) => value ?? '—' },
    { title: '签字人', dataIndex: 'signer_name', width: 100, render: (value: string | null) => value ?? '—' },
    {
      title: '签字时间',
      dataIndex: 'signed_at',
      width: 140,
      render: (value: string | null) => fmtDateTime(value),
    },
    {
      title: '缩略图',
      key: 'thumb',
      width: 90,
      render: (_value, row) =>
        row.status === '已取证' ? (
          <Image
            src={safetySignatureImageUrl(archiveId, row.id)}
            alt={pointLabel(row)}
            width={64}
            height={36}
            style={{ objectFit: 'contain', background: '#fff', border: '1px solid var(--color-border)' }}
            preview={{ src: safetySignatureImageUrl(archiveId, row.id) }}
          />
        ) : (
          <span style={{ color: 'var(--color-steel)' }}>—</span>
        ),
    },
    {
      title: '退回',
      dataIndex: 'return_count',
      width: 70,
      align: 'right',
      render: (value: number, row) =>
        value > 0 ? (
          <span style={{ color: 'var(--color-warning)' }}>
            {value} 次{row.last_returned_at ? `（${fmtDateTime(row.last_returned_at)}）` : ''}
          </span>
        ) : (
          '—'
        ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 90,
      render: (_value, row) =>
        canManage && (row.status === '待签' || row.status === '不一致') ? (
          <Popconfirm
            title="重发这张签字卡？"
            description="收件人会再收到一张「去签字」的卡（深链相同）。"
            onConfirm={() => resend.mutate(row.id)}
          >
            <Button size="small" loading={resend.isPending && resend.variables === row.id}>
              重发
            </Button>
          </Popconfirm>
        ) : null,
    },
  ]

  if (!records.length) {
    return <p style={{ color: 'var(--color-steel)' }}>还没有签字点（本级考核环节结束后自动开出）</p>
  }
  return (
    <Table
      size="small"
      rowKey="id"
      columns={columns}
      dataSource={records}
      pagination={false}
    />
  )
}
