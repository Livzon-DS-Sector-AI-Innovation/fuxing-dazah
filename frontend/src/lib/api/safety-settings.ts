import { apiGet, apiPut } from '@/lib/http-client'
import type { SafetySettingsView } from '@/types/safety'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const SETTINGS_URL = `${API_BASE}/api/v1/safety/settings`

/** 模块设置（values/descriptions/meta/运行状态；L4-06 设置页完全由它驱动） */
export async function fetchSafetySettings(): Promise<SafetySettingsView> {
  return apiGet<SafetySettingsView>(SETTINGS_URL)
}

/** 只提交改动项：后端逐键留痕，返回保存后的 values */
export async function updateSafetySettings(
  changed: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const body = { ...changed }
  return apiPut<{ values: Record<string, unknown> }>(SETTINGS_URL, body).then(
    (res) => res.values,
  )
}
