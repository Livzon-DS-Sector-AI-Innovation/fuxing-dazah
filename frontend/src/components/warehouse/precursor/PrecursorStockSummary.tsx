'use client'

import { Table } from 'antd'
import type { TableColumnsType } from 'antd'
import type { CSSProperties } from 'react'
import { EmptyGuide, SectionCard, TONE_HEX } from '@/components/warehouse/ui-kit'
import type { PrecursorReport, PrecursorStockItem } from '@/types/warehouse-precursor'

interface StockRow extends PrecursorStockItem {
  key: string
}

const numberStyle: CSSProperties = { fontVariantNumeric: 'tabular-nums' }

/** 月末结余：空值留白（当月没有出入库批次），负数标红 */
function StockValue({ value }: { value: string | null | undefined }) {
  if (value == null || value === '') return null
  const negative = value.trim().startsWith('-')
  return (
    <span style={{ ...numberStyle, ...(negative ? { color: TONE_HEX.danger, fontWeight: 600 } : {}) }}>
      {value}
    </span>
  )
}

/** 现存量汇总：行为物品、列为月份，值为按入库/出库流水算出的当月有出入库批次的月末结余之和 */
export function PrecursorStockSummary({ report }: { report: PrecursorReport }) {
  const months = report.stock_months
  const lastMonth = months[months.length - 1]
  // 最后一列 = 所选时间段的截止月，底色 + 加粗突出
  const highlight = { style: { background: 'var(--color-primary-bg)', fontWeight: 600 } }

  const columns: TableColumnsType<StockRow> = [
    { title: '物品', dataIndex: 'name', width: 150, fixed: 'left' },
    { title: '单位', dataIndex: 'unit', width: 64 },
    ...months.map((month) => ({
      title: month,
      key: month,
      align: 'right' as const,
      width: 92,
      render: (_value: unknown, row: StockRow) => <StockValue value={row.values[month]} />,
      onHeaderCell: () => (month === lastMonth ? highlight : {}),
      onCell: () => (month === lastMonth ? highlight : {}),
    })),
  ]
  const rows: StockRow[] = report.stock_items.map((item) => ({ ...item, key: `${item.name}|${item.unit}` }))

  return (
    <SectionCard
      title="现存量汇总（月末）"
      description={
        <>
          口径：按入库/出库流水计算，当月有出入库的批次在该月末的结存之和；空白 = 当月无出入库批次。
          {!report.is_whole_month && ' 所选时间段不是整月：最后一列是区间内的节余，不代表月末现存量。'}
        </>
      }
      bodyClassName="pt-2"
    >
      {rows.length === 0 ? (
        <EmptyGuide compact title="所选时间段内没有易制毒出入库批次" />
      ) : (
        <Table<StockRow>
          size="small"
          bordered
          pagination={false}
          rowKey="key"
          dataSource={rows}
          columns={columns}
          scroll={{ x: 'max-content' }}
        />
      )}
    </SectionCard>
  )
}
