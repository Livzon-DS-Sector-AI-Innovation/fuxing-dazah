// QA COA 域类型，对应后端 app/modules/qa/{models,schemas}/coa（/api/v1/qa/coa）。

import type { QaOperationLog } from './qa'

export type CoaValueType = 'number' | 'text'
export type CoaSourceType = 'manual' | 'import'
export type CoaFieldType = 'text' | 'date'

/** 批次信息字段配置行：产品默认（product_id）或标准覆盖（standard_id，详情生效集不带归属键）。 */
export interface CoaProductField {
  id: string | null
  product_id?: string
  standard_id?: string
  /** 字段键（产品/标准内唯一，报告导入按配置提取的锚点），如 retest_date */
  key: string
  label_cn: string
  label_en: string | null
  field_type: CoaFieldType
  sort_order: number
  /** 内置字段（品名/批号/流水号）：恒定存在、必填锁定，不落库（id 为 null）。 */
  builtin?: boolean
  required?: boolean
}

/** 字段入参（全量替换语义，行序=sort_order）。 */
export interface CoaProductFieldInput {
  key: string
  label_cn: string
  label_en?: string | null
  field_type: CoaFieldType
  sort_order?: number | null
}

export interface CoaProduct {
  id: string
  code: string
  name: string
  name_en: string | null
  is_active: boolean
  sort_order: number
  remark: string | null
  /** 列表接口额外返回：该产品下客户标准数。 */
  standard_count?: number
}

/** docx 解析出的建品建议（短码/中英文品名，可能为 null）。 */
export interface CoaProductDraft {
  code: string | null
  name: string | null
  name_en: string | null
}

export interface CoaStandardItem {
  id: string
  standard_id: string
  code: string
  group_name: string | null
  name_cn: string
  name_en: string | null
  value_type: CoaValueType
  unit: string | null
  spec_text: string | null
  spec_min: number | null
  spec_max: number | null
  sort_order: number
  /** text 型登记时的预填默认值（number 型恒 null）；项目必然启用（无停用态）。 */
  default_value: string | null
  remark: string | null
  /** 检验方法 SOP 号（按质量标准对齐后保存）；null = 还没填过。 */
  method_codes: CoaMethodCodes
}

/** 项目入参：id 为空=新建；替换场景带 id=保留更新（值引用不断）。 */
export interface CoaItemInput {
  id?: string | null
  code?: string | null
  group_name?: string | null
  name_cn: string
  name_en?: string | null
  value_type: CoaValueType
  unit?: string | null
  spec_text?: string | null
  spec_min?: number | null
  spec_max?: number | null
  sort_order?: number | null
  /** text 型登记时的预填默认值（number 型传非空会被后端 422）。 */
  default_value?: string | null
  remark?: string | null
}

export interface CoaStandard {
  id: string
  product_id: string
  code: string
  name: string
  customer: string | null
  market: string | null
  version: string | null
  /** 执行标准（如 SOP.02.3205.006）：docx 导入时按模板编号给默认值，可改 */
  execution_standard: string | null
  /** false = 已停用：不能再登记新记录，已登记的照常改 */
  is_active: boolean
  source: CoaSourceType
  remark: string | null
  item_count?: number
  report_count?: number
  items?: CoaStandardItem[]
  /** 详情接口返回：生效批次字段集（标准覆盖 ?? 产品默认）。 */
  batch_fields?: CoaProductField[]
  /** 详情接口返回：是否自定义覆盖（false=沿用产品默认）。 */
  batch_fields_custom?: boolean
  /** 详情接口返回：产品默认字段集（差异标注用）。 */
  product_fields?: CoaProductField[]
  /** 模板状态：none=没上传 docx；unbound=已上传未确认标注；bound=标注已确认（可生成 COA）。 */
  template_status?: CoaTemplateStatus
  /** 已确认的标注里绑没绑结论位：false 时有超限数据的批次出不了 COA，要先去标注结论位。 */
  conclusion_bound?: boolean
  /** 手工指定的依据质量标准（标准文件台账 id）；空 = 按标准码的数字段自动匹配。 */
  spec_document_id?: string | null
  /** 「更新版本」后被哪个新版本接替（新标准 id）；没有接替关系为空 */
  superseded_by_id?: string | null
}

