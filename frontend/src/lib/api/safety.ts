import { apiFetchPaginated, apiGet } from '@/lib/http-client'
import type { SafetyArchive, SafetyArchiveDetail, SafetyArchiveListParams } from '@/types/safety'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const SAFETY_BASE = `${API_BASE}/api/v1/safety`

function qs(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === '') return
    search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** 档案列表（分页，按状态 / 部门 / 当前级次 / 关键字筛选） */
export async function fetchSafetyArchives(params: SafetyArchiveListParams = {}) {
  return apiFetchPaginated<SafetyArchive>(`${SAFETY_BASE}/archives${qs({ ...params })}`)
}

/** 档案详情：主表＋三级进度＋变更记录 */
export async function fetchSafetyArchive(id: string): Promise<SafetyArchiveDetail> {
  return apiGet<SafetyArchiveDetail>(`${SAFETY_BASE}/archives/${id}`)
}
