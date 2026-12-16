// Quality 模块类型：报告单：记录、审核、任务报告单

export interface ReportRecord {
  id: string
  inspection_record_id: string | null
  test_task_id: string | null
  template_path: string
  product_name: string
  batch_number: string
  serial_no: string | null
  file_path: string
  file_size: number | null
  task_status: string | null
  audit_status: ReportAuditStatus
  audit_comment: string | null
  audited_at: string | null
  created_at: string | null
}

export type ReportAuditStatus = 'pending' | 'approved' | 'rejected'

/** 报告单审核状态展示元数据。 */
export const REPORT_AUDIT_META: Record<ReportAuditStatus, { color: string; label: string }> = {
  pending: { color: 'processing', label: '待初审' },
  approved: { color: 'success', label: '已通过' },
  rejected: { color: 'error', label: '已退回' },
}

export interface TaskReportItem {
  report_id: string
  serial_no: string
  template_path: string
  filename: string | null
  audit_status: ReportAuditStatus
  created_at: string | null
}

export interface TaskCoaReportItem {
  report_id: string
  filename: string
  file_no: string
  template_path: string
}

/** 报告单一致性校验结果：填报值 vs 解析记录、任务快照 vs 现行标准、图谱链路复算、计算表峰面积 vs 图谱峰表。 */
export interface ReportConsistency {
  parsed_mismatches: { item_name: string; report_value: number; parsed_value: number }[]
  standard_drifts: { item_name: string; snapshot_text: string | null; current_text: string | null }[]
  calc_mismatches?: { item_name: string; report_value: number; recomputed_value: number }[]
  peak_area_mismatches?: { input_key: string; input_value: number }[]
}