export interface CoaStandardInput {
  product_id: string
  code: string
  name: string
  customer?: string | null
  market?: string | null
  version?: string | null
  execution_standard?: string | null
  is_active?: boolean
  remark?: string | null
  items?: CoaItemInput[]
  /** docx 导入的批次字段草稿：与产品默认一致（或空）不落覆盖。 */
  batch_fields?: CoaProductFieldInput[] | null
  /** docx 导入草稿的原始提取结果（source=import 留底）。 */
  raw_extract?: Record<string, unknown> | null
  /** 编辑时传 null = 清除手工指定，改回自动匹配。 */
  spec_document_id?: string | null
  /** 「更新版本」：被这份新标准接替的旧标准 id（建成功后旧标准停用）。 */
  supersede_standard_id?: string | null
}

// ───────────────────────── 检验方法 SOP 号（按质量标准对齐） ─────────────────────────

/** 可选的质量标准台账：启用且已设当前版本。 */
export interface CoaSpecDocument {
  id: string
  document_no: string
  title: string
  current_version_label: string | null
  /** 当前版本有没有结构化数据（没有的对齐不出方法） */
  has_structured_data: boolean
}

/** 一个检测项目的检验方法 SOP 号（一项可以对应多个）：null = 还没填过；[] = 对过、质量标准里没有。 */
export type CoaMethodCodes = string[] | null

/** 定到的质量标准台账和它的现行版本。 */
export interface CoaSpecDocumentBrief {
  id: string
  document_no: string
  title: string
  version_label: string | null
  version_id: string | null
  /** manual=手工指定；auto=按标准码数字段自动匹配 */
  matched_by: 'manual' | 'auto' | null
}

export interface CoaSpecMethodRow {
  item_id: string
  name_cn: string
  name_en: string | null
  spec_text: string | null
  method_codes: CoaMethodCodes
}

/** 没法对齐的原因，页面据此给引导文案。 */
export type CoaSpecMethodsReason =
  | 'no_match'
  | 'manual_missing'
  | 'no_current_version'
  | 'no_structured_data'

export interface CoaSpecMethods {
  standard_id: string
  spec_document_id: string | null
  spec_document: CoaSpecDocumentBrief | null
  reason: CoaSpecMethodsReason | null
  /** 没定到质量标准时的候选（命中多份 = 那几份；否则 = 全部可选） */
  candidates: { id: string; document_no: string; title: string }[]
  /** 这批检验方法依据的质量标准版本 id；没填过为 null */
  method_spec_version_id: string | null
  /** 这批检验方法依据的质量标准版本号；没填过为 null */
  method_spec_version_label: string | null
  /** 填过之后质量标准换过现行版本：存下的编号是按旧版本填的 */
  stale: boolean
  /** 质量标准现行版本里出现过的全部方法编号（手工填写时的候选） */
  method_codes: string[]
  rows: CoaSpecMethodRow[]
}

/** 一次对齐的提案：只出结果不落库，人工确认后保存。 */
export interface CoaSpecMethodProposal {
  spec_document: CoaSpecDocumentBrief | null
  /** 这批编号依据的质量标准版本；定不到为 null */
  spec_version_id: string | null
  /** 质量标准里出现过的全部方法编号（手工修改时的候选） */
  method_codes: string[]
  rows: (CoaSpecMethodRow & {
    /** name=按项目名对的；ai=模型对的；null=没对上 */
    source: 'name' | 'ai' | null
    /** 对到质量标准里的哪几行（项目名），给人核对用 */
    spec_names: string[]
  })[]
  name_matched: number
  ai_matched: number
}

export interface CoaSpecMethodsSave {
  /** 记下这次按质量标准的哪个版本填的；没有质量标准、纯手工填写为 null */
  spec_version_id: string | null
  items: { item_id: string; method_codes: string[] }[]
}

export interface CoaProductInput {
  code: string
  name: string
  name_en?: string | null
  is_active?: boolean
  sort_order?: number
  remark?: string | null
}

export interface CoaValue {
  item_id: string
  value_num: number | null
  value_text: string | null
  remark: string | null
}

export interface CoaValueInput {
  item_id: string
  value_num?: number | null
  value_text?: string | null
  remark?: string | null
}

