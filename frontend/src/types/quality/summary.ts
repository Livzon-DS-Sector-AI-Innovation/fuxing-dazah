// Quality 模块类型：汇总统计与质量总览

import type { ReportAuditStatus } from './reports'
import type { EnvMonitorType, EnvRecord } from './env'

export interface ProductSummary {
  product_name: string
  total: number
  pass_count: number
  fail_count: number
  in_progress: number
}

export interface HistorySummary {
  total: number
  pass_count: number
  fail_count: number
  pass_rate: number
  in_progress: number
  products: ProductSummary[]
}

export interface SummaryMatrixRow {
  task_id: string
  product_name: string
  batch_number: string
  production_date: string | null
  report_date: string | null
  status: string
  all_pass: boolean
  cells: Record<string, { value: number | string; is_pass: boolean; unit: string }>
}

export interface SummaryMatrix {
  columns: { name: string; sop_no: string | null }[]
  rows: SummaryMatrixRow[]
}

export interface SummaryTrendPoint {
  task_id: string
  batch_number: string
  production_date: string | null
  value: number | null
  text: string | null
  is_pass: boolean
  status: string
}

export interface SummaryTrend {
  item_name: string
  unit: string
  standard_text: string | null
  operator: string | null
  limit_min: number | null
  limit_max: number | null
  points: SummaryTrendPoint[]
}

export interface SopSummaryBatch {
  task_id: string
  batch_number: string
  production_date: string | null
  expiry_date: string | null
  result_value: number | null
  result_text: string | null
  is_pass: boolean
  source: 'manual' | 'parse'
  filled_at: string | null
}

export interface SopSummaryItem {
  sop_no: string | null
  item_name: string
  category: string | null
  standard_text: string | null
  operator: string | null
  limit_min: number | null
  limit_max: number | null
  method_source: string | null
  batches: SopSummaryBatch[]
}

export interface QualityDashboard {
  today: {
    task_id: string
    product_name: string
    batch_number: string
    status: string
    filled: number
    total: number
    report_date: string | null
  }[]
  pending_review: {
    task_id: string
    product_name: string
    batch_number: string
    status: string
    filled: number
    total: number
    report_date: string | null
  }[]
  pending_review_count: number
  in_progress_count: number
  tomorrow_count: number
  recent_completed: {
    task_id: string
    product_name: string
    batch_number: string
    status: string
    filled: number
    total: number
    report_date: string | null
  }[]
}

export interface DailyReportItem {
  serial_no: string
  product_name: string
  batch_number: string
  template_path: string
  report_id: string
  audit_status: ReportAuditStatus
  created_at: string | null
}

export interface MonthlyReportDay {
  date: string
  count: number
  items: DailyReportItem[]
}

export interface MonthlyReportSummary {
  month: string
  total: number
  days: MonthlyReportDay[]
}

export interface QualityAlerts {
  retained: { batch_no: string; sample_name: string; location: string | null; destroy_due_date: string | null; expired: boolean }[]
  lab: { name: string; item_type: string; expiry_date: string | null; expired: boolean }[]
  env_action_open: EnvRecord[]
  env_missed: { room: string; point_no: string; monitor_type: EnvMonitorType; frequency: string; last_date: string | null }[]
  today_plans: { department: string; product_name: string; batch_no: string | null; plan_time: string }[]
}
