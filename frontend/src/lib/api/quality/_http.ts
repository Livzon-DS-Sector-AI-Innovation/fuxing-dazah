'use client'

// quality 模块的 HTTP 封装（浏览器直连后端，仅客户端使用）。
//
// 约定：一律返回 ActionResult、不 throw——hooks/quality 与 lib/quality 的 unwrap 都依赖这个契约，
// 失败原因在这里从响应体里解析好带回来。模块内有整包载荷（不 pick）、纯文本、文件流、multipart
// 等多种响应与请求形态，http-client 的 apiGet/apiPost 适配不了，所以自带一层而不是走它。
import { formatApiErrorMessage } from '@/lib/http-client'
import { getErrMsg } from '@/lib/quality/error'
import type { ActionResult } from '@/types/quality'

// 浏览器优先走 Next rewrite，避免跨端口时 httpOnly auth cookie 丢失；
// 服务端调用再使用显式后端地址。
const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')

interface QualityFetchOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE' | 'PATCH'
  /** JSON 请求体：自动序列化并带 Content-Type: application/json */
  json?: unknown
  /** 原始请求体（FormData 等）：不设 Content-Type，让 fetch 自己带 multipart boundary */
  body?: BodyInit
  /** 响应体按纯文本读取（默认按 JSON 解析） */
  text?: boolean
  /** 成功时取响应体的 data 字段（后端把业务数据包在 data 里的接口） */
  pick?: 'data'
  /** 后端没给出原因时的兜底文案；传函数时可按状态码区分 */
  fallback?: string | ((status: number) => string)
}

/** 把失败响应体解析成可展示的文案；解析不了（空 body、网关的 HTML 错误页等）就用兜底文案。自己绝不抛错。 */
async function toError(res: Response, fallback?: QualityFetchOptions['fallback']): Promise<string> {
  const base = typeof fallback === 'function' ? fallback(res.status) : fallback
  let parsed: unknown = null
  try {
    const text = await res.text()
    if (text) parsed = JSON.parse(text)
  } catch {
    parsed = null
  }
  // formatApiErrorMessage 在 body 里既无 detail 也无 message 时返回「请求失败: 状态码」，这时换成更具体的兜底文案
  const generic = `请求失败: ${res.status}`
  const msg = formatApiErrorMessage(parsed, res.status)
  if (msg === generic) return base ?? msg
  // 5xx 多半是后端异常：把状态码带上，便于对着日志排查
  return res.status >= 500 ? `${msg}（HTTP ${res.status}）` : msg
}

/** 发请求；成功给 Response，失败给已解析好的文案。登录态靠 credentials 带同站 cookie（auth_token / impersonate_token）。 */
async function doFetch(path: string, options: QualityFetchOptions): Promise<Response | string> {
  try {
    const method = options.method ?? 'GET'
    const headers: Record<string, string> = {}
    const init: RequestInit = { method, headers, credentials: 'include' }
    if (method === 'GET') init.cache = 'no-store'
    if (options.json !== undefined) {
      headers['Content-Type'] = 'application/json'
      init.body = JSON.stringify(options.json)
    } else if (options.body !== undefined) {
      init.body = options.body
    }
    const res = await fetch(`${API_BASE_URL}${path}`, init)
    // 会话过期跳登录（与 http-client 同口径）：proxy 只拦页面导航，坐着的用户靠这里送回登录页
    if (typeof window !== 'undefined' && res.status === 401) {
      window.location.href = '/login'
      return '登录已过期，正在跳转...'
    }
    if (!res.ok) return await toError(res, options.fallback)
    return res
  } catch (err) {
    return getErrMsg(err)
  }
}

/** 请求后端接口并解析 JSON（或纯文本）。 */
export async function qualityFetch<T>(path: string, options: QualityFetchOptions = {}): Promise<ActionResult<T>> {
  const res = await doFetch(path, options)
  if (typeof res === 'string') return { success: false, error: res }
  try {
    const payload: unknown = options.text ? await res.text() : await res.json()
    const data = options.pick ? (payload as { data?: T } | null)?.data : payload
    return { success: true, data: data as T }
  } catch (err) {
    return { success: false, error: getErrMsg(err) }
  }
}

/** 请求返回文件流的接口（下载、导出）。 */
export async function qualityFetchBlob(path: string, options: QualityFetchOptions = {}): Promise<ActionResult<Blob>> {
  const res = await doFetch(path, options)
  if (typeof res === 'string') return { success: false, error: res }
  try {
    return { success: true, data: await res.blob() }
  } catch (err) {
    return { success: false, error: getErrMsg(err) }
  }
}