export interface CoaReport {
  id: string
  product_id: string
  standard_id: string
  serial_no: string | null
  batch_no: string
  mfg_date: string | null
  exp_date: string | null
  packaging: string | null
  batch_size: string | null
  storage: string | null
  source: CoaSourceType
  remark: string | null
  values?: CoaValue[]
  /** 矩阵接口返回：item_id → 值。 */
  value_map?: Record<string, { num: number | null; text: string | null }>
  /** 矩阵接口返回：归属标准短码。 */
  standard_code?: string | null
  /** 详情/矩阵接口返回：批次信息合成视图（key=生效字段集字段键，含内置 3 键）。 */
  batch_info?: Record<string, string>
  /** 矩阵接口返回：出具次数（生成留档只增不删，一条就是一次出具；出过才给「重开」入口）。 */
  issued_count?: number
  /** 矩阵/检索接口返回：这份登记出过的全部流水号（旧→新，最后一个是当前号）。
   *  重开换过的旧号同样代表这份 COA：按旧号检索也能查到这条记录。 */
  serial_nos?: string[]
}

export interface CoaReportInput {
  product_id: string
  standard_id: string
  batch_no: string
  /** 流水号：内置批次字段但选填（没填传 null；出具前在出具弹窗里先生成）。 */
  serial_no: string | null
  mfg_date?: string | null
  exp_date?: string | null
  packaging?: string | null
  batch_size?: string | null
  storage?: string | null
  remark?: string | null
  /** 模板动态批次字段值（key=生效字段集自定义键；固定列别名键后端镜像写固定列）。 */
  batch_data?: Record<string, string> | null
  values?: CoaValueInput[]
  raw_extract?: Record<string, unknown> | null
}

// ─────────────────────── 复制到其它模板 ───────────────────────

/** 复制到其它模板的一格：来源格 + 目标格 + 写入目标的值（原样复制的，或就地改过的）。 */
export interface CoaCopyCellInput {
  kind: 'batch' | 'item'
  /** 来源格：批次字段键 / 来源项目 id */
  source: string
  /** 目标格：批次字段键 / 目标项目 id */
  target: string
  /** 批次字段写入的文本（日期为 ISO） */
  value?: string | null
  /** 检测项目写入的数值 */
  value_num?: number | null
  /** 检测项目写入的结果原文 */
  value_text?: string | null
  remark?: string | null
}

/** 复制到其它模板：目标模板下同批号的记录不存在就新建（流水号必填），已有只覆盖这些格。 */
export interface CoaCopyReportInput {
  standard_id: string
  /** 新建目标记录时必填；目标已有记录时不传 */
  serial_no?: string | null
  cells: CoaCopyCellInput[]
}

export interface CoaCopyReportResult extends CoaReport {
  /** true=这次新建了目标记录；false=覆盖到了已有记录 */
  created: boolean
}

// ─────────────────────── 更新版本：迁入未出报登记 ───────────────────────

/** 字段怎么对应（目标 → 来源），与复制同口径由前端配好；没在映射里的来源格不迁。 */
export interface CoaMigrateSources {
  /** 目标项目 id → 来源项目 id */
  item_sources: Record<string, string>
  /** 目标批次字段键 → 来源批次字段键 */
  batch_sources: Record<string, string>
}

export interface CoaMigrateReportsResult {
  /** 迁入新版本的批号（旧版本下对应记录已作废） */
  moved: string[]
  /** 出过报、留在旧版本的批号 */
  kept: string[]
}

// ─────────────────────── docx 导入预览 ───────────────────────

export interface CoaStandardImportPreview {
  product: CoaProduct | null
  product_draft: CoaProductDraft
  /** 结构提取的批次信息字段标签清单（key/type 系统生成，人工可改后落库）。 */
  batch_fields_draft: CoaProductFieldInput[]
  standard_draft: {
    code: string | null
    name: string
    customer: string | null
    market: string | null
    version: string | null
    /** 执行标准默认值：模板编号的 SOP 写法（HAF-3205-006 → SOP.02.3205.006） */
    execution_standard?: string | null
    items: CoaItemInput[]
  }
  raw_extract: Record<string, unknown>
}

