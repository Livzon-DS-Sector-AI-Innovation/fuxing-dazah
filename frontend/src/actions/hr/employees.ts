'use server'

import { revalidatePath } from 'next/cache'
import {
  Employee,
  EmployeeCreateInput,
  EmployeeUpdateInput,
  EmployeeListResponse,
  DepartmentCreateInput,
  DepartmentUpdateInput,
  DepartmentListResponse,
  PositionOption,
  EmployeeFilterOptions,
  EmployeeTransfer,
  EmployeeFilterParams,
  TrainingCandidate,
} from '@/types/hr'
import { fetchHrApi, fetchHrDownload } from './_helpers'
import { buildQueryString } from './_utils'

// ─── 员工 ───

// 注意：本文件是 'use server'，turbopack 会把任何 export（含 export type 的接口）
// 登记进 ACTIONS_MANIFEST，client 侧一旦 import 就炸——类型一律放 types/hr，
// 此处只 import type 使用，不再 re-export。

export async function fetchEmployeesAction(
  params?: EmployeeFilterParams & {
    page?: number
    page_size?: number
  }
): Promise<EmployeeListResponse> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 20 })
  return fetchHrApi<EmployeeListResponse>(`/hr/employees${qs}`, { errorMessage: '获取员工列表失败' })
}

/** 员工筛选下拉选项：各可枚举字段的现有取值聚合 */
export async function fetchEmployeeFilterOptionsAction(): Promise<EmployeeFilterOptions> {
  const res = await fetchHrApi<{ code: number; message: string; data: EmployeeFilterOptions }>(
    '/hr/employees/filter-options',
    { errorMessage: '获取筛选选项失败' },
  )
  return res.data || {}
}

export async function createEmployee(data: EmployeeCreateInput) {
  const res = await fetchHrApi('/hr/employees', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建员工失败',
  })
  revalidatePath('/hr/profile')
  return res
}

/** 按 ID 获取员工档案（员工详情页） */
export async function fetchEmployeeByIdAction(id: string): Promise<Employee> {
  const res = await fetchHrApi<{ code: number; message: string; data: Employee }>(
    `/hr/employees/${id}`,
    { errorMessage: '获取员工详情失败' },
  )
  return res.data
}

/** 推送「请发起转正申请」通知卡片给员工本人（转正申请与审批都在飞书里办，平台只发提醒） */
export async function notifyProbationStart(employeeId: string): Promise<{ code: number; message: string }> {
  return fetchHrApi(`/hr/employees/${employeeId}/notify-probation-start`, {
    method: 'POST',
    errorMessage: '推送转正发起通知失败',
  })
}

export async function updateEmployee(id: string, data: EmployeeUpdateInput) {
  const res = await fetchHrApi(`/hr/employees/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '更新员工失败',
  })
  revalidatePath('/hr/profile')
  return res
}

/** 导出员工档案（Excel），列头与导入模板一致；传筛选参数时与列表同口径导出 */
export async function exportEmployees(params?: EmployeeFilterParams): Promise<{ base64: string; filename: string }> {
  const qs = params ? buildQueryString(params) : ''
  const { base64, filename } = await fetchHrDownload(`/hr/employees/export${qs}`, {
    errorMessage: '导出员工档案失败',
  })
  return { base64, filename: filename || `员工档案_${new Date().toISOString().slice(0, 10)}.xlsx` }
}

/** 入职培训下拉候选：与入职台账列表同源（员工档案 + 在职）；已完成入职培训的默认不返回。
 *  meta.years 是年份筛选的选项（入职年份 ∪ 最近异动年份），与候选人同一批人、同一个数据范围 */
export async function fetchTrainingCandidates(params?: {
  keyword?: string
  year?: number
  includeCompleted?: boolean
}): Promise<{ data: TrainingCandidate[]; meta?: { years?: number[] } }> {
  const qs = buildQueryString({ ...params, include_completed: params?.includeCompleted })
  return fetchHrApi(`/hr/employees/training-candidates${qs}`, { errorMessage: '加载失败' })
}

// ─── 员工异动 ───

export async function fetchTransfers(params: { employee_id: string; page_size?: number }): Promise<{ data: EmployeeTransfer[] }> {
  const qs = buildQueryString(params)
  return fetchHrApi(`/hr/transfers${qs}`, { errorMessage: '获取异动记录失败' })
}

export async function createTransfer(data: {
  employee_id: string
  transfer_type: string
  from_department?: string | null
  to_department?: string | null
  from_position?: string | null
  to_position?: string | null
  effective_date: string
  reason?: string | null
}) {
  return fetchHrApi('/hr/transfers', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建失败',
  })
}

// ─── 部门 ───

export async function fetchDepartmentsAction(
  params?: {
    keyword?: string
    page?: number
    page_size?: number
  }
): Promise<DepartmentListResponse> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 100 })
  return fetchHrApi<DepartmentListResponse>(`/hr/departments${qs}`, { errorMessage: '获取部门列表失败' })
}

export async function createDepartment(data: DepartmentCreateInput) {
  const res = await fetchHrApi('/hr/departments', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建部门失败',
  })
  revalidatePath('/hr/departments')
  return res
}

export async function updateDepartment(id: string, data: DepartmentUpdateInput) {
  const res = await fetchHrApi(`/hr/departments/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '更新部门失败',
  })
  revalidatePath('/hr/departments')
  return res
}

export async function deleteDepartment(id: string): Promise<{ ok: true; data: void } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi
    (`/hr/departments/${id}`, {
    method: 'DELETE',
    errorMessage: '删除部门失败',
  })
  revalidatePath('/hr/departments')
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除部门失败' }
  }
}

// ─── 职位 ───

export async function fetchPositions(department?: string): Promise<PositionOption[]> {
  const qs = buildQueryString({ department })
  const d = await fetchHrApi<{ data: PositionOption[] }>(`/hr/positions${qs}`, { errorMessage: '获取职位列表失败' })
  return d.data || []
}

export async function createPosition(data: { department: string; name: string; headcount?: number | null }) {
  return fetchHrApi('/hr/positions', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建失败',
  })
}

export async function deletePositionByName(name: string, department?: string): Promise<{ ok: true; data: void } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/positions/by-name/${encodeURIComponent(name)}?department=${encodeURIComponent(department ?? '')}`, {
    method: 'DELETE',
    errorMessage: '删除失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除失败' }
  }
}

export async function updatePositionHeadcount(department: string, name: string, headcount: number | null) {
  return fetchHrApi(`/hr/positions/by-name/${encodeURIComponent(name)}?department=${encodeURIComponent(department)}`, {
    method: 'PUT',
    body: JSON.stringify({ headcount }),
    errorMessage: '编制人数更新失败',
  })
}
