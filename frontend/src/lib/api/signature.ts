'use client'

import { apiDelete, apiFetchPaginated } from '@/lib/http-client'
import type { BusinessSignature } from '@/types/signature'

// 浏览器优先走 Next rewrite，避免跨端口 / 跨域时 httpOnly auth cookie 丢失；
// 服务端调用再使用显式后端地址（与 lib/api/feedback.ts 同口径）。
const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const BASE = `${API_BASE}/api/v1/signature-requests`

/** React Query 键：刷新列表统一失效 all。 */
export const signatureKeys = {
  all: ['signature'] as const,
  mine: (params: { page: number; page_size: number }) => ['signature', 'mine', params] as const,
}

export interface SignaturePageParams {
  page: number
  page_size: number
}

/** 我发起的签字（全部业务，最新在前）。待签署的记录由后端在查询时向签字服务刷新。 */
export function fetchMySignatures(params: SignaturePageParams) {
  const qs = new URLSearchParams({ page: String(params.page), page_size: String(params.page_size) })
  return apiFetchPaginated<BusinessSignature>(`${BASE}/mine?${qs.toString()}`)
}

/** 撤销我发起的一条待签署签字：签署链接立即失效、不能恢复。只有发起人本人能撤。 */
export async function revokeMySignature(token: string): Promise<void> {
  await apiDelete(`${BASE}/mine/${encodeURIComponent(token)}`)
}

/** 签名图直连后端读取，靠 auth_token cookie 鉴权（与系统反馈的截图同法），可直接作 <img src>。 */
export function mySignatureImageUrl(token: string): string {
  return `${BASE}/mine/${encodeURIComponent(token)}/signature.png`
}
