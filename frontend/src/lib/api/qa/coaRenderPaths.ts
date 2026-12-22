// 生成 COA 的三个请求地址（相对 /api/v1/qa/coa）。
// 人工选了结论才带 conclusion 参数；查询串统一由一个函数拼：预检已有 dry_run，
// 再来一个参数必须用 & 接（2026-12-21 走查时第二个参数写成了 ?，后端把
// 「true?conclusion=negative」当成 dry_run 的值报 422）。
// 纯函数、只 import type：Node 可直跑用例。

import type { CoaConclusionChoice } from '@/types/qa'

const withQuery = (
  path: string,
  params: Record<string, string>,
  conclusion: CoaConclusionChoice | null | undefined
) => {
  const search = new URLSearchParams(params)
  if (conclusion) search.set('conclusion', conclusion)
  const text = search.toString()
  return text ? `${path}?${text}` : path
}

/** 预检（不出文件）：缺项、旧值泄漏、结论拦截都在这里报。 */
export const renderCheckPath = (
  reportId: string,
  conclusion: CoaConclusionChoice | null | undefined
) => withQuery(`/reports/${reportId}/render`, { dry_run: 'true' }, conclusion)

/** 生成并取回 docx。 */
export const renderDownloadPath = (
  reportId: string,
  conclusion: CoaConclusionChoice | null | undefined
) => withQuery(`/reports/${reportId}/render`, {}, conclusion)

/** 打印版 PDF（新标签页打开）。 */
export const printPath = (
  reportId: string,
  conclusion: CoaConclusionChoice | null | undefined
) => withQuery(`/reports/${reportId}/print`, {}, conclusion)
