'use server'

import { revalidatePath } from 'next/cache'
import {
  OnboardingRecordListResponse,
  OnboardingFilterOptions,
  DepartureRecordListResponse,
  DepartureFilterOptions,
} from '@/types/hr'
import { fetchHrApi, fetchHrDownload, fetchHrText } from './_helpers'
import { buildQueryString } from './_utils'

// ─── 入职记录 ───

export async function fetchOnboardingRecords(
  params?: {
    employee_id?: string
    department?: string
    position?: string
    is_employed?: string
    year?: number
    keyword?: string
    sort_by?: string
    sort_order?: string
    page?: number
    page_size?: number
  }
): Promise<OnboardingRecordListResponse> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 20 })
  return fetchHrApi<OnboardingRecordListResponse>(`/hr/onboarding-records${qs}`, { errorMessage: '获取入职记录失败' })
}

/** 入职台账筛选下拉选项：入职年份现有取值聚合 */
export async function fetchOnboardingFilterOptionsAction(): Promise<OnboardingFilterOptions> {
  const res = await fetchHrApi<{ code: number; message: string; data: OnboardingFilterOptions }>(
    '/hr/onboarding-records/filter-options',
    { errorMessage: '获取筛选选项失败' },
  )
  return res.data || {}
}

// ─── 离职记录 ───

export async function fetchDepartureRecords(
  params?: {
    department?: string
    offboarding_type?: string
    keyword?: string
    sort_by?: string
    sort_order?: string
    page?: number
    page_size?: number
  }
): Promise<DepartureRecordListResponse> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 20 })
  return fetchHrApi<DepartureRecordListResponse>(`/hr/departure-records${qs}`, { errorMessage: '获取离职台账记录失败' })
}

/** 离职台账筛选下拉选项：部门/离职类型现有取值聚合（跟随飞书源表变化） */
export async function fetchDepartureFilterOptionsAction(): Promise<DepartureFilterOptions> {
  const res = await fetchHrApi<{ code: number; message: string; data: DepartureFilterOptions }>(
    '/hr/departure-records/filter-options',
    { errorMessage: '获取筛选选项失败' },
  )
  return res.data || {}
}

export async function createDepartureRecord(data: {
  name: string
  department: string
  position?: string
  offboarding_date?: string
  offboarding_type?: string
  reason?: string
}) {
  return fetchHrApi('/hr/departure-records', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建失败',
  })
}

export async function deleteDepartureRecordAction(id: string) {
  const res = await fetchHrApi(`/hr/departure-records/${id}`, {
    method: 'DELETE',
    errorMessage: '删除离职记录失败',
  })
  revalidatePath('/hr/departure')
  return res
}

/** 预览离职证明（返回 HTML 文本） */
export async function previewDepartureCertificate(id: string): Promise<string> {
  return fetchHrText(`/hr/departure-records/${id}/preview-certificate`, {
    method: 'POST',
    errorMessage: '预览失败',
  })
}

/** 发送离职证明邮件 */
export async function sendDepartureCertificate(id: string, formData: FormData) {
  return fetchHrApi(`/hr/departure-records/${id}/send-certificate`, {
    method: 'POST',
    body: formData,
    errorMessage: '发送失败',
  })
}

// ─── 入职台账导出（下载类，返回 base64 由客户端落地） ───

/** 7.4 岗前培训计划（xlsx） */
export async function fetchPrejobTrainingPlan(
  employeeId: string,
  employeeName: string
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/employees/${employeeId}/prejob-training-plan`, {
    errorMessage: '生成岗前培训计划失败',
  })
  return { base64, filename: filename || `7.4岗前培训计划_${employeeName}.xlsx` }
}

// ─── 岗前培训文档（POST 带培训明细，返回 docx） ───

type PrejobTrainingItem = {
  sop_number: string
  file_name: string
  content: string
  method: string
  trainer: string
  plan_date: string
}

/** 岗前培训计划（docx，含自选培训内容）；trainingPosition 为培训岗位，传入时文档的「体现岗位」写它 */
export async function downloadPrejobTrainingPlan(
  employeeId: string,
  employeeName: string,
  trainingItems: PrejobTrainingItem[],
  trainingPosition?: string,
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/employees/${employeeId}/prejob-training-plan`, {
    method: 'POST',
    body: JSON.stringify({ training_items: trainingItems, training_position: trainingPosition }),
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || `岗前培训计划_${employeeName || 'employee'}.docx` }
}

/** 培训记录（docx，含自选培训内容）；trainingPosition 为培训岗位，传入时文档的「体现岗位」写它 */
export async function downloadEmployeeTrainingRecord(
  employeeNumber: string,
  employeeName: string,
  trainingItems: PrejobTrainingItem[],
  trainingPosition?: string,
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/employees/${employeeNumber}/training-record`, {
    method: 'POST',
    body: JSON.stringify({ training_items: trainingItems, training_position: trainingPosition }),
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || `培训记录_${employeeName}.docx` }
}

/** 上岗证（docx，含自选培训内容） */
export async function downloadWorkPermit(
  employeeNumber: string,
  employeeName: string,
  trainingItems: PrejobTrainingItem[]
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/employees/${employeeNumber}/work-permit`, {
    method: 'POST',
    body: JSON.stringify({ training_items: trainingItems }),
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || `上岗证_${employeeName}.docx` }
}

// ─── 资料打印 ───

export async function downloadRoster(department?: string): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString({ department })
  const { base64, filename } = await fetchHrDownload(`/hr/roster${qs}`)
  return { base64, filename: filename || `花名册_${department || '全部'}.docx` }
}

export async function downloadTrainingRegistration(department?: string): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString({ department })
  const { base64, filename } = await fetchHrDownload(`/hr/training-registration${qs}`)
  return { base64, filename: filename || `个人培训登记表_${department || '全部'}.docx` }
}

/** 只下载一个人的个人培训登记表（文件里只有他这一页）：按工号取培训人员名单上的这个人，
 * 能不能下载由后端按数据范围校验（越权 403、不在名单或已离职 404）。 */
export async function downloadTrainingRegistrationOfPerson(
  employeeNumber: string,
  employeeName?: string,
): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString({ employee_number: employeeNumber })
  const { base64, filename } = await fetchHrDownload(`/hr/training-registration${qs}`)
  return { base64, filename: filename || `个人培训登记表_${employeeName || employeeNumber}.docx` }
}

// ─── 台账导出（Excel，与列表筛选同口径） ───

export async function exportOnboardingRecords(params?: {
  department?: string
  is_employed?: string
  year?: number
  keyword?: string
}): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString(params || {})
  const { base64, filename } = await fetchHrDownload(`/hr/onboarding-records/export${qs}`, {
    errorMessage: '导出入职台账失败',
  })
  return { base64, filename: filename || `入职台账_${new Date().toISOString().slice(0, 10)}.xlsx` }
}

export async function exportDepartureRecords(params?: {
  department?: string
  offboarding_type?: string
  keyword?: string
}): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString(params || {})
  const { base64, filename } = await fetchHrDownload(`/hr/departure-records/export${qs}`, {
    errorMessage: '导出离职台账失败',
  })
  return { base64, filename: filename || `离职台账_${new Date().toISOString().slice(0, 10)}.xlsx` }
}
