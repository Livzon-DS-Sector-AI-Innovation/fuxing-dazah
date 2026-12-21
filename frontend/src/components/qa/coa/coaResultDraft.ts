/** 检测结果格的草稿逻辑：形态（数值 / 文字）与落库值怎么从输入原文推出来。纯函数，Node 可直跑。 */

import type { CoaValueInput, CoaValueType } from '@/types/qa'

export type CoaResultMode = 'num' | 'text'

/** 结果草稿：mode=输入框当前形态，raw=输入框原文（唯一真值，解析只发生在落库形态上）；
 * num/text=落库形态——未改动的编辑基值原样回传，不给历史报告无声改写。 */
export interface CoaResultDraft {
  mode: CoaResultMode
  raw: string
  num: number | null
  text: string | null
  /** 文字形态是敲了非数值内容自动转过来的（不是人选的）：内容改回数值就跳回数值形态 */
  autoText?: boolean
}

/** 数值，以及敲到一半的数值（"4." "-" "1e-5"）；空串不算。 */
const NUMERIC_LIKE = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d*)?$/

function toNum(raw: string): number | null {
  return NUMERIC_LIKE.test(raw) && Number.isFinite(Number(raw)) ? Number(raw) : null
}

/** 落库值 → 草稿（编辑回填 / 导入识别值）。有数值即数值形态；原文优先取文字影子，
 * 保留 4.50 这类有效位。 */
export function toResultDraft(value: {
  value_num: number | null
  value_text: string | null
}): CoaResultDraft {
  if (value.value_num != null) {
    return {
      mode: 'num',
      raw: value.value_text || String(value.value_num),
      num: value.value_num,
      text: value.value_text,
    }
  }
  return { mode: 'text', raw: value.value_text ?? '', num: null, text: value.value_text }
}

/** 按项目类型建空草稿：数值型项目默认数值形态（模板已声明类型，不必逐行切换）。 */
export function emptyResultDraft(valueType: CoaValueType): CoaResultDraft {
  return { mode: valueType === 'number' ? 'num' : 'text', raw: '', num: null, text: null }
}

/** 输入框改动。数值形态下清空仍是数值形态；敲入非数值内容（如 <0.20）自动转为文字形态，
 *  改回数值后自动跳回——误敲了标点不必再手动切回来。
 *  人选的文字形态、文字型项目、历史文字值都不会自动跳，那是明确的选择。 */
export function editResultDraft(draft: CoaResultDraft, raw: string): CoaResultDraft {
  const trimmed = raw.trim()
  // 数值出身的草稿：本来就是数值形态，或是敲了非数值内容被自动转成文字的
  const numericOrigin = draft.mode === 'num' || draft.autoText === true
  const numeric = NUMERIC_LIKE.test(trimmed)
  // 清空：数值出身的回到数值形态（人正在重敲）
  if (!trimmed) return { mode: numericOrigin ? 'num' : 'text', raw: '', num: null, text: null }
  if (numericOrigin && numeric) {
    return { mode: 'num', raw, num: toNum(trimmed), text: raw }
  }
  return {
    mode: 'text',
    raw,
    num: null,
    text: raw,
    ...(numericOrigin ? { autoText: true } : {}),
  }
}

/** 切换形态。转文字保留已敲内容（挪到前面补个 < 即可）；转数值能解析的照单全收，
 * 解析不了的（"符合规定"）清空。人工切换是明确的选择：出来的草稿不带自动转换标记。 */
export function switchResultMode(draft: CoaResultDraft, mode: CoaResultMode): CoaResultDraft {
  if (mode === draft.mode) return draft
  if (mode === 'text') return { mode, raw: draft.raw, num: null, text: draft.raw }
  const num = toNum(draft.raw.trim())
  return num == null ? emptyResultDraft('number') : { mode, raw: draft.raw, num, text: draft.raw }
}

/** 草稿 → 载荷；空结果不落（未填即留空）。 */
export function draftToValueInput(item_id: string, draft: CoaResultDraft): CoaValueInput | null {
  if (!draft.raw.trim()) return null
  return { item_id, value_num: draft.num, value_text: draft.text?.trim() || null }
}
