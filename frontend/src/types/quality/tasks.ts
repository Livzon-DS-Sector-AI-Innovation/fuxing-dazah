// Quality 模块类型：检验任务填报

export type TestTaskStatus = 'in_progress' | 'pending_review' | 'completed' | 'void'

/** 任务状态展示元数据（全模块唯一来源；此前 4 个文件各有一份副本，且 SummaryView 缺 void）。 */
export const TASK_STATUS_META: Record<TestTaskStatus, { color: string; label: string }> = {
  in_progress: { color: 'processing', label: '填报中' },
  pending_review: { color: 'warning', label: '待复核' },
  completed: { color: 'success', label: '已完成' },
  void: { color: 'default', label: '已作废' },
}

export interface TestResultItem {
  id: string
  seq: number | null
  category: string | null
  item_name: string
  sop_no: string | null
  standard_text: string | null
  operator: string | null
  limit_min: number | null
  limit_max: number | null
  method_source: string | null
  remark: string | null
  result_text: string | null
  result_value: number | null
  is_pass: boolean | null
  judge_mode: 'auto' | 'manual'
  source: 'manual' | 'parse'
  filled_at: string | null
  pending_confirm: boolean
}

export interface TestTaskListItem {
  id: string
  product_name: string
  batch_number: string
  production_date: string | null
  expiry_date: string | null
  specification: string | null
  form_id: string | null
  report_date: string | null
  status: TestTaskStatus
  created_at: string | null
  results_total: number
  results_filled: number
}

export interface TestTaskDetail {
  id: string
  product_name: string
  batch_number: string
  production_date: string | null
  expiry_date: string | null
  specification: string | null
  form_id: string | null
  report_date: string | null
  standard_document_id: string | null
  status: TestTaskStatus
  created_at: string | null
  results: TestResultItem[]
}

export interface TaskAttachment {
  id: string
  filename: string
  content_type: string
  size: number
  source: string
  remark: string | null
  uploaded_by: string | null
  created_at: string | null
}

export interface TaskReviewRecord {
  reviewer_id: string
  reviewer_name: string | null
  comment: string | null
  created_at: string | null
}
