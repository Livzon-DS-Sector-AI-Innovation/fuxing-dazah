'use server'

import { revalidatePath } from 'next/cache'
import { cookies } from 'next/headers'
import type { NotificationLog, NotificationLogDeleteResult } from '@/types/hr'
import { fetchHrApi } from './_helpers'
import { API_BASE } from './_utils'

// ─── 数据管理 ───

export async function fetchDataTables(): Promise<{ data: unknown[] }> {
  const cookieStore = await cookies()
  const allCookies = cookieStore.getAll().map(c => `${c.name}=${c.value}`).join('; ')
  const res = await fetch(`${API_BASE}/hr/data-management/tables`, {
    headers: { Cookie: allCookies },
    cache: 'no-store',
  })
  const text = await res.text()
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}: ${text.slice(0, 200)}`)
  }
  try {
    return JSON.parse(text)
  } catch {
    throw new Error(`Invalid JSON response: ${text.slice(0, 200)}`)
  }
}

export async function clearDataTables(tables: string[]): Promise<{ message: string }> {
  const res = await fetchHrApi<{ message: string }>('/hr/data-management/clear', {
    method: 'POST',
    body: JSON.stringify(tables),
    errorMessage: '操作失败',
  })
  revalidatePath('/hr/settings')
  return res
}

// ─── 测试数据分类 ───

export async function fetchTestData(): Promise<{ data: { total: number; tables: { table: string; label: string; count: number }[] } }> {
  return fetchHrApi('/hr/data-management/test-data', { errorMessage: '加载测试数据分类失败' })
}

export async function clearTestData(): Promise<{ message: string }> {
  const res = await fetchHrApi('/hr/data-management/clear-test-data', {
    method: 'POST',
    errorMessage: '清理测试数据失败',
  })
  revalidatePath('/hr/settings')
  return res
}

// ─── 系统设置 ───

export async function getSystemSettings(): Promise<{ data: Record<string, unknown> }> {
  return fetchHrApi('/hr/system-settings', { errorMessage: '加载系统设置失败' })
}

export async function updateSystemSettings(data: Record<string, unknown>): Promise<{ code: number; message: string }> {
  return fetchHrApi('/hr/system-settings', {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '保存失败',
  })
}

/** 发送测试提醒（会真实发飞书卡片）：返回可送达 / 无法解析 / 发送失败三类结果 */
export async function sendReminderTest(payload: {
  kind: 'probation' | 'contract_expiry' | 'offboarding_lead' | 'offboarding_clearance_due'
  receivers: string[]
}): Promise<{
  code: number
  message: string
  data: { sent: number; failed: { receiver: string; error: string }[]; unresolved: string[] }
}> {
  return fetchHrApi('/hr/reminder-settings/test', {
    method: 'POST',
    body: JSON.stringify(payload),
    errorMessage: '发送测试消息失败',
  })
}

// ─── 通知记录 ───

export async function fetchNotificationLogs(params?: { page_size?: number }): Promise<{ data: NotificationLog[] }> {
  const pageSize = params?.page_size || 100
  return fetchHrApi(`/hr/notification-logs?page_size=${pageSize}`, { errorMessage: '获取通知记录失败' })
}

export async function deleteNotificationLog(id: string): Promise<NotificationLogDeleteResult> {
  try {
    const res = await fetchHrApi<{ message?: string }>(`/hr/notification-logs/${id}`, {
      method: 'DELETE',
      errorMessage: '删除失败',
    })
    revalidatePath('/hr/notifications')
    return { ok: true, message: res.message || '已删除' }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除失败' }
  }
}

export async function deleteNotificationLogs(ids: string[]): Promise<NotificationLogDeleteResult> {
  try {
    const res = await fetchHrApi<{ message?: string }>('/hr/notification-logs/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ ids }),
      errorMessage: '删除失败',
    })
    revalidatePath('/hr/notifications')
    return { ok: true, message: res.message || '已删除' }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除失败' }
  }
}

// ─── 用户多部门访问授权 ───
// 这几个写操作统一结构化返回：重复授权之类的业务校验在后端是 400，Server Action 里直接抛，
// 错误消息会被生产构建脱敏成英文，页面上就提示不出原因

type DeptAccessResult<T> = { ok: true; data: T } | { ok: false; error: string }

export async function fetchTrainingAdmins(): Promise<{ data: unknown[] }> {
  return fetchHrApi('/hr/training-admins', { errorMessage: '加载培训管理员列表失败' })
}

export async function fetchHrDepartments(): Promise<{ data: string[] }> {
  return fetchHrApi('/hr/departments?page_size=200', { errorMessage: '加载部门列表失败' })
}

export async function fetchUserDeptAccess(params?: { page?: number; page_size?: number }): Promise<{ data: unknown[]; meta: unknown }> {
  const page = params?.page || 1
  const pageSize = params?.page_size || 50
  return fetchHrApi(`/hr/user-department-access?page=${page}&page_size=${pageSize}`, { errorMessage: '加载访问授权失败' })
}

// scopes = 可管理内容（不传或空数组 = 全部内容）；varieties = 品种限定（不传或空数组 = 不限定）
export async function createUserDeptAccess(data: {
  user_id: string
  department: string
  scopes?: string[]
  varieties?: string[]
}): Promise<DeptAccessResult<null>> {
  try {
    await fetchHrApi('/hr/user-department-access', {
      method: 'POST',
      body: JSON.stringify(data),
      errorMessage: '添加授权失败',
    })
    revalidatePath('/hr/settings')
    return { ok: true, data: null }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '添加授权失败' }
  }
}

export async function updateUserDeptAccess(
  id: string,
  scopes: string[],
  varieties: string[],
): Promise<DeptAccessResult<{ id: string; scopes: string[]; varieties: string[] }>> {
  try {
    const res = await fetchHrApi(`/hr/user-department-access/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ scopes, varieties }),
      errorMessage: '保存授权失败',
    })
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '保存授权失败' }
  }
}

export async function deleteUserDeptAccess(id: string): Promise<DeptAccessResult<null>> {
  try {
    await fetchHrApi(`/hr/user-department-access/${id}`, {
      method: 'DELETE',
      errorMessage: '移除授权失败',
    })
    revalidatePath('/hr/settings')
    return { ok: true, data: null }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '移除授权失败' }
  }
}
