// Quality 模块类型：物料赋码 / 字典 / 台账 / 请验 / 物料标准

export type MaterialContainerStatus = 'labeled' | 'in_warehouse' | 'qualified' | 'issued' | 'returned' | 'void'

export const MATERIAL_CONTAINER_STATUS_META: Record<MaterialContainerStatus, { label: string; color: string }> = {
  labeled: { label: '已赋码', color: 'default' },
  in_warehouse: { label: '在库待验', color: 'gold' },
  qualified: { label: '合格', color: 'green' },
  issued: { label: '已领出', color: 'blue' },
  returned: { label: '已退库', color: 'purple' },
  void: { label: '已作废', color: 'default' },
}

export interface MaterialContainerItem {
  id: string
  container_no: string
  material_code: string
  material_name: string
  inbound_batch_no: string
  inbound_date: string | null
  location: string | null
  expiry_date: string | null
  seq: number
  status: MaterialContainerStatus
  created_at: string
}

export interface MaterialDictItem {
  id: string
  code: string
  name: string
  category: string | null
  vendor_name: string | null
  vendor_code: string | null
  pack_spec: string | null
  min_stock: number | null
  valid_months: number | null
  remark: string | null
  created_at: string
}

export interface MaterialSummaryItem {
  material_code: string
  material_name: string
  labeled: number
  in_warehouse: number
  qualified: number
  issued: number
  returned: number
  total: number
  available: number
  near_expiry: number
  expired: number
  min_stock: number | null
  below_stock: boolean
}

export interface MaterialMovementItem {
  id: string
  container_no: string
  material_code: string | null
  material_name: string | null
  op_type: string
  from_status: string
  to_status: string
  related_doc: string | null
  remark: string | null
  op_at: string
}

export interface PurchaseSuggestion {
  material_code: string
  material_name: string
  vendor_name: string | null
  pack_spec: string | null
  available: number
  min_stock: number
  gap: number
}

export interface SupplierItem {
  id: string
  code: string
  name: string
  contact: string | null
  phone: string | null
  qual_expiry_date: string | null
  remark: string | null
  created_at: string
}

export interface StocktakeSheet {
  id: string
  sheet_no: string
  scope_material_code: string | null
  status: string
  remark: string | null
  expected_count: number
  scanned_count: number
  missing_count: number
  extra_count: number
  anomaly_count: number
  created_at: string
}

export interface StocktakeItem {
  id: string
  container_no: string
  result: string
  status_snapshot: string | null
  material_code: string | null
  material_name: string | null
  created_at: string
}

export interface MonthlyReportItem {
  material_code: string
  material_name: string
  in_count: number
  out_count: number
  return_count: number
  status_count: number
  available: number
}

export interface SlowMovingItem {
  container_no: string
  material_code: string
  material_name: string
  inbound_batch_no: string
  inbound_date: string
  location: string | null
  age_days: number
}

export type MaterialRequestStatus = 'pending_sample' | 'sampled' | 'in_test' | 'released' | 'rejected' | 'conceded' | 'void'

export const REQUEST_STATUS_META: Record<MaterialRequestStatus, { label: string; color: string }> = {
  pending_sample: { label: '待取样', color: 'gold' },
  sampled: { label: '已取样', color: 'blue' },
  in_test: { label: '检验中', color: 'processing' },
  released: { label: '已放行', color: 'green' },
  rejected: { label: '已拒收', color: 'red' },
  conceded: { label: '让步接收', color: 'orange' },
  void: { label: '已作废', color: 'default' },
}

export interface MaterialRequestItem {
  id: string
  request_no: string
  material_code: string
  material_name: string
  vendor_code: string | null
  vendor_name: string | null
  inbound_batch_no: string
  inbound_qty: number
  inbound_date: string | null
  status: MaterialRequestStatus
  sampled_at: string | null
  sampled_qty: number | null
  verdict: string | null
  verdict_remark: string | null
  task_id: string | null
  linked_containers: number
  created_at: string
}

export interface MaterialStandardItemRow {
  id: string
  standard_id: string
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
}

export interface MaterialStandardRow {
  id: string
  material_code: string
  material_name: string
  vendor_code: string | null
  version: string | null
  remark: string | null
  created_at: string
}
