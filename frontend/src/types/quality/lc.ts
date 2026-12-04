// Quality 模块类型：液相解析：计算表模板配置、解析结果、检验记录

// Quality 模块 TypeScript 类型



export interface QualityStandard {
  name: string
  limit: number | null
  operator: string // "≤" | "≥"
}

export interface ImpurityPeakArea {
  name: string
  first: number
  second: number
}

export interface ImpurityResult {
  name: string
  first_percent: number
  second_percent: number
  limit: number | null
  is_pass: boolean
}

export interface CalculatedResult {
  name: string
  first_percent: number
  second_percent: number
  rounded_first: number
  rounded_second: number
  limit: number | null
  is_pass: boolean
}

export interface LcReportData {
  product_name: string
  batch_number: string
  form_id: string
  standard_type: string

  // 供试液A 峰面积
  total_peak_area_a_first: number
  total_peak_area_a_second: number
  main_peak_area_a_first: number
  main_peak_area_a_second: number
  total_impurity_area_first: number
  total_impurity_area_second: number
  any_unknown_impurity_first: number
  any_unknown_impurity_second: number

  // 供试液B
  main_peak_area_b_first: number
  main_peak_area_b_second: number

  // 杂质峰面积
  impurity_peaks: ImpurityPeakArea[]

  // 计算结果
  vancomycin_b: CalculatedResult | null
  total_impurities: CalculatedResult | null
  impurity_results: ImpurityResult[]

  // 质量标准
  standards: QualityStandard[]

  // 汇总
  all_pass: boolean
}

export interface UploadLcResponse {
  filename: string
  report: LcReportData
  record_id: string | null
  task_link?: {
    task_id: string
    filled: string[]
    unmatched: string[]
    items?: { result_id: string; item_name: string; result_value: number | null; is_pass: boolean | null }[]
  } | null
  components?: {
    name: string
    first: number | null
    second: number | null
    report_value: number | null
  }[] | null
}

export interface InspectionRecordListItem {
  id: string
  product_name: string
  batch_number: string
  form_id: string | null
  standard_type: string | null
  all_pass: boolean
  excel_filename: string | null
  source: 'calc_form' | 'parse' | string
  created_at: string | null
}

export interface InspectionRecordDetail extends InspectionRecordListItem {
  impurities: ImpurityResult[]
  report: LcReportData
  raw_data?: Record<string, unknown> | null
}

export interface LcTemplateConfig {
  id: string
  table_no: string
  product_name: string
  sop_no: string | null
  description: string | null
  config: Record<string, unknown> & {
    calc?: CalcCfg
    calc_sections?: { name: string; calc: CalcCfg }[]
    merge?: { op: string; from: string[]; into: string }[]
    batch_label?: string
  }
}

export interface CalcNormalizationCfg {
  mode: 'normalization'
  rrf: number
  samples: number
  main_item: { label: string; std_name: string }
  impurities: { key: string; label: string; std_name: string }[]
  total_std_name: string
}

export interface CalcExternalStdCfg {
  mode: 'external_std'
  samples: number
  std_injections: number
  dilution_factor: number
  ppm_scale: number
  solvents: { key: string; label: string; std_name: string; limit: string | null }[]
}

export interface CalcExternalStdContentCfg {
  mode: 'external_std_content'
  samples: number
  main_std_name: string
  has_moisture?: boolean
}

export interface CalcContentMultiCfg {
  mode: 'external_std_content_multi'
  samples: number
  components: { key: string; label: string; std_name: string }[]
  total_std_name: string
}

export interface CalcImpurityVsStdCfg {
  mode: 'impurity_vs_std'
  samples: number
  components: { key: string; label: string; std_name: string }[]
  impurities: { key: string; label: string; std_name: string }[]
  total_std_name: string
}

export interface CalcImpurityStdRatioCfg {
  mode: 'impurity_std_ratio'
  samples: number
  std_vol: number
  sample_vol: number
  std_dilution: number
  sample_dilution: number
  impurities: { key: string; label: string; std_name: string }[]
  total_from: string[]
  total_std_name: string
}

export interface CalcStdCurveCfg {
  mode: 'std_curve'
  dilutions: number[]
  volume: number
  conc_factor: number
  items: { key: string; label: string; std_name: string }[]
}

export interface CalcGroupRrfCfg {
  mode: 'group_rrf'
  rrf: number
  rrf_group: string[]
  rrf_denom: string[]
  main_std_name: string
  main_total?: string | { key: string; minus: string[] }
  items: { key: string; label: string; std_name: string; sum_of?: string[] }[]
  review?: string
}

export interface CalcImpurityRrfStdCfg {
  mode: 'impurity_rrf_std'
  samples: number
  std_keys?: string[]
  rrf_from_input?: string
  items: { key: string; label: string; std_name: string; rrf?: number }[]
  review?: string
}

export type CalcCfg = CalcNormalizationCfg | CalcExternalStdCfg | CalcExternalStdContentCfg | CalcContentMultiCfg | CalcImpurityVsStdCfg | CalcImpurityStdRatioCfg | CalcStdCurveCfg | CalcGroupRrfCfg | CalcImpurityRrfStdCfg

export interface ChromatogramPeak {
  name: string
  area: number | null
  /** 保留时间（分钟，供主峰核对；峰表没有该列时为 null） */
  rt?: number | null
}
