// 生成 COA 弹窗里结论相关的纯逻辑：选项状态、理由行、文案。
// 判定与用语都来自后端（CoaRenderConclusion），这里只管「哪项能选、怎么给人看」。
// 纯函数、只 import type：Node 可直跑用例。

import type {
  CoaConclusionChoice,
  CoaConclusionReason,
  CoaRenderBlocking,
  CoaRenderConclusion,
  CoaRenderWrite,
} from '@/types/qa'

export type { CoaConclusionChoice }

/** COA 上标在超限数值前的符号（与后端 template_render.NONCONFORMING_MARK 同值）。 */
const NONCONFORMING_MARK = '@'

/** 不人工指定时的结论：系统判不符合只能出「不符合」。 */
export const autoChoice = (conclusion: Pick<CoaRenderConclusion, 'judged'>): CoaConclusionChoice =>
  conclusion.judged === 'nonconform' ? 'negative' : 'positive'

export interface ConclusionSegment {
  choice: CoaConclusionChoice
  label: string
  disabled: boolean
}

/** 结论二选一的两个选项：控件上只写「符合 / 不符合」两个短标签，整句用语在控件下面
 *  预览（见 wordingPreview）——两段中英长句并排堆在选项里，差别反而看不出来。
 *  系统判不符合时「符合」不可选。 */
export function conclusionSegments(conclusion: Pick<CoaRenderConclusion, 'judged'>): ConclusionSegment[] {
  return [
    { choice: 'positive', label: '符合', disabled: conclusion.judged === 'nonconform' },
    { choice: 'negative', label: '不符合', disabled: false },
  ]
}

/** 控件下面要写明的限制只有一种：系统判不符合，不能按「符合」出具。判符合时不写。 */
export const choiceNote = (conclusion: Pick<CoaRenderConclusion, 'judged'>): string =>
  conclusion.judged === 'nonconform' ? '系统判定为不符合，不能按「符合」出具' : ''

/** 这次会写进结论格的用语：选中的那一句，原样保留换行（一行就是 COA 上的一段）。
 *  空的说明结论格在模板里本来就没写。 */
export const wordingPreview = (
  conclusion: Pick<CoaRenderConclusion, 'positive' | 'negative'>,
  choice: CoaConclusionChoice
): string => {
  const wording = (choice === 'negative' ? conclusion.negative : conclusion.positive).trim()
  return wording || '（模板里没有写结论）'
}

/** 理由行开头的文字：超出限度的结果用 COA 上实际印出来的写法（按模板格式化、带 @，
 *  登记的 5.63% 模板取一位小数就是 @5.6%），人在纸上扫到的和这里看到的是同一个；
 *  这个项目没标注到模板里（writes 里没有它）就只显示登记值，不假称纸上有 @。
 *  否定判定词本身不加 @。 */
export function reasonLead(reason: CoaConclusionReason, writes: CoaRenderWrite[] = []): string {
  if (reason.kind !== 'limit') return reason.result
  const printed = writes
    .find((write) => write.field === `item:${reason.item_id}`)
    ?.slots.find((slot) => slot.text.startsWith(NONCONFORMING_MARK))?.text
  return printed ?? reason.result
}

export const markedCount = (
  reasons: CoaConclusionReason[],
  writes: CoaRenderWrite[] = []
): number => reasons.filter((reason) => reasonLead(reason, writes).startsWith(NONCONFORMING_MARK)).length

/** 「COA 上这 2 项数值前会加 @ 标记。」；没有可标记的就不说这句。 */
export const markCaption = (
  reasons: CoaConclusionReason[],
  writes: CoaRenderWrite[] = []
): string => {
  const count = markedCount(reasons, writes)
  return count ? `COA 上这 ${count} 项数值前会加 @ 标记。` : ''
}

/** 说明表里要不要有「结论」这一行：判不符合时结论在判定区里选，这里不再重复一行。 */
export const showCompactRow = (conclusion: CoaRenderConclusion): boolean =>
  conclusion.slot_bound && conclusion.judged !== 'nonconform'

/** 说明表的结论行能不能切换：结论位已绑、且「不符合」用语已填；不能切换就只显示用语。 */
export const canOfferSwitch = (conclusion: CoaRenderConclusion): boolean =>
  conclusion.slot_bound && Boolean(conclusion.negative)

/** 结论类拦截项的说明（后端给的话）；没有结论类拦截返回空串。 */
export const blockingMessage = (blocking: CoaRenderBlocking[]): string => {
  const hit = blocking.find((item) => item.kind === 'conclusion')
  return hit && hit.kind === 'conclusion' ? hit.message : ''
}
