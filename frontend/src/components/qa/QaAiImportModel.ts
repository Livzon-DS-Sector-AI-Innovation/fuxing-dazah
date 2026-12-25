/**
 * AI 导入标准文件的纯逻辑：核对区的初始值与保存载荷、哪些文件可以不经核对直接保存、
 * 文件清单的状态文案。纯函数、不依赖组件库，导入抽屉用，也便于直接跑用例。
 */
import dayjs from 'dayjs'
import type { Dayjs } from 'dayjs'
import type {
  QaAiImportConfirm,
  QaAiImportExistingLedger,
  QaAiImportPreview,
  QaDepartmentReference,
} from '@/types/qa'
import {
  matchIssuingDepartment,
  rowsToSpecItems,
  specInfoOf,
  specStructureOf,
  toSpecRows,
  validateSpecRows,
  type QaSpecInfo,
  type QaSpecItemRow,
} from './QaSpecModel'

const DATE_FORMAT = 'YYYY-MM-DD'

export interface LedgerFormValues {
  document_no: string
  version_label: string
  title: string
  effective_date?: Dayjs | null
  department_id?: string
}

/** 核对区的编辑状态，挂在导入条目上：切到别的文件再切回来不丢。 */
export interface SpecReview {
  form: LedgerFormValues
  info: QaSpecInfo
  rows: QaSpecItemRow[]
  /** 保存后设为现行版本 */
  makeCurrent: boolean
}

/** 导入队列里的一份文件及其全部状态。 */
export interface SpecImportEntry {
  id: string
  file: File
  status: 'parsing' | 'ready' | 'failed' | 'saved'
  preview: QaAiImportPreview | null
  /** 提取失败的原因（failed），或上次保存没成功的原因（ready） */
  error?: string
  /** 核对区的编辑状态（ready） */
  review?: SpecReview
  /** 登记成功后的台账 id 与标题：收尾时打开它的详情 */
  documentId?: string
  savedTitle?: string
}

/** 与台账登记弹窗同口径：责任部门存飞书部门 ID（没有才是引用 ID） */
export const departmentValue = (item: QaDepartmentReference) => item.feishu_department_id || item.id

const sameCode = (left: string, right: string) => left.trim().toUpperCase() === right.trim().toUpperCase()

const text = (value: string | null | undefined): string => value?.trim() ?? ''

export function initialReview(preview: QaAiImportPreview, departments: readonly QaDepartmentReference[]): SpecReview {
  const { draft, existing } = preview
  // 页眉的「颁发部门」多半就是责任部门：按名称在飞书部门里预选（尾部的「（QA部）」这类后缀不算差异）
  const issuing = matchIssuingDepartment(departments, draft.file.issuing_department).department
  return {
    form: {
      document_no: draft.file.document_no ?? '',
      version_label: draft.file.version ?? '',
      title: existing?.title ?? draft.file.title ?? '',
      effective_date: draft.file.effective_date ? dayjs(draft.file.effective_date) : null,
      department_id: existing
        ? existing.responsible_department_id ?? undefined
        : issuing
          ? departmentValue(issuing)
          : undefined,
    },
    info: specInfoOf(draft),
    rows: toSpecRows(draft.items, preview.row_flags),
    // 新台账（或台账还没有现行版本）默认设为现行；已有现行版本时不抢，要换由人勾
    makeCurrent: !existing?.current_version_label,
  }
}

export interface LedgerState {
  /** 同编号台账那几条提示是否适用：编号被动过就以保存时的后端校验为准 */
  existingApplies: boolean
  /** 同编号已登记为其他文件类型 */
  typeConflict: boolean
  /** 同编号下版本号已登记 */
  versionTaken: boolean
  /** 要追加版本的已登记台账：标题、责任部门沿用原值 */
  reuseExisting: QaAiImportExistingLedger | null
  /** 它现在的现行版本号 */
  currentLabel: string | null | undefined
}

export function ledgerStateOf(preview: QaAiImportPreview, form: LedgerFormValues): LedgerState {
  const { existing } = preview
  // 同编号台账是按提取到的编号查的；编号被动过就以保存时的后端校验为准，这里不再下结论
  const existingApplies = Boolean(existing) && sameCode(form.document_no ?? '', preview.draft.file.document_no ?? '')
  const versionTaken = Boolean(
    existingApplies && existing?.version_labels.some((label) => sameCode(label, form.version_label ?? '')),
  )
  return {
    existingApplies,
    typeConflict: Boolean(existingApplies && existing && existing.document_type_id !== preview.document_type.id),
    versionTaken,
    reuseExisting: existingApplies ? existing : null,
    currentLabel: existingApplies ? existing?.current_version_label : undefined,
  }
}

export type ConfirmResult = { ok: true; confirm: QaAiImportConfirm } | { ok: false; problem: string }

