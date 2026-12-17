'use client'

import { Table } from 'antd'
import type { TableColumnsType } from 'antd'
import type { CSSProperties, ReactNode } from 'react'
import { StatusTag, TONE_HEX } from '@/components/warehouse/ui-kit'
import { PRECURSOR_SHEETS } from '@/types/warehouse-precursor'
import type {
  PrecursorBalanceGroup,
  PrecursorBalanceLine,
  PrecursorInboundRow,
  PrecursorOutboundRow,
  PrecursorReport,
  PrecursorSignoff,
} from '@/types/warehouse-precursor'

/** 明细行没有独立记录 id，展示时用记录内容拼 key（见 withKeys） */
type InboundTableRow = PrecursorInboundRow & { key: string }
type OutboundTableRow = PrecursorOutboundRow & { key: string }

const SLASH = '/'
const numberStyle: CSSProperties = { fontVariantNumeric: 'tabular-nums' }
/** 签名列宽：放得下「两人签名」的名单 */
const SIGN_WIDTH = 132

/** 数量：负数标红（结存为负需要人工核对） */
function Qty({ value, fallback = '' }: { value: string | null | undefined; fallback?: string }) {
  if (value == null || value === '') return <>{fallback}</>
  const negative = value.trim().startsWith('-')
  return (
    <span style={{ ...numberStyle, ...(negative ? { color: TONE_HEX.danger, fontWeight: 600 } : {}) }}>
      {value}
    </span>
  )
}

/** 空值显示「/」，与手工表一致 */
function textOr(value: string | null | undefined, fallback: string = SLASH): string {
  return value && value.trim() ? value : fallback
}

/** 仓管员签名列表头（与手工 Excel 一致；入库表 / 出库表上这一列留空供打印后手签） */
const SIGN_COLUMNS = {
  keeper: (
    <>
      仓管员签名
      <br />
      （两人签名）
    </>
  ),
} as const

/** 签名：飞书「月度平衡表」里这处签名旁「人员」列选的人（每人一行） */
function SignCell({ sign, fallback = '' }: { sign: PrecursorSignoff; fallback?: string }) {
  if (sign.names.length === 0) return <>{fallback}</>
  return (
    <div className="py-1">
      {sign.names.map((name) => (
        <div key={name}>{name}</div>
      ))}
    </div>
  )
}

/** 报表纸：居中大标题 + 右上角日期 + 表格，版式对应手工 Excel */
function SheetPaper({ title, dateText, children }: { title: string; dateText: string; children: ReactNode }) {
  return (
    <section
      className="rounded-xl border border-[var(--color-hairline)] bg-white px-5 py-5"
      style={{ boxShadow: '0 1px 2px rgba(16,24,40,0.04)' }}
    >
      <h2
        className="mb-1 text-center text-[18px] font-bold leading-7 text-[var(--color-charcoal)]"
        style={{ fontFamily: 'SimSun, "宋体", "Songti SC", serif' }}
      >
        {title}
      </h2>
      <div className="mb-3 text-right text-[13px] leading-5 text-[var(--color-steel)]">{dateText}</div>
      {children}
    </section>
  )
}

const inboundColumns: TableColumnsType<InboundTableRow> = [
  { title: '备案证号', dataIndex: 'cert_display', width: 180 },
  { title: '品名', dataIndex: 'name', width: 130 },
  { title: '数量', dataIndex: 'qty', width: 100, align: 'right', render: (value: string) => <Qty value={value} /> },
  { title: '单位', dataIndex: 'unit', width: 70 },
  { title: '时间', dataIndex: 'date', width: 120 },
  { title: '购货单据号', dataIndex: 'doc_no', width: 160, render: (value: string) => textOr(value) },
  { title: '供货商', dataIndex: 'supplier', render: (value: string) => textOr(value) },
  { title: SIGN_COLUMNS.keeper, key: 'keeper-sign', width: 150, render: () => '' },
]

const outboundColumns: TableColumnsType<OutboundTableRow> = [
  { title: '备案证号', dataIndex: 'cert_display', width: 180 },
  { title: '品名', dataIndex: 'name', width: 130 },
  { title: '数量', dataIndex: 'qty', width: 100, align: 'right', render: (value: string) => <Qty value={value} /> },
  { title: '单位', dataIndex: 'unit', width: 70 },
  { title: '时间', dataIndex: 'date', width: 120 },
  { title: '购货单据号', dataIndex: 'doc_no', width: 160, render: (value: string) => textOr(value) },
  { title: '领料部门', dataIndex: 'dept', width: 130, render: (value: string) => textOr(value) },
  { title: SIGN_COLUMNS.keeper, key: 'keeper-sign', width: 150, render: () => '' },
  {
    title: (
      <>
        使用单位
        <br />
        签名
      </>
    ),
    key: 'user-sign',
    width: 130,
    render: () => '',
  },
]

