'use client'

import { Card, Table, Tag, Typography, theme } from 'antd'
import type { TableColumnsType } from 'antd'
import { MATERIAL_CONTAINER_STATUS_META } from '@/types/quality'
import type { MaterialSummaryItem } from '@/types/quality'

interface MaterialStockOverviewProps {
  summary: MaterialSummaryItem[]
  todayStats: { today_in: number; today_out: number }
  /** 列表当前按哪个物料代码过滤；再点一次该行取消过滤 */
  activeCode?: string
  onPick: (code: string | undefined) => void
}

type BarStatus = 'labeled' | 'in_warehouse' | 'qualified' | 'issued' | 'returned'
type BarPart = { key: BarStatus; field: BarStatus }

/** 构成条的段落顺序 = 容器状态流转顺序；已作废不计入构成 */
const BAR_PARTS: BarPart[] = [
  { key: 'labeled', field: 'labeled' },
  { key: 'in_warehouse', field: 'in_warehouse' },
  { key: 'qualified', field: 'qualified' },
  { key: 'issued', field: 'issued' },
  { key: 'returned', field: 'returned' },
]

interface PartColors {
  labeled: string
  in_warehouse: string
  qualified: string
  issued: string
  returned: string
}

const usePartColors = (): PartColors => {
  const { token } = theme.useToken()
  return { labeled: token.colorTextQuaternary, in_warehouse: token.colorWarning, qualified: token.colorSuccess, issued: token.colorInfo, returned: token.purple }
}

/** 一条按状态着色的库存构成条；全部为空时显示灰底。 */
function StockBar({ s, colors }: { s: MaterialSummaryItem; colors: PartColors }) {
  const { token } = theme.useToken()
  const total = BAR_PARTS.reduce((sum, p) => sum + s[p.field], 0)
  return (
    <div
      style={{ display: 'flex', height: 8, borderRadius: 4, overflow: 'hidden', background: token.colorFillSecondary }}
      title={BAR_PARTS.map((p) => `${MATERIAL_CONTAINER_STATUS_META[p.key].label} ${s[p.field]}`).join('，')}
    >
      {total > 0 && BAR_PARTS.map((p) => (s[p.field] > 0 ? (
        <div key={p.key} style={{ width: `${(s[p.field] / total) * 100}%`, background: colors[p.key] }} />
      ) : null))}
    </div>
  )
}

/** 表头带色点，和构成条、状态标签的颜色对应。 */
function DotTitle({ color, children }: { color: string; children: string }) {
  return (
    <span>
      <span style={{ display: 'inline-block', width: 6, height: 6, borderRadius: 3, background: color, marginRight: 6 }} />
      {children}
    </span>
  )
}

/** 库存概览：一行一个物料，点行即按该物料过滤下方列表。 */
export function MaterialStockOverview({ summary, todayStats, activeCode, onPick }: MaterialStockOverviewProps) {
  const colors = usePartColors()
  const columns: TableColumnsType<MaterialSummaryItem> = [
    {
      title: '物料', dataIndex: 'material_name', key: 'material', width: 260, ellipsis: true,
      render: (_: unknown, s) => (<>{s.material_name} <Typography.Text type="secondary">{s.material_code}</Typography.Text></>),
    },
    { title: '库存构成', key: 'bar', width: 180, render: (_: unknown, s) => <StockBar s={s} colors={colors} /> },
    {
      title: '可用（安全库存）', dataIndex: 'available', key: 'available', width: 140,
      render: (v: number, s) => (<><Typography.Text strong>{v}</Typography.Text><Typography.Text type="secondary">（{s.min_stock ?? '—'}）</Typography.Text></>),
    },
    { title: <DotTitle color={colors.in_warehouse}>在库待验</DotTitle>, dataIndex: 'in_warehouse', key: 'in_warehouse', width: 100, align: 'right' },
    { title: <DotTitle color={colors.qualified}>合格</DotTitle>, dataIndex: 'qualified', key: 'qualified', width: 90, align: 'right' },
    { title: <DotTitle color={colors.issued}>已领出</DotTitle>, dataIndex: 'issued', key: 'issued', width: 90, align: 'right' },
    {
      title: '提醒', key: 'alerts',
      render: (_: unknown, s) => (!s.below_stock && !s.expired && !s.near_expiry ? (
        <Typography.Text type="secondary">—</Typography.Text>
      ) : (
        <>
          {s.expired > 0 && <Tag variant="filled" color="red">过期 {s.expired}</Tag>}
          {s.near_expiry > 0 && <Tag variant="filled" color="orange">临效 {s.near_expiry}</Tag>}
          {s.below_stock && <Tag variant="filled" color="red">库存不足</Tag>}
        </>
      )),
    },
  ]

  return (
    <Card
      size="small"
      title="库存概览"
      extra={
        <Typography.Text type="secondary" style={{ fontSize: 13 }}>
          今日入库 <Typography.Text strong>{todayStats.today_in}</Typography.Text> 笔　今日出库 <Typography.Text strong>{todayStats.today_out}</Typography.Text> 笔
        </Typography.Text>
      }
      styles={{ header: { padding: '0 16px' }, body: { padding: 0 } }}
    >
      <Table<MaterialSummaryItem>
        rowKey={(s) => `${s.material_code}|${s.material_name}`}
        size="small"
        columns={columns}
        dataSource={summary}
        pagination={false}
        scroll={{ y: 232 }}
        rowClassName={(s) => (s.material_code === activeCode ? 'ant-table-row-selected' : '')}
        onRow={(s) => ({
          onClick: () => onPick(s.material_code === activeCode ? undefined : s.material_code),
          style: { cursor: 'pointer' },
        })}
      />
    </Card>
  )
}