export interface CoaReportImportPreview {
  product: CoaProduct | null
  product_draft: CoaProductDraft
  standard: CoaStandard | null
  /** 自动匹配失败时的候选（前端让用户手选后带 standard_id 重预览）。 */
  standard_candidates: CoaStandard[]
  /** docx 提取到的模板动态批次字段值（key=生效字段集键，确认时传 batch_data）。 */
  batch_dynamic: { key: string; label_cn: string; value: string }[]
  report_draft: {
    serial_no: string | null
    batch_no: string | null
    mfg_date: string | null
    exp_date: string | null
    packaging: string | null
    batch_size: string | null
    storage: string | null
  }
  matched_items: {
    item_id: string
    name: string
    spec_text: string | null
    value_num: number | null
    value_text: string | null
  }[]
  /** docx 有、标准无 → 可勾选并入标准（携带值）。 */
  unmatched_items: (CoaItemInput & {
    value_num: number | null
    value_text: string | null
  })[]
  /** 标准有、docx 无（提示留空/补录）。 */
  missing_items: CoaStandardItem[]
  raw_extract: Record<string, unknown>
}

/** 出具登记矩阵：列=各标准 active 项目（两级列头），行=报告。 */
/** 矩阵合并列：跨标准同名（同 code）项目共用一列；item_ids 供按报告值回填。 */
export interface CoaMatrixColumn {
  code: string
  name_cn: string
  item_ids: string[]
  /** 去重后的非空规格（不同标准规格不同时并列提示） */
  spec_texts: string[]
  /** 各项目已保存的检验方法 SOP 号（合并列去重）；没保存过为空数组 */
  method_codes: string[]
}

export interface CoaMatrix {
  product: CoaProduct
  columns: CoaMatrixColumn[]
  /** 各标准及其项目与生效批次字段集（出具页动态列/弹窗表单用） */
  standards: (CoaStandard & {
    items: CoaStandardItem[]
    batch_fields?: CoaProductField[]
  })[]
  rows: CoaReport[]
}

// ─────────────────────── 出具检索（批号 / 流水号） ───────────────────────

/** 检索命中方式：批号精确（该批次全部模板）/ 流水号精确 / 包含匹配 / 没有记录。 */
export type CoaReportSearchMode = 'batch' | 'serial' | 'fuzzy' | 'none'

/** 一条检索结果：登记报告 + 它属于哪个产品的哪个模板，以及结果填写进度。 */
export interface CoaReportSearchItem extends CoaReport {
  /** 产品被删掉时为 null（历史报告还在，但产品目录里查不到）。 */
  product: CoaProduct | null
  standard: CoaStandard | null
  /** 模板项目数（结果进度的分母）。 */
  item_count: number
  /** 已登记结果数（分子）。 */
  value_count: number
}

export interface CoaReportSearchResult {
  /** 归一后的检索词（前端原样回显用）。 */
  query: string
  mode: CoaReportSearchMode
  /** 本次返回条数；相似匹配被 limit 截断时小于总数。 */
  total: number
  /** 相似匹配超过 limit：还有更多没显示。 */
  truncated: boolean
  items: CoaReportSearchItem[]
}

// ─────────────────────── 按检验方法录入结果 ───────────────────────

/** 按批号 + 检验方法定位出的一个检测项目：跨模板同 code 的项目合并成一行，只填一次。 */
export interface CoaMethodRow {
  code: string
  name_cn: string
  name_en: string | null
  value_type: CoaValueType
  unit: string | null
  /** 各模板的标准要求；不一样时并列（≤3.0% / ≤2.0%） */
  spec_texts: string[]
  /** 上下限取各模板里最严的一条，越界提醒按它判 */
  spec_min: number | null
  spec_max: number | null
  /** 这一行的项目在各模板里挂的检验方法 SOP 号（并集）；不给检验方法时前端按它分组 */
  method_codes: string[]
  /** 这一格已经登记的值（回填用）；没有为 null */
  current: {
    item_id: string
    value_num: number | null
    value_text: string | null
    remark: string | null
  } | null
}

export interface CoaMethodItems {
  batch_no: string
  /** 定位时给的检验方法；没给（列出该批次全部项目）为 null */
  method: string | null
  /** 结果会写进哪些登记记录；这个批次的模板里没有挂该检验方法的项目时为空。
   *  产品 / 模板被删后登记还在：此时为 null */
  reports: { id: string; product: CoaProduct | null; standard: CoaStandard | null }[]
  rows: CoaMethodRow[]
}