/**
 * 核对区当前内容 → 保存载荷。返回 problem 的是保存前的拦截项（单份保存时提示、一键保存时排除）：
 * 类型冲突、版本号已登记、既没项目名也没方法编号的空行、文件编号 / 版本号 / 标题没填。
 * 后端对没提取到编号、版本号、标题不给核对提示，所以这三项在这里补上。
 */
export function buildConfirm(
  preview: QaAiImportPreview,
  review: SpecReview,
  departments: readonly QaDepartmentReference[],
  canSetCurrent: boolean,
): ConfirmResult {
  const { draft } = preview
  const { form, info, rows } = review
  const state = ledgerStateOf(preview, form)
  const documentNo = text(form.document_no)
  const versionLabel = text(form.version_label)
  if (state.typeConflict) {
    return { ok: false, problem: `编号 ${documentNo} 已登记为其他文件类型，不能按「${preview.document_type.name}」导入` }
  }
  if (state.versionTaken) return { ok: false, problem: `版本号 ${versionLabel} 已登记，请换一个版本号` }
  const blank = validateSpecRows(rows)
  if (blank) return { ok: false, problem: blank }
  const title = state.reuseExisting ? state.reuseExisting.title : text(form.title)
  if (!documentNo || !versionLabel || !title) {
    return { ok: false, problem: '文件编号、版本号、标题都要有值才能登记' }
  }
  const departmentId = state.reuseExisting
    ? state.reuseExisting.responsible_department_id
    : form.department_id ?? null
  const department = departments.find((item) => departmentValue(item) === departmentId)
  return {
    ok: true,
    confirm: {
      document_type_id: preview.document_type.id,
      document_no: documentNo,
      title,
      version_label: versionLabel,
      responsible_department_id: departmentId,
      responsible_department_name_snapshot: state.reuseExisting
        ? state.reuseExisting.responsible_department_name_snapshot
        : department?.name ?? null,
      set_current: canSetCurrent && review.makeCurrent,
      structure: specStructureOf(
        { ...info, effective_date: form.effective_date ? form.effective_date.format(DATE_FORMAT) : '' },
        { document_no: documentNo, document_no_full: draft.file.document_no_full, version_label: versionLabel, title },
        rowsToSpecItems(rows),
        draft.meta,
      ),
    },
  }
}

/** 系统对这份草稿提过醒：整份的核对提示，或标黄的检验项目行。 */
export function needsReview(preview: QaAiImportPreview, review: SpecReview): boolean {
  return preview.review_flags.length > 0 || review.rows.some((row) => Boolean(row.flag))
}

/** 可以不经核对直接保存：系统没提过醒，也没有保存前的拦截项。 */
export function bulkSavable(
  preview: QaAiImportPreview,
  review: SpecReview,
  departments: readonly QaDepartmentReference[],
  canSetCurrent: boolean,
): boolean {
  return !needsReview(preview, review) && buildConfirm(preview, review, departments, canSetCurrent).ok
}

/** 登记完一份后去哪：沿清单顺序找下一份还没登记的（能核对的优先，其次提取中的），到末尾绕回开头。 */
export function nextTodo<T extends Pick<SpecImportEntry, 'id' | 'status'>>(
  entries: readonly T[],
  fromId: string | null,
): T | null {
  const index = entries.findIndex((entry) => entry.id === fromId)
  const rest = index < 0 ? [...entries] : [...entries.slice(index + 1), ...entries.slice(0, index)]
  const pending = rest.filter((entry) => entry.status === 'ready' || entry.status === 'parsing')
  return pending.find((entry) => entry.status === 'ready') ?? pending[0] ?? null
}

export interface RailStatus {
  text: string
  /** 完整原因，放在 title 里 */
  detail?: string
  tone: '' | 'warn' | 'error'
}

/** 文件清单每个文件第二行的状态：这份文件现在卡在哪。 */
export function railStatusOf(entry: SpecImportEntry): RailStatus {
  if (entry.status === 'parsing') return { text: '提取中…', tone: '' }
  if (entry.status === 'failed') return { text: '未导入', detail: entry.error, tone: 'error' }
  const count = entry.review?.rows.length ?? 0
  if (entry.status === 'saved') return { text: `已登记 · ${count} 项`, tone: '' }
  if (entry.error) return { text: '没保存成', detail: entry.error, tone: 'error' }
  if (entry.preview && entry.review && needsReview(entry.preview, entry.review)) {
    const places = entry.preview.review_flags.length + entry.review.rows.filter((row) => row.flag).length
    return { text: places > 0 ? `需核对 · ${places} 处` : '需核对', tone: 'warn' }
  }
  return { text: `无需核对 · ${count} 项`, tone: '' }
}
