/**
 * 质量标准结构化数据的前端模型：行集 ↔ 落库结构、说明字段的扁平化、保存前校验。
 * 纯函数、不依赖组件库，导入抽屉与详情面板共用，也便于直接跑用例。
 */
import type { QaSpecificationItem, QaSpecificationStructure } from '@/types/qa'

/** 编辑行：结构化项目 + 本地行键（增删、排序后仍能稳定定位）+ 该行的核对提示。 */
export interface QaSpecItemRow extends QaSpecificationItem {
  key: string
  /** 复判给出的逐行提示（串列、方法编号对不上等）；跟着行走，排序后不串位 */
  flag?: string
}

let rowSeq = 0

function flagKey(item: QaSpecificationItem, index: number): string {
  return String(item.row_no ?? index + 1)
}

export function toSpecRows(
  items: QaSpecificationItem[] | null | undefined,
  rowFlags?: Record<string, string>,
): QaSpecItemRow[] {
  return (items ?? []).map((item, index) => {
    const flag = rowFlags?.[flagKey(item, index)]
    return { ...item, key: `spec-${index}-${(rowSeq += 1)}`, ...(flag ? { flag } : {}) }
  })
}

/** 读态行键取行序：每次渲染重建行对象也不会让表格整片重挂载。 */
export function readOnlySpecRows(items: QaSpecificationItem[] | null | undefined): QaSpecItemRow[] {
  return (items ?? []).map((item, index) => ({ ...item, key: String(index) }))
}

export function newSpecRow(): QaSpecItemRow {
  return { key: `spec-new-${(rowSeq += 1)}`, name_cn: '', method_code: '' }
}

const optional = (value: string | null | undefined): string | null =>
  value?.trim() ? value.trim() : null

/** 行集 → 落库形态：去掉行键与提示，行号按行序重排，方法编号转大写。 */
export function rowsToSpecItems(rows: QaSpecItemRow[]): QaSpecificationItem[] {
  return rows.map((row, index) => ({
    row_no: index + 1,
    seq: optional(row.seq),
    name_cn: optional(row.name_cn),
    name_en: optional(row.name_en),
    method_code: optional(row.method_code)?.toUpperCase() ?? null,
    method_source: optional(row.method_source),
  }))
}

/** 校验：返回首个问题的提示，全部合法返回 null。方法编号的写法只标黄不拦，与后端同口径。 */
export function validateSpecRows(rows: QaSpecItemRow[]): string | null {
  const blank = rows.find((row) => !row.name_cn?.trim() && !row.method_code?.trim())
  return blank ? `第 ${rows.indexOf(blank) + 1} 行既没有项目名也没有方法编号，请填写或删除` : null
}

export type SpecInfoKey =
  | 'title_en'
  | 'effective_date'
  | 'issuing_department'
  | 'generic_name'
  | 'generic_name_en'
  | 'cas_no'
  | 'product_codes'
  | 'product_symbols'
  | 'storage'
  | 'shelf_life'
  | 'remark'

/** 说明性字段扁平成一张字符串表：导入核对与详情编辑共用一套输入。 */
export type QaSpecInfo = Record<SpecInfoKey, string>

export interface SpecInfoField {
  key: SpecInfoKey
  label: string
  /** 长句、备注通栏 */
  wide?: boolean
  /** 原文是多值（产品代码可多个），编辑时用顿号分隔 */
  list?: boolean
  kind?: 'date'
  multiline?: boolean
}

/** 质量标准的说明性字段（文件信息 + 产品信息 + 备注）。
 *  编号、版本、标题是台账身份，不在这里——它们跟台账走。 */
export const SPEC_INFO_FIELDS: readonly SpecInfoField[] = [
  { key: 'title_en', label: '英文标题', wide: true },
  { key: 'effective_date', label: '生效日期', kind: 'date' },
  { key: 'issuing_department', label: '颁发部门' },
  { key: 'generic_name', label: '通用名' },
  { key: 'generic_name_en', label: '通用名（英文）' },
  { key: 'cas_no', label: 'CAS 号' },
  { key: 'product_codes', label: '产品代码', list: true },
  { key: 'product_symbols', label: '产品代号', list: true },
  { key: 'storage', label: '储存条件', wide: true },
  { key: 'shelf_life', label: '有效期' },
  { key: 'remark', label: '备注', wide: true, multiline: true },
]