export interface CoaMethodValueInput {
  code: string
  value_num?: number | null
  value_text?: string | null
}

export interface CoaMethodValuesInput {
  batch_no: string
  /** 不给 = 写进该批次所有含这些项目的记录 */
  method?: string | null
  values: CoaMethodValueInput[]
}

export interface CoaMethodValuesResult {
  batch_no: string
  method: string | null
  /** 写进的登记记录数与格数 */
  reports: number
  cells: number
}

// ─────────────────────── 模板标注与回填 ───────────────────────

/** none=没上传模板；unbound=已上传未确认标注；bound=标注已确认；
 *  stale=标注确认后字段配置变了，要重新核对并保存才能生成 COA */
export type CoaTemplateStatus = 'none' | 'unbound' | 'bound' | 'stale'

/** 标注确认之后字段配置的变化：已保存的标注因此要重新核对。 */
export interface CoaTemplateDrift {
  /** 标注引用的字段/项目已被移除，那一条标注不再生效 */
  removed: { field: string; label_cn: string }[]
  /** 确认之后新增、还没标注位置的字段 */
  added: { field: string; label_cn: string; kind: 'batch' | 'item' }[]
  /** 类型/单位变了的字段：已确认的格式规则要重新过目 */
  changed: { field: string; label_cn: string; changes: string[] }[]
  /** 给人看的条目（要动手的排前面）；生成被拦时的报错也是这一套说法 */
  lines: string[]
}

/** 数据位的格式规则：登记的值 → 写进 docx 的文字（只列该类型用得到的键）。 */
export interface CoaTemplateFmt {
  kind: 'number' | 'date' | 'text'
  /** 数值：小数位数（四舍五入） */
  decimals?: number
  /** 跟在值后面的单位，如 %、IU/mg */
  suffix?: string
  /** 日期：strftime 写法，如 %Y.%m.%d */
  pattern?: string
  /** 文字判定是否补英文（符合规定 → 符合规定Conform；英文查自判定词对照） */
  bilingual?: boolean
  /** 中文与英文之间：无间隔 / 空格 / 换行 */
  joiner?: '' | ' ' | '\n'
}

export interface CoaTemplateSlot {
  /** 数据位地址：正文段落 P1、表格 T0.R2.G3.p0（G=表格网格列）、页眉 H.P0 */
  sid: string
  /** replace=整段就是值；inplace=值夹在固定文字中间（标题行流水号） */
  mode: 'replace' | 'inplace'
  /** 模板里当前要被替换的文字（整格=整格文字；空格为空串） */
  sample: string
  fmt: CoaTemplateFmt
  /** 所在行里其他格的文字（项目名、标准），核对「是不是这一行」 */
  context: string
  /** 确定性校验标记（文案见 flag_labels），空=自动核对通过 */
  flags: string[]
}

export interface CoaTemplateField {
  /** batch:<字段键> | item:<项目 id> */
  field: string
  kind: 'batch' | 'item'
  label_cn: string
  label_en: string | null
  type: CoaFieldType | null
  unit: string | null
  spec_text: string | null
  value_type: CoaValueType | null
  /** 有没有标注到位置 */
  bound: boolean
  /** 回填时该字段必须有值（没值拦截并列出缺项） */
  required: boolean
  slots: CoaTemplateSlot[]
  flags: string[]
}

/** 结果列里没绑定又非空的格子：必须绑定到字段，或确认是固定文字。 */
export interface CoaTemplateResidue {
  sid: string
  text: string
  context: string
}

/** 模板网格：按原文顺序列出段落与表格（含跨列/跨行标记），供前端画预览。 */
export interface CoaTemplateGridPara {
  sid: string
  text: string
  /** 段落对齐（CSS text-align 的值）；没带 = 左对齐 */
  align?: 'center' | 'end' | 'justify'
}

export interface CoaTemplateGridCell {
  sid: string
  col: number
  span: number
  vmerge: 'restart' | 'cont' | null
  hmerge: 'restart' | 'cont' | null
  paras: CoaTemplateGridPara[]
}

export interface CoaTemplateGridRow {
  sid: string
  cells: CoaTemplateGridCell[]
}

