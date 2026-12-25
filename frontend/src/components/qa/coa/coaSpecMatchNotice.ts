/**
 * 「质量标准检验方法」自动匹配没定到质量标准时的引导文案：说清楚卡在哪一步、下一步去哪。
 * 纯函数、不依赖组件库，可直接跑用例。
 */

// 标准码里独立的 4 位数字（HAF-3205-006 → 3205；32051 这种更长数字里的 4 位不算），
// 与后端 spec_methods 的 _DIGIT_SEGMENT_RE 同口径；前后不写环视，老内核不支持 lookbehind
const DIGIT_SEGMENT_RE = /(?:^|[^\d])(\d{4})(?![\d])/

/** 标准码里的 4 位数字段；没有就返回 null。 */
export function specDigitSegment(code: string): string | null {
  return DIGIT_SEGMENT_RE.exec(code)?.[1] ?? null
}

function containsSegment(documentNo: string, segment: string): boolean {
  return new RegExp(`(?:^|[^\\d])${segment}(?![\\d])`).test(documentNo)
}

export type SpecNoMatchKind = 'no_documents' | 'no_segment' | 'ambiguous' | 'not_imported'

/**
 * 自动匹配没定到质量标准时卡在哪一步。
 * 后端在没定到时给出候选清单：数字段命中多份时是那几份，否则是全部可选台账——
 * 拿它和标准码里的数字段一对，就能分清「对不上」是哪一种。
 */
export function classifyNoMatch(
  standardCode: string,
  candidateNos: readonly string[],
): { kind: SpecNoMatchKind; hits: string[] } {
  if (candidateNos.length === 0) return { kind: 'no_documents', hits: [] }
  const segment = specDigitSegment(standardCode)
  if (!segment) return { kind: 'no_segment', hits: [] }
  const hits = candidateNos.filter((no) => containsSegment(no, segment))
  // 恰好一份的话后端早就自动对上了，走到这里要么多份、要么一份都没有
  return hits.length > 1
    ? { kind: 'ambiguous', hits }
    : { kind: 'not_imported', hits }
}

export function specNoMatchNotice(standardCode: string, candidateNos: readonly string[]): string {
  const { kind, hits } = classifyNoMatch(standardCode, candidateNos)
  switch (kind) {
    case 'no_documents':
      return '标准文件台账里还没有可用的质量标准：先到台账用「AI 导入」导入，这里会按编号自动对上。'
    case 'no_segment':
      return `标准码「${standardCode}」里没有 4 位数字段，没法自动匹配：请在上方选一份质量标准。`
    case 'ambiguous':
      return `标准码里的 ${specDigitSegment(standardCode)} 对应多份质量标准（${hits.join('、')}），确定不了是哪一份：请在上方选一份。`
    case 'not_imported':
      return `台账里还没有编号含 ${specDigitSegment(standardCode)} 的质量标准（或它没设现行版本、已停用）：到标准文件台账用「AI 导入」导入，这里会自动对上。`
  }
}
