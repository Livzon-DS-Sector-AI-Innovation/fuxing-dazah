import type { StandardDocument } from '@/types/quality'

/** 提取文本中的数字串（号码片段）。 */
function numberTokens(...texts: (string | null | undefined)[]): string[] {
  const tokens: string[] = []
  for (const t of texts) {
    if (!t) continue
    for (const m of t.matchAll(/\d+/g)) tokens.push(m[0])
  }
  return tokens
}

/** 模板路径与标准文档的号码相似度（模板号码≈SOP号码，命中多的排前）。 */
export function templateSimilarityScore(doc: StandardDocument, templatePath: string): number {
  const docTokens = numberTokens(doc.file_no, doc.product_internal_code, doc.product_code, doc.version)
  const tpTokens = numberTokens(templatePath)
  let score = 0
  for (const a of docTokens) {
    for (const b of tpTokens) {
      if (a === b) score += 10
      else if (a.includes(b) || b.includes(a)) score += 3
    }
  }
  return score
}
