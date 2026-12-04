// quality 模块 Server Action 的 HTTP 封装（仅服务端使用；本文件不带 'use server'）。
//
// 约定：一律返回 ActionResult、不 throw。生产构建下 action 抛出的错误会被脱敏成通用文案，
// 用户看不到后端给的真实原因（如「批号已存在」）；失败原因在这里从响应体里解析好带回来。
import { getServerToken, getImpersonateToken } from '@/lib/auth'
import { formatApiErrorMessage } from '@/lib/http-client'
import { getErrMsg } from '@/lib/quality/error'
import type { ActionResult } from '@/types/quality'

const API_BASE_URL = process.env.API_BASE_URL || 'http://localhost:8000'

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

/** 转发用户的登录态与代理身份。不设 Content-Type：JSON 请求由 doFetch 按需补，文件上传不能有。 */
async function authHeaders(): Promise<Record<string, string>> {
  const headers: Record<string, string> = {}
  const token = await getServerToken()
  if (token) headers['Authorization'] = `Bearer ${token}`
  const impToken = await getImpersonateToken()
  if (impToken) headers['Cookie'] = `impersonate_token=${impToken}`
  return headers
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

/** 发请求；成功给 Response，失败给已解析好的文案。 */
async function doFetch(path: string, options: QualityFetchOptions): Promise<Response | string> {
  try {
    const method = options.method ?? 'GET'
    const headers = await authHeaders()
    const init: RequestInit = { method, headers }
    if (method === 'GET') init.cache = 'no-store'
    if (options.json !== undefined) {
      headers['Content-Type'] = 'application/json'
      init.body = JSON.stringify(options.json)
    } else if (options.body !== undefined) {
      init.body = options.body
    }
    const res = await fetch(`${API_BASE_URL}${path}`, init)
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
