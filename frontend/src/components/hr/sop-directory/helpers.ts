// SOP 目录页面里的几个纯函数：错误文案、过时编号拆分、日期显示。

/** 读接口抛出来的错误给的用户可读文案 */
export function errText(err: unknown, fallback: string) {
  return err instanceof Error && err.message ? err.message : fallback
}

/** 登记过时编号的输入框 → 编号列表：换行、逗号、顿号、分号、空格都算分隔，去重、去空 */
export function splitNumbers(text: string): string[] {
  const parts = text.split(/[\s,，、;；]+/).map((part) => part.trim())
  return [...new Set(parts.filter(Boolean))]
}

/** ISO 日期 → 2026-06-05；没有日期显示「—」 */
export function formatDate(value: string | null | undefined) {
  return value ? value.slice(0, 10) : '—'
}
