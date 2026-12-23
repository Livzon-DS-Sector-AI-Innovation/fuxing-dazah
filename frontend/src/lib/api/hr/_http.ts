'use client'

// hr 模块浏览器直连后端的封装（上传 / JSON / 二进制）。
//
// http-client 的 apiGet/apiPost 会把 body JSON.stringify 并强制 application/json，带不了
// multipart，所以这里用原生 fetch，文件类请求不手设 Content-Type（边界由 fetch 自动生成）。
// 登录态靠 credentials 带同站 cookie（auth_token / impersonate_token）。
// 与 actions/hr/_helpers.ts 的 fetchHrApi 同契约：成功原样返回后端信封（{ code, message, data, meta? }），
// 失败抛带中文文案的 Error——调用方的错误处理不用改。

import { extractErrorMessage } from '@/lib/hr/apiError'

// 浏览器优先走 Next rewrite，避免跨端口时 httpOnly auth cookie 丢失；
// 服务端调用再使用显式后端地址。
const API_BASE =
  (process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')) + '/api/v1'

/** 发请求：连不上或非 2xx 时抛带中文文案的 Error（优先用后端给的 message / detail）。 */
async function request(endpoint: string, errorMessage: string, init: RequestInit = {}): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`${API_BASE}${endpoint}`, { ...init, credentials: 'include' })
  } catch {
    throw new Error('网络请求失败，无法连接到后端服务')
  }
  if (!response.ok) {
    const serverMessage = await extractErrorMessage(response)
    throw new Error(serverMessage || errorMessage)
  }
  return response
}

/** JSON 请求（GET / DELETE 等不带文件体的调用）：返回后端信封（由调用方的返回类型标注推断 T）。 */
export async function fetchHrJson<T = unknown>(
  endpoint: string, errorMessage: string, init: RequestInit = {},
): Promise<T> {
  const response = await request(endpoint, errorMessage, init)
  return response.json()
}

/** 二进制请求（原件预览 / 下载）：返回 Blob。init 留给「POST 换文件」的接口（如按表单内容生成 PDF）。 */
export async function fetchHrBlob(endpoint: string, errorMessage: string, init: RequestInit = {}): Promise<Blob> {
  const response = await request(endpoint, errorMessage, init)
  return response.blob()
}

/** 上传文件：formData 整体作为请求体 POST，返回后端信封（由调用方的返回类型标注推断 T）。失败抛带中文文案的 Error（优先用后端给的 message / detail）。 */
export async function fetchHrUpload<T = unknown>(endpoint: string, formData: FormData, errorMessage: string): Promise<T> {
  const response = await request(endpoint, errorMessage, { method: 'POST', body: formData })
  return response.json()
}