export type CoaTemplateGridBlock =
  | ({ type: 'p' } & CoaTemplateGridPara)
  | {
      type: 'table'
      sid: string
      ncols: number
      /** 网格各列宽度（缇）：预览按真实比例画列；文件没写列宽时没有 */
      col_widths?: number[]
      rows: CoaTemplateGridRow[]
    }
  | { type: 'textbox'; sid: string; blocks: CoaTemplateGridBlock[] }

export interface CoaTemplateGridSection {
  part: 'document' | 'header' | 'footer'
  title: string
  sid: string | null
  blocks: CoaTemplateGridBlock[]
}

export interface CoaTemplateInfo {
  status: CoaTemplateStatus
  filename: string | null
  sha256: string | null
  bound_at: string | null
  prompt_version: string | null
}

/** 标注视图：AI 提案与已保存的标注同形。 */
export interface CoaTemplateBindingView {
  defaults: {
    decimals: number
    verdict_bilingual: boolean
    joiner: string
    date_pattern: string
  }
  /** 判定词中→英对照（模板样例里学到的，可增改；内置常用词之外的部分） */
  verdicts: Record<string, string>
  /** 结论位的两句用语（生成时按判定写入结论格；结论位没绑时为空）。换行分行，依次写进这一格的各段 */
  conclusion_positive: string
  conclusion_negative: string
  fields: CoaTemplateField[]
  /** 确认「保持模板原文」的数据位 */
  static_slots: string[]
  residue: CoaTemplateResidue[]
  /** 模型自己报告没找到位置的字段 */
  ai_unmapped: { field: string; label_cn: string; kind: string }[]
  /** 模型输出里被丢弃的绑定及原因 */
  problems: string[]
  flag_labels: Record<string, string>
  needs_review: number
}

/** 项目表的「结果列」：表地址 → 网格列号（T1 → 3）。 */
export type CoaResultColumns = Record<string, number>

export interface CoaTemplateState {
  template: CoaTemplateInfo
  grid?: CoaTemplateGridSection[]
  result_columns?: CoaResultColumns
  /** 标注确认后字段配置有变化时才有；对得上为 null */
  drift?: CoaTemplateDrift | null
  binding: CoaTemplateBindingView | null
}

export interface CoaTemplateAnnotateResult extends CoaTemplateBindingView {
  template: CoaTemplateInfo
  grid: CoaTemplateGridSection[]
  result_columns: CoaResultColumns
  prompt_version: string
}

/** 「确认标注并保存」的入参（后端会对模板重新校验一遍）。 */
export interface CoaTemplateBindingInput {
  fields: {
    field: string
    required: boolean
    slots: { sid: string; fmt: CoaTemplateFmt; sample?: string | null }[]
  }[]
  static_slots: string[]
  verdicts: Record<string, string>
  conclusion_positive: string
  conclusion_negative: string
}

export type CoaRenderBlocking =
  /** 必填字段没有登记值 */
  | { kind: 'missing'; field: string; label: string; item: boolean }
  /** 模板的旧批号/旧日期还留在输出里：有位置没标到 */
  | { kind: 'stale'; sample: string; found_in: string[] }
  /** 结论不能按这次的方式出具：判不符合不能按「符合」出；结论位没标或用语没填 */
  | { kind: 'conclusion'; reason: string; message: string }

export type CoaRenderWarning =
  /** 开了补英文但判定词对照里没有 */
  | { kind: 'no_english'; field: string; label: string; text: string }
  /** 有登记值但没标注到模板的项目（不会出现在 COA 上） */
  | { kind: 'unbound_items'; count: number; labels: string[] }
  /** 有登记值但没标注到模板的批次信息（不会出现在 COA 上） */
  | { kind: 'unbound_batch'; count: number; labels: string[] }

/** 结论怎么出：positive=「符合」用语，negative=「不符合」用语。 */
export type CoaConclusionChoice = 'positive' | 'negative'

export interface CoaConclusionReason {
  item_id: string
  item: string
  /** limit=确定超出标准限度（COA 上数值前加 @）；verdict=文字结果是否定判定 */
  kind: 'limit' | 'verdict'
  /** 结果文字 */
  result: string
  /** 「高于上限 5.0%（标准 ≤5.0%）」；verdict 类为空 */
  detail: string
}

