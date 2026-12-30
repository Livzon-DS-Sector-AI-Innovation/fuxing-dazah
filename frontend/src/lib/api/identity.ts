'use client'

import { apiGet, apiPost } from '@/lib/http-client'
import type { SmokeTestPayload, SmokeTestResult, StaffOption, User } from '@/types/user'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000'

export interface IdentityPersonnel {
  id: string
  name: string
  employee_no: string | null
  department: string | null
  avatar_url: string | null
}

// ponytail: shared helper, same pattern as qs() in production-client — extract if used in 3+ files
function qs(params: Record<string, string | number | undefined | null>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') sp.append(k, String(v))
  }
  return sp.toString()
}

export async function fetchIdentityPersonnel(params?: {
  keyword?: string
  offset?: number
  limit?: number
}): Promise<{ items: IdentityPersonnel[]; total: number }> {
  const s = qs({
    keyword: params?.keyword ?? null,
    offset: params?.offset ?? 0,
    limit: params?.limit ?? 9999,
  })
  return apiGet(`${API_BASE}/api/v1/identity/personnel?${s}`)
}

/** 当前登录用户。未登录时后端返回 401，http-client 会跳到登录页 */
export function fetchCurrentUser(): Promise<User> {
  return apiGet(`${API_BASE}/api/v1/identity/me`)
}

/**
 * 全体在职员工的工号、姓名、部门。
 * 与上面 fetchIdentityPersonnel 的区别：这个端点要求登录，移动端网关只放行它。
 */
export function fetchStaffOptions(): Promise<StaffOption[]> {
  return apiGet(`${API_BASE}/api/v1/identity/staff-options`)
}

/** 把表单发给后端做一次冒烟测试；后端原样回显，不落库 */
export function submitSmokeTest(payload: SmokeTestPayload): Promise<SmokeTestResult> {
  return apiPost(`${API_BASE}/api/v1/identity/smoke-test`, payload)
}
