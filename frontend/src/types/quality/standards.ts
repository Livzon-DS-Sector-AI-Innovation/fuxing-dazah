// Quality 模块类型：产品标准文档与项目行

export interface StandardDocument {
  id: string
  file_no: string
  product_name: string
  product_code: string | null
  product_internal_code: string | null
  specification: string | null
  valid_years: string | null
  effective_date: string | null
  version: string | null
  template_path: string | null
  coa_binding: { template_path: string; description: string | null } | null
}

export interface StandardItem {
  id: string
  seq: number | null
  category: string | null
  item_name: string
  sop_no: string
  standard_text: string
  operator: string | null
  limit_min: number | null
  limit_max: number | null
  method_source: string | null
  remark: string | null
}

export interface StandardImportDraftItem {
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

export interface StandardImportDraft {
  document: {
    file_no: string
    product_name: string
    product_code: string | null
    product_internal_code: string | null
    specification: string | null
    valid_years: string | null
    effective_date: string | null
    version: string | null
  }
  items: StandardImportDraftItem[]
  existing: { id: string; product_name: string } | null
}
