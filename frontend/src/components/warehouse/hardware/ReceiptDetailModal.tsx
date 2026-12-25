'use client'

import { useQuery } from '@tanstack/react-query'
import { Alert, Descriptions, Modal, Space, Table } from 'antd'
import type { TableColumnsType } from 'antd'
import dayjs from 'dayjs'

import { fetchHardwareReceiptClient } from '@/lib/api/warehouse/hardware'
import {
  HARDWARE_MANAGED_CLASS_LABEL,
  HARDWARE_RECEIPT_SOURCE_LABEL,
  HARDWARE_RECEIPT_STATUS_LABEL,
  type HardwareReceiptItemRecord,
  type HardwareReceiptRecord,
} from '@/types/warehouse-hardware'
import { StatusTag } from '@/components/warehouse'
import { RECEIPT_STATUS_TONE } from './constants'

/** 明细数量按原值展示（最多 3 位小数，不四舍五入成整数）——看详情要的就是准确数量。 */
function fmtExact(value: unknown, placeholder = '—'): string {
  if (value === null || value === undefined || value === '') return placeholder
  const n = Number(value)
  if (!Number.isFinite(n)) return String(value)
  return n.toLocaleString('zh-CN', { maximumFractionDigits: 3 })
}

function fmtTime(value: string | null | undefined): string {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'
}

/** 按单位汇总数量（不同计量单位不能相加，如「3 台 · 10 个」）。 */
function totalByUnit(items: HardwareReceiptItemRecord[]): string {
  const totals = new Map<string, number>()
  for (const item of items) {
    const unit = item.unit || '—'
    totals.set(unit, (totals.get(unit) ?? 0) + Number(item.quantity))
  }
  return [...totals.entries()].map(([unit, qty]) => `${fmtExact(qty)} ${unit}`).join(' · ')
}

const ITEM_COLUMNS: TableColumnsType<HardwareReceiptItemRecord> = [
  { title: '#', width: 44, render: (_: unknown, __: unknown, index: number) => index + 1 },
  {
    title: '品名',
    width: 200,
    ellipsis: true,
    render: (_: unknown, r) => (
      <Space direction="vertical" size={0}>
        <span>{r.material_name || r.name}</span>
        {r.material_code && (
          <span className="font-mono text-[12px] text-gray-400">{r.material_code}</span>
        )}
      </Space>
    ),
  },
  { title: '规格', dataIndex: 'spec', width: 150, ellipsis: true, render: (v) => v || '—' },
  { title: '单位', dataIndex: 'unit', width: 64, render: (v) => v || '—' },
  {
    title: '数量',
    dataIndex: 'quantity',
    width: 90,
    align: 'right',
    className: 'tabular-nums',
    render: (v: unknown) => fmtExact(v),
  },
  {
    title: '批次号',
    dataIndex: 'lot_no',
    width: 150,
    className: 'font-mono',
    render: (v) => v || '—',
  },
  {
    title: '批次剩余',
    dataIndex: 'remaining_quantity',
    width: 90,
    align: 'right',
    className: 'tabular-nums',
    render: (v) => (v == null ? '—' : fmtExact(v)),
  },
  {
    title: '匹配',
    width: 110,
    render: (_: unknown, r) => {
      if (!r.material_id) return <StatusTag tone="danger" label="未匹配" />
      if (r.match_score != null && Number(r.match_score) < 75) {
        return <StatusTag tone="warn" label={`低置信 ${Number(r.match_score).toFixed(0)}`} />
      }
      return <StatusTag tone="ok" label="已匹配" />
    },
  },
]

/**
 * 入库单详情（「入库」列表的「详情」按钮）：这张单具体入了什么物品、各多少。
 * 打开时按单号取最新（确认入账后批次号/批次剩余量以最新为准）；取不到先展示列表行数据。
 */
export function ReceiptDetailModal({
  receipt,
  onClose,
}: {
  receipt: HardwareReceiptRecord | null
  onClose: () => void
}) {
  const receiptId = receipt?.id ?? null
  const { data, isError } = useQuery({
    queryKey: ['warehouse', 'hardware', 'receipt', receiptId],
    queryFn: () => fetchHardwareReceiptClient(receiptId!),
    enabled: !!receiptId,
    staleTime: 30_000,
  })
  const current = data ?? receipt
  const items = current?.items ?? []

  return (
    <Modal
      title={current ? `入库单 ${current.receipt_no}` : '入库单详情'}
      open={!!receipt}
      onCancel={onClose}
      footer={null}
      width={900}
    >
      {current && (
        <div className="space-y-3">
          {isError && (
            <Alert type="warning" showIcon title="最新详情加载失败，当前展示的是列表数据" />
          )}
          <Descriptions size="small" column={3}>
            <Descriptions.Item label="来源">
              {HARDWARE_RECEIPT_SOURCE_LABEL[current.source] ?? current.source}
            </Descriptions.Item>
            <Descriptions.Item label="类别">
              {current.mode === 'direct'
                ? `${HARDWARE_MANAGED_CLASS_LABEL.direct}${current.target_dept ? ` · ${current.target_dept}` : ''}`
                : HARDWARE_MANAGED_CLASS_LABEL.stocked}
            </Descriptions.Item>
            <Descriptions.Item label="状态">
              <StatusTag
                tone={RECEIPT_STATUS_TONE[current.status] ?? 'default'}
                label={HARDWARE_RECEIPT_STATUS_LABEL[current.status] ?? current.status}
              />
            </Descriptions.Item>
            <Descriptions.Item label="供应商">{current.supplier_name || '—'}</Descriptions.Item>
            <Descriptions.Item label="送货单号">{current.delivery_note_no || '—'}</Descriptions.Item>
            <Descriptions.Item label="ERP 单号">{current.erp_doc_no || '—'}</Descriptions.Item>
            <Descriptions.Item label="到货时间">{fmtTime(current.arrived_at)}</Descriptions.Item>
            <Descriptions.Item label="创建时间">{fmtTime(current.created_at)}</Descriptions.Item>
            <Descriptions.Item label="入账时间">{fmtTime(current.accepted_at)}</Descriptions.Item>
            <Descriptions.Item label="备注" span={3}>
              {current.remark || '—'}
            </Descriptions.Item>
            {current.status === 'rejected' && (
              <Descriptions.Item label="拒收原因" span={3}>
                <span className="text-red-600">{current.rejected_reason || '—'}</span>
              </Descriptions.Item>
            )}
          </Descriptions>
          <Table
            size="small"
            rowKey="id"
            pagination={false}
            columns={ITEM_COLUMNS}
            dataSource={items}
            scroll={{ y: 360 }}
            locale={{ emptyText: '暂无明细' }}
          />
          <div className="text-[13px] text-gray-600">
            共 {items.length} 行{items.length ? ` · 入库合计 ${totalByUnit(items)}` : ''}
          </div>
        </div>
      )}
    </Modal>
  )
}
