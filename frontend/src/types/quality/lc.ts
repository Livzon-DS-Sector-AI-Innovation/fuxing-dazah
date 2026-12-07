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

// ─── 峰结果汇总（Empower 导出的 PDF 峰表 → RRT / % 面积；只解析不落库，字段名照后端）───

/** 峰结果汇总的计算设置；解析和导出必须用同一份，否则表里的数和 Excel 对不上。 */
export interface PeakResultsSettings {
  /** 主峰名称，可填多个（逗号隔开）；默认「万古霉素B, Vancomycin B」 */
  mainName: string
  /** RRT 保留几位小数，默认 2 */
  rrtDigits: number
  /** 未命名峰的 RRT 相差不超过多少算同一个峰、并在汇总表同一行，默认 0.03（0～0.5；0 = 要 RRT 完全相同） */
  rrtTolerance: number
}

export interface PeakResultNote {
  /** warn = 警告（需要人核对），info = 提示 */
  level: 'warn' | 'info'
  text: string
}

export interface PeakResultPeak {
  no: number | null
  /** 峰名；报告里没命名的峰为空字符串 */
  name: string
  /** 主峰 / 已命名峰 / 未命名峰 */
  category: '主峰' | '已命名峰' | '未命名峰'
  /** 保留时间（分钟），照抄报告 */
  rt: number
  /** 保留时间 / 主峰保留时间 */
  rrt: number | null
  /** % 面积；报告里本来就是空的为 null，不补 0 */
  pct_area: number | null
  /** 面积；报告里本来就是空的为 null，不补 0 */
  area: number | null
}

export interface PeakResultSample {
  label: string
  /** 在汇总表里的列名（批号），重名时带 (2)、(3) */
  column: string
  filename: string
  /** 峰表所在的 PDF 页码 */
  pages: number[]
  /** 采集时间（ISO 字符串）；认不出时为 null，原文见 collected_raw */
  collected_at: string | null
  collected_raw: string | null
  /** 实际用作主峰的峰名（报告里的写法） */
  main_name: string
  /** 主峰保留时间（分钟），即 RRT 的分母 */
  main_rt: number
  rrt_digits: number
  rt_decimals: number
  pct_decimals: number
  peak_count: number
  peak_range: string
  area_sum: number | null
  report_total_area: number | null
  pct_sum: number | null
  /** OK / 警告（有需要人核对的备注） */
  status: 'OK' | '警告'
  notes: PeakResultNote[]
  peaks: PeakResultPeak[]
}

export interface PeakResultFailure {
  filename: string
  reason: string
}

/** 汇总表（峰 × 批号）的一行；页面显示的和导出的 Excel 是同一张表。 */
export interface PeakSummaryRow {
  /** 行名「RRT 0.76（杂质A）」；未命名峰只有「RRT 0.46」，按容差并了几档 RRT 的带范围「RRT 0.48（0.46~0.51）」 */
  label: string
  /** 峰名（各批里出现最多的写法）；未命名峰为空字符串 */
  name: string
  /** 各批格子里的 % 面积，顺序同 samples：一个值是数字，没有值是 null（显示为 /），几个值是用「、」连起来的文本 */
  cells: (number | string | null)[]
  /** 是不是主峰行 */
  is_main: boolean
  /** 同一个峰在报告里的其它写法（不分大小写、空格和标点，已并到这一行） */
  aliases: string[]
}

export interface PeakResultsResponse {
  main_name: string
  rrt_digits: number
  /** 未命名峰并行的 RRT 容差；0 = 要 RRT 完全相同 */
  rrt_tolerance: number
  /** 汇总表格子里 % 面积的显示位数 */
  pct_decimals: number
  samples: PeakResultSample[]
  /** 汇总表的各行，与导出的 Excel 一致 */
  summary: PeakSummaryRow[]
  failures: PeakResultFailure[]
}