/** 结论：后端按登记结果现判（任一项确定超标或否定判定 → 不符合），这次按判定或人工选择写哪句用语。 */
export interface CoaRenderConclusion {
  judged: 'conform' | 'nonconform'
  reasons: CoaConclusionReason[]
  /** 模板是否标了结论位：没标时判符合照常出（那一格保持原样），判不符合出不了 */
  slot_bound: boolean
  positive: string
  negative: string
  /** 这次会写进结论位的用语；被拦时为 null */
  selected: CoaConclusionChoice | null
}

/** 当前流水号（全产品共用、按天重计）：今天已用到的号，和下一份出具将拿到的号。 */
export interface CoaSerialStatus {
  /** 今天的日期段 yymmdd */
  day: string
  /** 今天已用到的最大流水号；还没发过时为 null */
  current: string | null
  /** 下一份出具将拿到的号 */
  next: string
}

/** 生成 COA 的预检结果：blocking 非空不许生成；warnings 提示后可继续。 */
export interface CoaRenderCheck {
  ok: boolean
  filename: string
  /** 模板文件名：下载前告诉用户这次按哪份模板出 */
  template?: string | null
  /** 这次写进模板的内容概要（被清空的位置不算） */
  written?: { batch: number; items: number; positions: number }
  /** 记录上现有的流水号；为空说明还没生成——出具前要先调生成流水号（没有号时预检也会被拦） */
  serial_no?: string | null
  /** 结论判定与这次要写的用语 */
  conclusion?: CoaRenderConclusion | null
  /** 每个字段实际写进模板的文字：登记值（raw）和按模板格式化后的写法（text），超限数值的 text 带 @ */
  writes?: CoaRenderWrite[]
  blocking: CoaRenderBlocking[]
  warnings: CoaRenderWarning[]
}

export interface CoaRenderWrite {
  /** 批次字段是 batch:<键>，检测项目是 item:<项目 id> */
  field: string
  label: string
  item: boolean
  raw: string
  slots: { sid: string; mode: string; text: string }[]
}

// ─────────────────────── 生成留档与验证 ───────────────────────

/** 生成留档：每生成（下载）一次 COA 一条，只增不改不删。 */
export interface CoaRenderRecord {
  id: string
  report_id: string
  product_id: string
  product_name: string | null
  standard_id: string
  standard_code: string
  batch_no: string
  filename: string
  file_sha256: string
  template_sha256: string | null
  /** 系统写入的数据位数 */
  positions: number
  created_at: string
  actor_id: string | null
  actor_name: string | null
  /** 所属登记此后已被作废（留档仍然保留） */
  report_voided: boolean
  /** 这次出具写进 COA 的流水号 */
  serial_no?: string | null
}

/** 一份登记在记录「历史」里的一条修改记录（登记/编辑/作废）；出具与重开看生成留档。 */
export type CoaReportLog = Pick<
  QaOperationLog,
  'id' | 'created_at' | 'actor_id' | 'actor_name' | 'action' | 'old_value' | 'new_value' | 'extra'
>

/**
 * 验证结论：
 * identical=与留档字节一致；content_match=字节不同但文字全同（被重新保存过）；
 * altered=有位置对不上；no_record=系统没有这个批号的生成记录。
 */
export type CoaVerifyVerdict = 'identical' | 'content_match' | 'altered' | 'no_record'

/** 比对范围：bytes=只比了哈希；full_text=全部文字；written_only=留档原件已不在，只比了系统写入的位置。 */
export type CoaVerifyScope = 'bytes' | 'full_text' | 'written_only' | null

/** 一个系统写入位置的比对结果。 */
export interface CoaVerifySlot {
  field: string
  label: string
  item: boolean
  sid: string
  mode: 'replace' | 'inplace'
  /** 系统原件里写入的文字 */
  expected: string
  /** 上传文件里同一位置的文字；文件里找不到这一位时为 null */
  actual: string | null
  status: 'match' | 'differs' | 'context_differs' | 'missing_position'
}

/** 系统没写入的位置上的差异。 */
export interface CoaVerifyDifference {
  where: '正文' | '页眉' | '页脚'
  sid: string
  expected: string | null
  actual: string | null
  status: 'differs' | 'missing_position' | 'added'
}

