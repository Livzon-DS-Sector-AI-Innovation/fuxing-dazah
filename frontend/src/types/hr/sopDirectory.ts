/**
 * SOP 目录（重制）：文件板块 / 岗位目录 / SOP 目录 / 过时文件库 / 上传导入的数据类型。
 * 与后端 hr/schemas/sop_directory.py 及 service 返回的结构一一对应。
 *
 * 两层结构：板块 = QA 文件目录的收纳单位（管理制度、物料检验…），上传自动建；
 * 岗位 = 检验员这类真岗位，勾选若干板块，文件清单 = 所挂板块文件的并集。
 */

/** 文件类型：标准文件（SOP 等）/ 记录（REC、TEM 等） */
export type SopFileType = '标准文件' | '记录'

/** 板块下文件的来源：upload=上传目录文件带入，manual=在板块下手工添加 */
export type SopItemSource = 'upload' | 'manual'

/** 过时记录的来源：upload=重新上传目录后自动识别，manual=手工登记 */
export type SopObsoleteSource = 'upload' | 'manual'

/** 文件板块：QA 文件目录的收纳单位 */
export interface SopSection {
  id: string
  department: string
  name: string
  /** 板块下的文件数 */
  item_count: number
  /** 板块下的分组数（一个适用对象一组） */
  group_count: number
}

/** 板块下的一份文件（板块与 SOP 主数据的关联） */
export interface SopSectionItem {
  id: string
  subject: string | null
  variant: string | null
  source: SopItemSource
  sort_order: number
  sop_document_id: string
  sop_number: string
  file_name: string
  file_name_en: string | null
  file_type: SopFileType | null
  version: string | null
  /** ISO 日期 */
  effective_date: string | null
}

/** 板块下的一组文件：一份上传的目录（同一适用对象 + 后缀），或手工添加的那一组 */
export interface SopSectionGroup {
  subject: string | null
  variant: string | null
  /** 组名：适用对象（后缀）/ 未分对象 / 手工添加 */
  label: string
  /** 组里有上传带入的文件就是 upload */
  source: SopItemSource
  items: SopSectionItem[]
}

export interface SopSectionDetail {
  section: SopSection
  groups: SopSectionGroup[]
}

/** 岗位目录里的一个岗位（检验员这类真岗位） */
export interface SopPosition {
  id: string
  department: string
  name: string
  /** 勾选的板块数 */
  section_count: number
  /** 文件清单数（所挂板块文件的并集，同一份文件只算一次） */
  file_count: number
}

/** 岗位挂的一个板块（详情里用） */
export interface SopPositionSectionBrief {
  id: string
  name: string
  /** 板块自身的文件数（含与其它板块重复的） */
  file_count: number
}

/** 岗位文件清单里的一组：某板块下同一适用对象的文件 */
export interface SopPositionFileGroup {
  section_id: string
  section_name: string
  subject: string | null
  variant: string | null
  /** 组名：适用对象（后缀）/ 未分对象 / 手工添加 */
  label: string
  source: SopItemSource
  items: SopSectionItem[]
}

export interface SopPositionDetail {
  position: SopPosition
  sections: SopPositionSectionBrief[]
  groups: SopPositionFileGroup[]
}

/** SOP 目录（主数据）里的一行：一个编号一行 */
export interface SopDocument {
  id: string
  sop_number: string
  file_name: string
  file_name_en: string | null
  file_type: SopFileType | null
  department: string | null
  version: string | null
  /** ISO 日期 */
  effective_date: string | null
  /** 引用它的板块数 */
  section_count: number
}

/** 过时文件库里的一条 */
export interface SopObsoleteDocument {
  id: string
  sop_number: string
  file_name: string | null
  file_name_en: string | null
  department: string | null
  version: string | null
  effective_date: string | null
  reason: string | null
  source: SopObsoleteSource
  /** ISO 时间 */
  created_at: string | null
}

export interface SopDocumentListParams {
  department?: string
  file_type?: string
  keyword?: string
  /** true=已关联板块，false=未关联板块，不传=全部 */
  linked?: boolean
  page?: number
  page_size?: number
}

export interface SopObsoleteListParams {
  department?: string
  keyword?: string
  source?: string
  page?: number
  page_size?: number
}

/** 导入结果里的一条明细：这个编号的文件原来在哪个板块哪一组、出自哪份目录文件 */
export interface SopImportEntry {
  sop_number: string
  file_name: string | null
  department?: string | null
  section?: string
  group?: string
  file?: string
}

export interface SopImportFailedFile {
  file: string
  error: string | null
}

export interface SopImportWarning {
  file: string
  message: string
}

export interface SopImportResult {
  files: number
  failed: SopImportFailedFile[]
  /** 解析出的文件条数（不含被剔除的） */
  entries: number
  linked_new: number
  documents_created: number
  documents_updated: number
  sections_created: string[]
  /** 命中过时文件库、没有入库的 */
  skipped_obsolete: SopImportEntry[]
  /** 这次重新上传后不再出现、已进过时文件库的 */
  obsoleted: SopImportEntry[]
  /** 这次重新上传后从该板块移除、但别的板块还在用的 */
  detached: SopImportEntry[]
  warnings: SopImportWarning[]
}

export interface SopObsoleteAddResult {
  requested: number
  registered: number
  already_obsolete: string[]
  /** 目录里找不到、但照样登记上的编号 */
  not_in_directory: string[]
  documents: SopImportEntry[]
  items: { sop_number: string; file_name: string | null }[]
  errors: string[]
}

export interface SopObsoleteRemoveResult {
  removed: number
  numbers: string[]
  restored_documents: number
  restored_items: number
}

/** SOP 目录写接口的结果：失败不抛错、带后端给的中文原因 */
export type SopWriteResult<T> =
  | { ok: true; data: T; message: string }
  | { ok: false; error: string }
