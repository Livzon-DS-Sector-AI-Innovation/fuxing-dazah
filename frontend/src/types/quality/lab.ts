// Quality 模块类型：试剂仪器台账、请检计划、微生物登记

export type LabItemType = 'reagent' | 'reference_standard' | 'titrant' | 'instrument'

export const LAB_ITEM_TYPE_META: Record<LabItemType, string> = {
  reagent: '试剂',
  reference_standard: '对照品',
  titrant: '滴定液',
  instrument: '仪器校验',
}

export interface LabItem {
  id: string
  item_type: LabItemType
  name: string
  batch_no: string | null
  spec: string | null
  opened_at: string | null
  expiry_date: string | null
  remark: string | null
  created_at: string
}

export interface InspectionPlan {
  id: string
  department: string
  product_name: string
  batch_no: string | null
  plan_time: string
  status: 'pending' | 'inspected'
  remark: string | null
  created_at: string
}

export interface MicroRecord {
  id: string
  sample_name: string
  batch_number: string | null
  sample_date: string | null
  colony_count: number | null
  ai_count: number | null
  alert_limit: number | null
  action_limit: number | null
  judge: 'pass' | 'alert' | 'action' | null
  photo_keys: string[] | null
  remark: string | null
  created_at: string
}
