/**
 * 易制毒三表（入库表 / 出库表 / 平衡表）前端类型。
 * 字段与后端 warehouse/precursor/schemas.py 一一对应；
 * 数量一律用字符串承载（后端 Decimal 直出，避免浮点丢精度），空值用 null。
 * 入库表 / 出库表由平台按流水列出；月度平衡表不在平台计算，直接读飞书「月度平衡表」的数据。
 */

export type PrecursorSheetKey = 'inbound' | 'outbound' | 'balance'
export type PrecursorExportSheet = PrecursorSheetKey | 'stock' | 'all'

/** 多维表配置状态（系统配置 → 运行参数 → 易制毒） */
export interface PrecursorConfig {
  configured: boolean
  /** 未配置/无法识别的项，如「入库表 table_id」 */
  missing: string[]
  base_token_masked: string | null
  inbound_table_id: string | null
  outbound_table_id: string | null
  balance_table_id: string | null
  material_names: string[]
}

export interface PrecursorInboundRow {
  cert: string
  /** 展示用证号：入库表每行都是本期购买，带 * 前缀 */
  cert_display: string
  name: string
  qty: string
  unit: string
  /** YYYY-MM-DD */
  date: string
  doc_no: string
  supplier: string
  batch: string
  grade: string
}

export interface PrecursorOutboundRow {
  cert: string
  cert_display: string
  name: string
  qty: string
  unit: string
  date: string
  doc_no: string
  dept: string
  batch: string
  grade: string
}

/**
 * 平衡表的一处签名：飞书「月度平衡表」里这处签名旁「人员」列选的人。
 * 签名只在页面上展示，导出件的签名列仍留空供手签；签字时间在飞书表里看，平台不读。
 */
export interface PrecursorSignoff {
  /** 签名人姓名，多人时按飞书里的先后 */
  names: string[]
}

/** 平衡表的一个出库行（某领料部门一行）；qty 为 null 表示该批次本期只入库没出库 */
export interface PrecursorBalanceLine {
  dept: string
  qty: string | null
  date_from: string | null
  date_to: string | null
  date_text: string | null
  balance: string
  /** 使用人签名 */
  user_sign: PrecursorSignoff
  /** 领料员签名 */
  picker_sign: PrecursorSignoff
}

/** 平衡表的一个批次组（证号|批号），数据来自飞书月度平衡表 */
export interface PrecursorBalanceGroup {
  /** 所属月份 YYYY-MM */
  month: string
  cert: string
  cert_display: string
  batch: string
  name: string
  /** 平衡表上的品名，如「盐酸（试剂）」 */
  display_name: string
  grade: string
  unit: string
  has_inbound: boolean
  inbound_qty: string | null
  inbound_date: string | null
  /** 上月转存；本期有入库时为 null（页面显示「/」） */
  opening: string | null
  lines: PrecursorBalanceLine[]
  closing: string
  negative: boolean
  /** 仓管员签名（入库侧，整批一处；组内各行选的仓管员合并） */
  keeper_sign: PrecursorSignoff
}

/** 现存量：一个物品（品名 + 单位）在各月末的结余 */
export interface PrecursorStockItem {
  name: string
  unit: string
  /** key = YYYY-MM；null 表示当月没有出入库批次 */
  values: Record<string, string | null>
}

export interface PrecursorWarning {
  code: string
  message: string
  count: number
  samples: string[]
}

/**
 * 生成当月平衡表后发出的签字提醒概要。发送在后台进行，这里是名单不是发送结果。
 */
export interface PrecursorSignReminder {
  /** 被提醒的月份 YYYY-MM */
  month: string
  /** 要提醒的人数 */
  recipients: number
  /** 待签字的处数 */
  unsigned: number
  /** 有待签事项但发不到的人（飞书表的人员列没选成人员，取不到账号） */
  unreachable: string[]
  /** 仓储通知总闸处于演练模式：只记日志，没有真发 */
  dry_run: boolean
}

export interface PrecursorReport {
  start_date: string
  end_date: string
  /** 整月为 YYYY-MM，否则 YYYYMMDD-YYYYMMDD */
  period_label: string
  is_whole_month: boolean
  inbound_rows: PrecursorInboundRow[]
  outbound_rows: PrecursorOutboundRow[]
  balance_groups: PrecursorBalanceGroup[]
  /** 平衡表读自飞书月度平衡表的哪些月份（时间段覆盖的自然月） */
  balance_months: string[]
  stock_months: string[]
  stock_items: PrecursorStockItem[]
  warnings: PrecursorWarning[]
  source_inbound_count: number
  source_outbound_count: number
  generated_at: string
  /** 生成的是当月平衡表且有人要提醒签字时才有；其余情况为 null（早先保存的报表没有这一项） */
  sign_reminder?: PrecursorSignReminder | null
}

/** 三张表的菜单名、路由与报表纸标题（标题与手工 Excel 一致） */
export const PRECURSOR_SHEETS: Record<
  PrecursorSheetKey,
  { label: string; path: string; paperTitle: string }
> = {
  inbound: {
    label: '易制毒入库表',
    path: '/warehouse/precursor/inbound',
    paperTitle: '福清市易制毒化学品购买使用企业入库表',
  },
  outbound: {
    label: '易制毒出库表',
    path: '/warehouse/precursor/outbound',
    paperTitle: '福清市易制毒化学品购买使用企业出库表',
  },
  balance: {
    label: '易制毒平衡表',
    path: '/warehouse/precursor/balance',
    paperTitle: '福清市易制毒化学品购买使用企业月度平衡表',
  },
}

export const PRECURSOR_EXPORT_LABEL: Record<PrecursorExportSheet, string> = {
  inbound: '入库表',
  outbound: '出库表',
  balance: '平衡表',
  stock: '现存量',
  all: '三表',
}

export const PRECURSOR_DATE_FORMAT = 'YYYY-MM-DD'

/** 三张表之间切换时带上同一时间段，不用重新生成 */
export function buildPrecursorSheetPath(
  sheet: PrecursorSheetKey,
  startDate?: string,
  endDate?: string,
): string {
  if (!startDate || !endDate) return PRECURSOR_SHEETS[sheet].path
  const query = new URLSearchParams({ start: startDate, end: endDate }).toString()
  return `${PRECURSOR_SHEETS[sheet].path}?${query}`
}