/** 读态事实行只列有业务含义的几项；英文标题、备注另有位置。 */
export const SPEC_FACT_KEYS: readonly SpecInfoKey[] = [
  'effective_date',
  'issuing_department',
  'generic_name',
  'cas_no',
  'product_codes',
  'product_symbols',
  'storage',
  'shelf_life',
]

const LIST_SPLIT_RE = /[、,，;；\s]+/

const DEPT_NAME_TAIL_RE = /[（(][^（）()]*[）)]$/

const compactName = (value: string | null | undefined): string => (value ?? '').replace(/\s+/g, '').toUpperCase()

/** 飞书部门名常在尾部带括号后缀（「质量保证部（QA部）」），去掉后缀再和页眉的颁发部门比。 */
const deptBaseName = (name: string): string => compactName(name).replace(DEPT_NAME_TAIL_RE, '')

export interface DepartmentMatch<T> {
  /** 唯一命中时才有值；没命中或命中多个都留给人工选 */
  department?: T
  candidates: number
}

/** 页眉的「颁发部门」→ 飞书部门：全等，或飞书名去掉尾部括号后缀后相等。 */
export function matchIssuingDepartment<T extends { name: string }>(
  departments: readonly T[],
  issuing: string | null | undefined,
): DepartmentMatch<T> {
  const wanted = compactName(issuing)
  if (!wanted) return { candidates: 0 }
  const hits = departments.filter((item) => {
    const full = compactName(item.name)
    return full === wanted || deptBaseName(item.name) === wanted
  })
  if (hits.length !== 1) return { candidates: hits.length }
  return { department: hits[0], candidates: 1 }
}

const text = (value: string | null | undefined): string => (value?.trim() ? value.trim() : '')

export function specInfoOf(data: QaSpecificationStructure | null | undefined): QaSpecInfo {
  const file = data?.file
  const product = data?.product
  return {
    title_en: text(file?.title_en),
    effective_date: text(file?.effective_date),
    issuing_department: text(file?.issuing_department),
    generic_name: text(product?.generic_name),
    generic_name_en: text(product?.generic_name_en),
    cas_no: text(product?.cas_no),
    product_codes: (product?.product_codes ?? []).join('、'),
    product_symbols: (product?.product_symbols ?? []).join('、'),
    storage: text(product?.storage),
    shelf_life: text(product?.shelf_life),
    remark: text(file?.remark),
  }
}

/** 说明字段 + 台账身份 + 项目行 → 落库结构。上下限与单位由后端按合格标准原文重算。 */
export function specStructureOf(
  info: QaSpecInfo,
  ledger: {
    document_no: string
    document_no_full?: string | null
    version_label: string
    title: string
  },
  items: QaSpecificationItem[],
  meta?: QaSpecificationStructure['meta'],
): QaSpecificationStructure {
  return {
    kind: 'specification',
    schema_version: 1,
    file: {
      document_no: ledger.document_no,
      document_no_full: ledger.document_no_full ?? null,
      version: ledger.version_label,
      title: ledger.title,
      title_en: optional(info.title_en),
      effective_date: optional(info.effective_date),
      issuing_department: optional(info.issuing_department),
      remark: optional(info.remark),
    },
    product: {
      generic_name: optional(info.generic_name),
      generic_name_en: optional(info.generic_name_en),
      cas_no: optional(info.cas_no),
      product_codes: info.product_codes.split(LIST_SPLIT_RE).map((part) => part.trim()).filter(Boolean),
      product_symbols: info.product_symbols.split(LIST_SPLIT_RE).map((part) => part.trim()).filter(Boolean),
      storage: optional(info.storage),
      shelf_life: optional(info.shelf_life),
    },
    items,
    ...(meta ? { meta } : {}),
  }
}
