// 登录后回跳原页（L2-02）：原地址只接受站内相对路径。
// proxy（未登录跳转）、登录页、auth/callback、http-client 的 401 跳转共用这一条规则；
// 后端 /auth/login 与 /auth/callback 各自还有一道同样的校验，三道任一不过都落回默认页。

export const MAX_NEXT_LENGTH = 256

/** 站内相对路径校验：以 `/` 开头、不含 `//`（协议相对跳外站）、不含 `\`（浏览器会把 `/\evil.com` 当协议相对）、长度有上限。 */
export function safeNextPath(raw: string | null | undefined): string | null {
  if (!raw) return null
  if (!raw.startsWith('/')) return null
  if (raw.includes('//')) return null
  if (raw.includes('\\')) return null
  if (raw.length > MAX_NEXT_LENGTH) return null
  return raw
}

/** 用当前地址拼登录跳转链接；当前地址不安全时不带 next（照旧回默认页）。 */
export function buildLoginHref(currentPath: string): string {
  const next = safeNextPath(currentPath)
  return next ? `/login?next=${encodeURIComponent(next)}` : '/login'
}
