/** 厂级培训两级化（一级集中 + 部门二级转训）类型定义。 */

export interface FactoryLevel1RosterRow {
  employee_number: string
  name: string
  department: string
  roles: string[]
  reasons: string[]
}

export interface FactoryDeptPlanItem {
  mode: 'level1_all' | 'level2' | 'none'
  trainers: string[]
  member_count: number
}

export interface FactoryLevel1RosterResult {
  rows: FactoryLevel1RosterRow[]
  dept_plan: Record<string, FactoryDeptPlanItem>
  warnings: string[]
  suggested_departments: string[]
}

export interface FactoryTrainingBatch {
  id: string
  year: number
  plan_item_id: string | null
  subject: string
  initiator_department: string
  level1_date: string | null
  level1_all_departments: string[]
  level1_roster: FactoryLevel1RosterRow[]
  level1_meta: {
    warnings?: string[]
    dept_plan?: Record<string, FactoryDeptPlanItem>
  }
  level1_extras: { employee_number: string; name: string }[]
  status: string
  remark: string | null
  created_at: string | null
  updated_at: string | null
  level1_count?: number
  level2_total?: number
  level2_done?: number
}

export interface FactoryDeptRecord {
  id: string
  batch_id: string
  department: string
  trainer_employee_number: string | null
  trainer_name: string | null
  training_date: string | null
  attachment_name: string | null
  attachment_content_type: string | null
  attachment_size: number | null
  has_attachment: boolean
  trainees: { employee_number: string; name: string }[]
  status: string
  ledgers_written_at: string | null
}

export interface FactoryBatchDetail extends FactoryTrainingBatch {
  records: FactoryDeptRecord[]
}

export interface FactoryAttachmentParseReport {
  entries: { name: string; employee_number: string }[]
  errors: string[]
  excluded: { name: string; employee_number: string; reason: string }[]
  unmatched: string[]
}

export interface FactoryCoverageResult {
  total_active: number
  covered_count: number
  uncovered: { employee_number: string; name: string; department: string }[]
}

export interface FactoryBatchCreateInput {
  year: number
  plan_item_id?: string | null
  subject: string
  initiator_department: string
  level1_date?: string | null
  level1_all_departments?: string[]
  remark?: string | null
}

export interface FactoryBatchUpdateInput {
  year?: number
  subject?: string
  initiator_department?: string
  level1_date?: string | null
  level1_all_departments?: string[]
  status?: string
  remark?: string | null
}