/** 平衡表的一行 = 某批次组的第 rowIndex 条出库行；rowIndex 为 0 的行承载纵向合并的单元格 */
interface BalanceRow {
  key: string
  group: PrecursorBalanceGroup
  line: PrecursorBalanceLine
  rowIndex: number
  groupSize: number
  /** 证号下方的小字（批号，跨月时带月份） */
  note: string
}

function flattenGroups(groups: PrecursorBalanceGroup[], showMonth: boolean): BalanceRow[] {
  return groups.flatMap((group, groupIndex) =>
    group.lines.map((line, rowIndex) => ({
      key: `${groupIndex}-${group.cert}-${group.batch}-${rowIndex}`,
      group,
      line,
      rowIndex,
      groupSize: group.lines.length,
      note: groupNote(group, showMonth),
    })),
  )
}

/** 批次组内纵向合并；只在组首行渲染，其余行 rowSpan=0 */
function mergeCell(row: BalanceRow): { rowSpan: number } {
  return { rowSpan: row.rowIndex === 0 ? row.groupSize : 0 }
}

/** 证号下方的小字：批号；时间段跨多个月份时带上所属月份 */
function groupNote(group: PrecursorBalanceGroup, showMonth: boolean): string {
  return [showMonth ? group.month : '', group.batch ? `批号 ${group.batch}` : '']
    .filter(Boolean)
    .join(' · ')
}

/** 有入库的批次：购买入库五列整组合并；沿用上月结存的批次：每行显示「/」 */
function mergeInboundCell(row: BalanceRow): { rowSpan?: number } {
  return row.group.has_inbound ? mergeCell(row) : {}
}

/** 出库时间：同一天显示单日，多天分两行显示起止（导出件里是单行的「起-止」） */
function OutboundDate({ line }: { line: PrecursorBalanceLine }) {
  if (line.qty == null || !line.date_from) return <>{SLASH}</>
  if (!line.date_to || line.date_from === line.date_to) return <>{line.date_from}</>
  return (
    <div className="leading-5">
      <div>{line.date_from}</div>
      <div className="text-[12px] text-[var(--color-steel)]">~ {line.date_to}</div>
    </div>
  )
}

const balanceColumns: TableColumnsType<BalanceRow> = [
  {
    title: '备案证号',
    key: 'cert',
    width: 170,
    onCell: mergeCell,
    render: (_, row) => (
      <div className="py-1">
        <div className="font-medium">{row.group.cert_display}</div>
        {row.note && (
          <div className="text-[12px] leading-5 text-[var(--color-steel)]">{row.note}</div>
        )}
        {row.group.negative && (
          <div className="mt-1">
            <StatusTag tone="danger" label="结存为负" />
          </div>
        )}
      </div>
    ),
  },
  {
    title: (
      <>
        上月
        <br />
        转存
      </>
    ),
    key: 'opening',
    width: 80,
    align: 'right',
    onCell: mergeCell,
    render: (_, row) => <Qty value={row.group.opening} fallback={SLASH} />,
  },
  {
    title: '购买入库量',
    children: [
      {
        title: '品名',
        key: 'in-name',
        width: 110,
        onCell: mergeInboundCell,
        render: (_, row) => (row.group.has_inbound ? row.group.display_name : SLASH),
      },
      {
        title: '数量',
        key: 'in-qty',
        width: 80,
        align: 'right',
        onCell: mergeInboundCell,
        render: (_, row) => <Qty value={row.group.inbound_qty} fallback={SLASH} />,
      },
      {
        title: '单位',
        key: 'in-unit',
        width: 50,
        onCell: mergeInboundCell,
        render: (_, row) => (row.group.has_inbound ? row.group.unit : SLASH),
      },
      {
        title: SIGN_COLUMNS.keeper,
        key: 'in-sign',
        width: SIGN_WIDTH,
        onCell: mergeInboundCell,
        // 沿用上月结存的批次本期没有入库：同其余入库列一样显示「/」（导出件也是「/」）
        render: (_, row) => (row.group.has_inbound ? <SignCell sign={row.group.keeper_sign} /> : SLASH),
      },
      {
        title: (
          <>
            入库
            <br />
            时间
          </>
        ),
        key: 'in-date',
        width: 100,
        onCell: mergeInboundCell,
        render: (_, row) => textOr(row.group.inbound_date),
      },
    ],
  },
  {
    title: '出库量',
    children: [
      { title: '品名', key: 'out-name', width: 110, render: (_, row) => row.group.display_name },
      {
        title: '数量',
        key: 'out-qty',
        width: 80,
        align: 'right',
        render: (_, row) => <Qty value={row.line.qty} fallback={SLASH} />,
      },
      {
        title: '单位',
        key: 'out-unit',
        width: 50,
        render: (_, row) => (row.line.qty == null ? SLASH : row.group.unit),
      },
      {
        title: '去向',
        key: 'out-dept',
        width: 110,
        render: (_, row) => (row.line.qty == null ? SLASH : textOr(row.line.dept)),
      },
      {
        title: (
          <>
            使用人
            <br />
            签名
          </>
        ),
        key: 'out-user-sign',
        width: SIGN_WIDTH,
        render: (_, row) => (row.line.qty == null ? SLASH : <SignCell sign={row.line.user_sign} />),
      },
      {
        title: (
          <>
            领料员
            <br />
            签名
          </>
        ),
        key: 'out-picker-sign',
        width: SIGN_WIDTH,
        render: (_, row) => (row.line.qty == null ? SLASH : <SignCell sign={row.line.picker_sign} />),
      },
      {
        title: (
          <>
            出库
            <br />
            时间
          </>
        ),
        key: 'out-date',
        width: 110,
        render: (_, row) => <OutboundDate line={row.line} />,
      },
    ],
  },
  {
    title: (
      <>
        本月
        <br />
        节余
      </>
    ),
    key: 'balance',
    width: 90,
    align: 'right',
    render: (_, row) => <Qty value={row.line.balance} />,
  },
]