export interface CoaVerifyResult {
  verdict: CoaVerifyVerdict
  uploaded_sha256: string
  /** 对上的那条留档；没有生成记录时为 null */
  record: CoaRenderRecord | null
  /** 同一份报告其余次的生成记录（旧版） */
  other_records: CoaRenderRecord[]
  matched_by: 'sha256' | 'batch_no' | 'report_id' | null
  scope: CoaVerifyScope
  /** 指定了报告比对时的报告 */
  report: { id: string; batch_no: string } | null
  slots: CoaVerifySlot[]
  other_differences: CoaVerifyDifference[]
  compared: number
  /** 对不上的处数（含系统没写入的位置） */
  differing: number
  /** 系统写入的位置里，文件中找不到的处数 */
  unresolved: number
}

// ─────────────────────── 校验报告（扫描件对照客户标准） ───────────────────────

/**
 * 校验总览：
 * passed=没有问题；issues=有确定的问题；review=没有确定问题但有要人工核对的；
 * unmatched=没对上客户标准（等人选）；failed=没校验成（文件读不了、识别失败等）。
 */
export type CoaScanVerifyStatus = 'passed' | 'issues' | 'review' | 'unmatched' | 'failed'

/** 一格的判定：pass / fail / review；检测项目另有 missing=标准有 COA 没有、
 *  unaligned=名称对不上未能自动对应、extra=COA 有标准没有（仅告知）。 */
export type CoaScanCheckStatus = 'pass' | 'fail' | 'review' | 'missing' | 'unaligned' | 'extra'

export type CoaScanSeverity = 'fail' | 'review' | 'info'

export type CoaScanSection = 'report' | 'batch' | 'result' | 'conclusion' | 'signature'

export interface CoaScanFinding {
  severity: CoaScanSeverity
  section: CoaScanSection
  message: string
}

export interface CoaScanFieldCheck {
  key: string
  label: string
  /** COA 上识别到的值 */
  value: string
  status: CoaScanCheckStatus
  message: string | null
}

export interface CoaScanItemCheck {
  /** 标准项目 id；标准外项目为 null */
  item_id: string | null
  name: string
  spec_text: string | null
  unit: string | null
  /** COA 上识别到的结果（补回单位后的显示文字） */
  recognized: string | null
  status: CoaScanCheckStatus
  message: string | null
  /** 对齐置信度：exact=中英一致；name=中文名一致；english=英文名一致；loose=去序号前缀后中文名一致 */
  confidence: 'exact' | 'name' | 'english' | 'loose' | null
}

/** 签字栏里的一格（多模态看图结果）：status=有没有笔迹；content_type=写的内容像什么 */
export interface CoaScanSignCell {
  status: 'filled' | 'blank' | 'unclear'
  content_type: 'name' | 'date' | 'other' | 'none'
  text: string
}

export interface CoaScanSignRow {
  role: string
  signature: CoaScanSignCell
  date: CoaScanSignCell
  status: CoaScanCheckStatus
  message: string | null
}

/** 客户标准 + 所属产品（未匹配时的候选清单用） */
export type CoaScanStandardOption = CoaStandard & {
  product_code?: string | null
  product_name?: string | null
}

export interface CoaScanVerifyResult {
  filename: string
  status: CoaScanVerifyStatus
  /** status=failed 时的原因 */
  error: string | null
  page_count: number
  /** OCR 没识别完整、改由多模态整页转写的页（1 起）：这些页的数字要逐项核对 */
  fallback_pages: number[]
  report: {
    report_no: string | null
    serial_no: string | null
    batch_no: string | null
    product: string | null
  } | null
  /** 自动匹配到或指定的客户标准 */
  standard: CoaScanStandardOption | null
  /** status=unmatched 时的候选 */
  standard_candidates: CoaScanStandardOption[]
  fields: CoaScanFieldCheck[]
  items: CoaScanItemCheck[]
  conclusion: { text: string | null; status: CoaScanCheckStatus; message: string | null } | null
  /** found=false：没能识别出签字栏（看图失败或确实没有），rows 为空 */
  signature: { page: number | null; found: boolean; rows: CoaScanSignRow[] } | null
  findings: CoaScanFinding[]
  counts: { fail: number; review: number; info: number }
  elapsed_ms: number
}
