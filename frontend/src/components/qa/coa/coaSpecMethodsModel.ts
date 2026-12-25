// 客户标准「检验方法 SOP 号」列的纯逻辑：草稿怎么来、保存时提交哪些项目。
// 只依赖类型，可以用 Node 直接跑用例。
import type {
  CoaMethodCodes,
  CoaSpecMethodProposal,
  CoaSpecMethodsSave,
  CoaStandardItem,
} from '@/types/qa'

type ProposalRow = CoaSpecMethodProposal['rows'][number]

/** 对齐、保存只认项目的 id 和已保存的编号（标准详情里的项目就够用）。 */
type StoredItem = Pick<CoaStandardItem, 'id' | 'method_codes'>

/** 对齐提案里一行的来源说明：这个编号是按什么对出来的，给人核对用。 */
export interface SpecMethodNote {
  source: 'name' | 'ai'
  /** 对到质量标准里的哪几行（项目名） */
  spec_names: string[]
}

/** 编辑中的草稿：codes = 各项目将要保存的编号（每项都有，没填的是空数组）。 */
export interface SpecMethodsDraft {
  codes: Record<string, string[]>
  /** 这批编号按质量标准的哪个版本填的；没有质量标准为 null */
  specVersionId: string | null
  /** AI 填入带来的来源说明；手工编辑没有 */
  notes: Record<string, SpecMethodNote> | null
  /** AI 填入覆盖全部项目，保存时整批提交（没对上的也记成「对过、没有」）；手工编辑只提交改过的 */
  whole: boolean
}

function normalize(codes: readonly string[]): string {
  return codes
    .map((code) => code.trim().toUpperCase())
    .filter(Boolean)
    .sort()
    .join('|')
}

/** 草稿里的编号和已保存的是否一样：忽略大小写、首尾空白、顺序。 */
export function sameCodes(stored: CoaMethodCodes, draft: readonly string[]): boolean {
  return normalize(stored ?? []) === normalize(draft)
}

export function filledCount(codes: Record<string, readonly string[]>): number {
  return Object.values(codes).filter((values) => values.some((value) => value.trim())).length
}

/** 点「编辑」：从已保存的值起一份草稿，只提交改过的项目。 */
export function draftFromStored(
  items: readonly StoredItem[],
  specVersionId: string | null,
): SpecMethodsDraft {
  return {
    codes: Object.fromEntries(items.map((item) => [item.id, [...(item.method_codes ?? [])]])),
    specVersionId,
    notes: null,
    whole: false,
  }
}

/** 点「AI 填入」：用对齐提案起一份草稿，保存时整批提交。没对上的项目留空。 */
export function draftFromProposal(proposal: CoaSpecMethodProposal): SpecMethodsDraft {
  return {
    codes: Object.fromEntries(
      proposal.rows.map((row) => [row.item_id, [...(row.method_codes ?? [])]]),
    ),
    specVersionId: proposal.spec_version_id,
    notes: Object.fromEntries(
      proposal.rows
        .filter(
          (row): row is ProposalRow & { source: 'name' | 'ai' } => row.source !== null,
        )
        .map((row) => [row.item_id, { source: row.source, spec_names: row.spec_names }]),
    ),
    whole: true,
  }
}

/** 手工编辑时改过的项目数（决定「保存」能不能点、提示有几处未保存）。 */
export function changedCount(draft: SpecMethodsDraft, items: readonly StoredItem[]): number {
  return items.filter((item) => !sameCodes(item.method_codes, draft.codes[item.id] ?? [])).length
}

/** 保存时提交的载荷：AI 填入的整批提交，手工编辑的只提交改过的项目。 */
export function savePayload(
  draft: SpecMethodsDraft,
  items: readonly StoredItem[],
): CoaSpecMethodsSave {
  return {
    spec_version_id: draft.specVersionId,
    items: items
      .filter(
        (item) => draft.whole || !sameCodes(item.method_codes, draft.codes[item.id] ?? []),
      )
      .map((item) => ({ item_id: item.id, method_codes: [...(draft.codes[item.id] ?? [])] })),
  }
}

/** AI 填入后的一句话结果：按项目名对上几项、AI 对上几项、没对上几项。 */
export function alignSummary(proposal: CoaSpecMethodProposal): string {
  const unfilled = proposal.rows.length - proposal.name_matched - proposal.ai_matched
  const parts = [`${proposal.name_matched} 项按项目名对上`, `${proposal.ai_matched} 项 AI 对上`]
  return `已填入：${parts.join('，')}${unfilled > 0 ? `，${unfilled} 项没对上` : ''}`
}