const tableProps = {
  size: 'small',
  bordered: true,
  pagination: false,
  scroll: { x: 'max-content' },
} as const

/**
 * 明细行没有独立的记录 id：用记录内容拼 key，完全相同的行按出现次序区分。
 * （antd 6 已弃用 rowKey 的 index 参数）
 */
function withKeys<T>(rows: T[], fields: (row: T) => string): (T & { key: string })[] {
  const seen = new Map<string, number>()
  return rows.map((row) => {
    const base = fields(row)
    const nth = seen.get(base) ?? 0
    seen.set(base, nth + 1)
    return { ...row, key: `${base}#${nth}` }
  })
}

export function InboundSheet({ report, dateText }: { report: PrecursorReport; dateText: string }) {
  const rows = withKeys(
    report.inbound_rows,
    (row) => `${row.cert_display}|${row.batch}|${row.date}|${row.qty}|${row.doc_no}`,
  )
  return (
    <SheetPaper title={PRECURSOR_SHEETS.inbound.paperTitle} dateText={dateText}>
      <Table<InboundTableRow>
        {...tableProps}
        rowKey="key"
        dataSource={rows}
        columns={inboundColumns}
        locale={{ emptyText: '所选时间段内没有易制毒入库记录' }}
      />
    </SheetPaper>
  )
}

export function OutboundSheet({ report, dateText }: { report: PrecursorReport; dateText: string }) {
  const rows = withKeys(
    report.outbound_rows,
    (row) => `${row.cert_display}|${row.batch}|${row.date}|${row.qty}|${row.doc_no}|${row.dept}`,
  )
  return (
    <SheetPaper title={PRECURSOR_SHEETS.outbound.paperTitle} dateText={dateText}>
      <Table<OutboundTableRow>
        {...tableProps}
        rowKey="key"
        dataSource={rows}
        columns={outboundColumns}
        locale={{ emptyText: '所选时间段内没有易制毒出库记录' }}
      />
    </SheetPaper>
  )
}

/**
 * 平衡表：数据来自飞书月度平衡表，页面所见即导出内容；时间段跨多个月份时标出各批次所属月份。
 * 签名处例外：页面显示飞书里选的签的人，导出件的签名列留空供手签（签字时间在飞书表里看）。
 */
export function BalanceSheet({ report, dateText }: { report: PrecursorReport; dateText: string }) {
  const showMonth = report.balance_months.length > 1
  return (
    <SheetPaper title={PRECURSOR_SHEETS.balance.paperTitle} dateText={dateText}>
      <Table<BalanceRow>
        {...tableProps}
        rowKey="key"
        dataSource={flattenGroups(report.balance_groups, showMonth)}
        columns={balanceColumns}
        locale={{ emptyText: '所选月份的飞书月度平衡表里没有批次' }}
      />
    </SheetPaper>
  )
}
