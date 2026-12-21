'use server'

import { revalidatePath } from 'next/cache'
import {
  TrainingLedgerListResponse,
  TrainingLedgerRecord,
  TrainingLedgerCreateInput,
  TrainingLedgerUpdateInput,
  TrainingLedgerPageRecord,
  AnnualTrainingPlanListResponse,
  AnnualTrainingPlan,
  AnnualTrainingPlanItem,
  AnnualTrainingPlanCreateInput,
  TrainingSignInSheetData,
  TrainingNotificationData,
  SopTrainingRecord,
  SopTrainingEntry,
  SopClassificationOption,
  SopPersonnelOption,
  SopEvaluationStats,
  SopMaterialsPreview,
  ClassificationMember,
  EmployeeClassification,
  type AssessmentQuestion,
} from '@/types/hr'
import type { TrainingTemplateDef, TrainingTemplateVersion } from '@/types/hr/trainingTemplates'
import { sortTrainingDepartments } from '@/lib/hr'
import { fetchHrApi, fetchHrDownload, type WriteResult, writeOp } from './_helpers'
import { buildQueryString } from './_utils'

// ─── 培训台账 ───

export async function fetchTrainingLedgers(
  params?: {
    employee_number?: string
    date_from?: string
    date_to?: string
    page?: number
    page_size?: number
    /** 来源类型筛选（SOP 专属台账页传 ['sop_training']） */
    source_types?: string[]
  }
): Promise<TrainingLedgerListResponse> {
  const qs = buildQueryString({
    ...params,
    source_types: params?.source_types?.join(','),
    page: params?.page || 1,
    page_size: params?.page_size || 100,
  })
  return fetchHrApi<TrainingLedgerListResponse>(`/hr/training-ledgers${qs}`, { errorMessage: '获取培训台账列表失败' })
}

export async function createTrainingLedger(
  data: TrainingLedgerCreateInput
): Promise<{ code: number; message: string; data: TrainingLedgerRecord }> {
  return fetchHrApi('/hr/training-ledgers', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建培训台账记录失败',
  })
}

/** 添加到台账前查重：返回「同工号 + 同培训日期 + 同培训主题」在库里已有未删除记录的工号 */
export async function checkExistingTrainingLedgers(params: {
  training_date: string
  training_subject: string
  employee_numbers: string[]
}): Promise<{ data: { employee_numbers: string[] } }> {
  const qs = new URLSearchParams({
    training_date: params.training_date,
    training_subject: params.training_subject,
    employee_numbers: params.employee_numbers.join(','),
  })
  return fetchHrApi(`/hr/training-ledgers/check-existing?${qs.toString()}`, { errorMessage: '查重失败' })
}

export async function updateTrainingLedger(
  id: string,
  data: TrainingLedgerUpdateInput
): Promise<{ code: number; message: string; data: TrainingLedgerRecord }> {
  return fetchHrApi(`/hr/training-ledgers/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '更新培训台账记录失败',
  })
}

export async function deleteTrainingLedger(
  id: string
): Promise<{ ok: true; data: { code: number; message: string } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/training-ledgers/${id}`, {
    method: 'DELETE',
    errorMessage: '删除培训台账记录失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除培训台账记录失败' }
  }
}

export async function batchDeleteTrainingLedgers(
  ids: string[],
): Promise<WriteResult<{ deleted: number }>> {
  return writeOp('批量删除培训台账记录失败', () =>
    fetchHrApi<{ code: number; message: string; data: { deleted: number } }>(
      '/hr/training-ledgers/batch-delete',
      {
        method: 'POST',
        body: JSON.stringify({ ids }),
        errorMessage: '批量删除培训台账记录失败',
      },
    ))
}

// ─── 培训台账页面 ───

export async function fetchTrainingLedgerPages(): Promise<{
  code: number
  message: string
  data: TrainingLedgerPageRecord[]
}> {
  return fetchHrApi('/hr/training-ledgers/pages', { errorMessage: '获取培训台账页面列表失败' })
}

export async function createTrainingLedgerPage(
  data: { employee_number: string; employee_name: string }
): Promise<{ code: number; message: string; data: TrainingLedgerPageRecord }> {
  return fetchHrApi('/hr/training-ledgers/pages', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建培训台账页面失败',
  })
}

/** 导出个人培训台账（xlsx）。sourceTypes：按来源过滤的页面（如 SOP 台账）导出同一口径 */
export async function exportTrainingLedger(
  employeeNumber: string, sourceTypes?: string[],
): Promise<{ base64: string; filename: string }> {
  const qs = new URLSearchParams({ employee_number: employeeNumber })
  if (sourceTypes?.length) qs.set('source_types', sourceTypes.join(','))
  const { base64, filename } = await fetchHrDownload(
    `/hr/training-ledgers/export?${qs.toString()}`,
    { errorMessage: '导出培训台账失败' }
  )
  return { base64, filename: filename || '培训台账.xlsx' }
}

/** 个人培训台账页的表头（姓名 / 性别 / 体现部门 / 岗位 / 入厂时间 / 岗位变动）：
 *  与导出的 Excel 同一份后端数据，人员信息取自培训人员名单 */
export async function fetchTrainingLedgerPerson(employeeNumber: string): Promise<{
  data: {
    employee_number: string | null
    name: string | null
    gender: string | null
    department: string | null
    position: string | null
    hire_date: string | null
    factory_entry_date: string | null
    transfer_history: string | null
  }
}> {
  return fetchHrApi(
    `/hr/training-ledgers/person?employee_number=${encodeURIComponent(employeeNumber)}`,
    { errorMessage: '加载培训台账表头失败' }
  )
}

// ─── 管理员台账 ───

export async function fetchTrainingLedgersAdmin(params?: {
  department?: string
  training_subject?: string
  date_from?: string
  date_to?: string
  page?: number
  page_size?: number
  /** 来源类型筛选（SOP 专属台账页传 ['sop_training']） */
  source_types?: string[]
}): Promise<{ code: number; message: string; data: any[]; meta: { page: number; page_size: number; total: number } }> {
  const qs = buildQueryString({
    ...params,
    source_types: params?.source_types?.join(','),
    page: params?.page || 1,
    page_size: params?.page_size || 20,
  })
  return fetchHrApi(`/hr/training-ledgers/admin${qs}`, { errorMessage: '获取管理员台账列表失败' })
}

export async function batchUpdateScores(data: { records: { id: string; assessment_result: string }[] }): Promise<{ code: number; message: string; data: { updated: number } }> {
  return fetchHrApi('/hr/training-ledgers/batch-scores', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '批量更新成绩失败',
  })
}

export async function fetchTrainingLedgerStats(params?: {
  department?: string
  training_subject?: string
  date_from?: string
  date_to?: string
  /** 来源类型筛选（SOP 专属台账页传 ['sop_training']） */
  source_types?: string[]
}): Promise<{ code: number; message: string; data: { total_count: number; assessed_count: number; qualified_count: number; unqualified_count: number; pass_rate: string; avg_score: number | null } }> {
  const qs = buildQueryString({ ...(params || {}), source_types: params?.source_types?.join(',') })
  return fetchHrApi(`/hr/training-ledgers/admin/stats${qs}`, { errorMessage: '获取培训统计失败' })
}

export async function fetchLedgerDepartments(sourceTypes?: string[]): Promise<{ code: number; message: string; data: string[] }> {
  const qs = buildQueryString({ source_types: sourceTypes?.join(',') })
  return fetchHrApi(`/hr/training-ledgers/admin/departments${qs}`, { errorMessage: '获取台账部门列表失败' })
}

export async function fetchLedgerSubjects(department?: string, sourceTypes?: string[]): Promise<{ code: number; message: string; data: string[] }> {
  const qs = buildQueryString({ department, source_types: sourceTypes?.join(',') })
  return fetchHrApi(`/hr/training-ledgers/admin/subjects${qs}`, { errorMessage: '获取培训内容列表失败' })
}

// ─── 培训文档生成（下载类） ───

/** 获取部门品种列表（去重） */
export async function fetchEmployeeVarieties(department: string): Promise<{ code: number; message: string; data: string[] }> {
  return fetchHrApi(`/hr/employee-varieties?department=${encodeURIComponent(department)}`, { errorMessage: '获取品种列表失败' })
}

/** 生成培训签到表（docx） */
export async function generateTrainingSignInSheet(
  data: TrainingSignInSheetData
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/training-sign-in-sheet', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '生成培训签到表失败',
  })
  return { base64, filename: filename || `培训签到表_${data.training_date}.docx` }
}

/** 生成培训通知（docx） */
export async function generateTrainingNotification(
  data: TrainingNotificationData
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/training-notification', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '生成培训通知失败',
  })
  return { base64, filename: filename || `培训通知_${data.training_date}.docx` }
}

/**
 * 生成培训效果评估表（docx）。统计区按通知页预览的数字原样写入（页面预览 = 导出内容）；
 * 统计字段都不传 = 统计区留空。参数类型写在内联：'use server' 文件不能导出类型。
 */
export async function exportTrainingEvaluation(data: {
  subject: string
  training_date?: string
  duration_hours?: number
  training_method?: string
  trainer?: string
  assessment_method?: string
  trainee_names: string[]
  department?: string
  trainee_group?: string
  // 厂级一级培训：培训对象全文（四份材料同一句），提供时后端原样写入
  trainee_target?: string
  expected_count?: number
  actual_count?: number
  exam_count?: number
  excellent_count?: number
  qualified_count?: number
  unqualified_count?: number
  personal_leave?: number
  sick_leave?: number
  maternity_leave?: number
  participation_rate?: string
  pass_rate?: string
}): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/training-evaluation', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '生成培训效果评估表失败',
  })
  return { base64, filename: filename || `培训效果评估表_${data.training_date || ''}.docx` }
}

/** 导出问答实操记录表（docx，FormData 转发） */
export async function exportQaRecord(params: {
  training_content: string
  training_purpose?: string
  training_date: string
  training_method: string
  training_department: string
  questions: { file_no: string; question: string; answer: string; score: number }[]
  trainee_names: string[]
  /** 培训对象全文（厂级一级培训：与通知/签到/评估表同一句） */
  trainee_target?: string
}): Promise<{ base64: string; filename: string }> {
  const fd = new FormData()
  fd.append('training_content', params.training_content)
  fd.append('training_purpose', params.training_purpose || '')
  fd.append('training_date', params.training_date)
  fd.append('training_method', params.training_method)
  fd.append('training_department', params.training_department)
  fd.append('trainee_target', params.trainee_target || '')
  fd.append('questions_json', JSON.stringify(params.questions))
  fd.append('trainee_names_json', JSON.stringify(params.trainee_names))
  const { base64, filename } = await fetchHrDownload('/hr/training-notification/export-qa-record', {
    method: 'POST',
    body: fd,
    errorMessage: '导出问答记录表失败',
  })
  return { base64, filename: filename || `问答实操记录表_${params.training_date}.docx` }
}

/** 导出培训效果评估表（docx，FormData 转发） */
export async function exportTrainingEvaluationReport(params: {
  department: string
  training_subject: string
  training_date?: string
  training_method?: string
  trainer_name?: string
  assessment_method?: string
  expected_count?: number
  actual_count?: number
  exam_count?: number
  excellent_count?: number
  qualified_count?: number
  unqualified_count?: number
}): Promise<{ base64: string; filename: string }> {
  const fd = new FormData()
  fd.append('department', params.department)
  fd.append('training_subject', params.training_subject)
  if (params.training_date) fd.append('training_date', params.training_date)
  if (params.training_method) fd.append('training_method', params.training_method)
  if (params.trainer_name) fd.append('trainer_name', params.trainer_name)
  if (params.assessment_method) fd.append('assessment_method', params.assessment_method)
  if (params.expected_count != null) fd.append('expected_count', String(params.expected_count))
  if (params.actual_count != null) fd.append('actual_count', String(params.actual_count))
  if (params.exam_count != null) fd.append('exam_count', String(params.exam_count))
  if (params.excellent_count != null) fd.append('excellent_count', String(params.excellent_count))
  if (params.qualified_count != null) fd.append('qualified_count', String(params.qualified_count))
  if (params.unqualified_count != null) fd.append('unqualified_count', String(params.unqualified_count))
  const { base64, filename } = await fetchHrDownload('/hr/training-evaluations/export-admin', {
    method: 'POST',
    body: fd,
    errorMessage: '导出评估表失败',
  })
  return { base64, filename: filename || `培训效果评估表_${params.department}.docx` }
}

/** 同步评估补录表（FormData 转发；失败由调用方降级提示） */
export async function upsertTrainingEvaluation(data: {
  training_content: string
  department: string
  expected_count: number
  training_method?: string
  trainer_name?: string
  assessment_method?: string
}) {
  const fd = new FormData()
  fd.append('training_content', data.training_content)
  fd.append('department', data.department)
  fd.append('expected_count', String(data.expected_count))
  fd.append('training_method', data.training_method || '')
  fd.append('trainer_name', data.trainer_name || '')
  fd.append('assessment_method', data.assessment_method || '')
  return fetchHrApi('/hr/training-evaluations/upsert', {
    method: 'POST',
    body: fd,
    errorMessage: '评估补录同步失败',
  })
}

/** 导出成绩单（docx，含错题得分） */
export async function exportScoreReport(data: {
  training_content: string
  training_date: string
  training_department: string
  scores_json: string
}): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/training-notification/export-score-report', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || `成绩单_${data.training_date || 'export'}.docx` }
}

/** 导出问答实操记录表（docx，含错题） */
export async function exportQaRecordWithScores(data: {
  training_content: string
  training_date: string
  training_method: string
  training_department: string
  questions_json: string
  trainee_names_json: string
  scores_json: string
  /** 培训对象全文（厂级一级培训：与通知/签到/评估表同一句） */
  trainee_target?: string
}): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/training-notification/export-qa-record-with-scores', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || `问答实操记录表_${data.training_date || 'export'}.docx` }
}

/** 导出考核成绩单（docx） */
export async function exportTrainingAssessmentScores(data: {
  training_content: string
  training_date: string
  department: string
  scores: { name: string; department: string; score: number }[]
}): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/training-assessment-scores/export', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '导出失败',
  })
  return { base64, filename: filename || `考核成绩单_${data.training_content || 'training'}.docx` }
}

// ─── 年度培训计划 ───

export async function fetchAnnualTrainingPlans(
  params?: {
    year?: number
    department?: string
    page?: number
    page_size?: number
  }
): Promise<AnnualTrainingPlanListResponse> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 100 })
  return fetchHrApi<AnnualTrainingPlanListResponse>(`/hr/annual-training-plans${qs}`, { errorMessage: '获取年度培训计划列表失败' })
}

export async function fetchPlanItems(id: string): Promise<{ code: number; message: string; data: AnnualTrainingPlanItem[] }> {
  return fetchHrApi(`/hr/annual-training-plans/${id}/items`, { errorMessage: '获取年度计划明细失败' })
}

/** 新建年度培训计划（按年度 + 部门建一份计划的空壳）
 *
 * 失败不抛错而是结构化返回：Server Action 抛出的错误在生产构建里会被 Next 脱敏成
 * 英文摘要，后端「…已存在」这类提示到不了用户眼前，本地还会在服务端日志里记成 500。
 */
export async function createAnnualTrainingPlan(
  data: AnnualTrainingPlanCreateInput,
): Promise<{ ok: true; data: AnnualTrainingPlan } | { ok: false; error: string }> {
  try {
    const res = await fetchHrApi<{ data: AnnualTrainingPlan }>('/hr/annual-training-plans', {
      method: 'POST',
      body: JSON.stringify(data),
      errorMessage: '创建年度培训计划失败',
    })
    revalidatePath('/hr/training/annual-plan')
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '创建年度培训计划失败' }
  }
}

/** 年度计划明细汇总列表（按年/关键词） */
export async function fetchAnnualPlanItems(params?: { year?: number; keyword?: string }): Promise<{ data: unknown[] }> {
  const qs = buildQueryString(params || {})
  return fetchHrApi(`/hr/annual-plan-items${qs}`, { errorMessage: '加载失败' })
}

/** 新建单条计划明细 */
export async function createAnnualPlanItem(planId: string, data: Record<string, unknown>) {
  return fetchHrApi(`/hr/annual-training-plans/${planId}/items`, {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建失败',
  })
}

/** 删除单条计划明细 */
export async function deleteAnnualPlanItem(planId: string, itemId: string) {
  return fetchHrApi(`/hr/annual-training-plans/${planId}/items/${itemId}`, {
    method: 'DELETE',
    errorMessage: '删除失败',
  })
}

/** 修改单条计划明细（编辑弹窗整行回传；清空的字段显式传 null，后端按传了 null 清空处理） */
export async function updateAnnualPlanItem(planId: string, itemId: string, data: Record<string, unknown>) {
  return fetchHrApi(`/hr/annual-training-plans/${planId}/items/${itemId}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '保存失败',
  })
}

// ─── SOP 目录 / 岗位培训内容 ───

export async function fetchSopDepartments(): Promise<{ data: string[] }> {
  return fetchHrApi('/hr/sop-catalog/departments', { errorMessage: '获取部门列表失败' })
}

/** 培训人员配置页部门选项：组织架构部门 ∪ SOP目录部门（兜底已撤销部门的历史文件），去重后按培训系统的部门顺序排。
 *  纯培训角色没有组织架构查看权限，组织架构部门那一路会 403——这时不能整段失败，
 *  否则内训师页 / SOP 目录页的部门下拉是空的；拿得到就并上，SOP 目录部门拿不到才报错。 */
export async function fetchTrainingDepartmentOptions(): Promise<{ data: string[] }> {
  const [deptsRes, sopRes] = await Promise.allSettled([
    fetchHrApi('/hr/departments?page=1&page_size=200', { errorMessage: '获取部门列表失败' }),
    fetchHrApi('/hr/sop-catalog/departments', { errorMessage: '获取部门列表失败' }),
  ])
  if (sopRes.status === 'rejected') throw sopRes.reason
  const names = new Set<string>()
  if (deptsRes.status === 'fulfilled') {
    for (const d of deptsRes.value?.data || []) {
      if (d?.name) names.add(d.name as string)
    }
  }
  for (const d of sopRes.value?.data || []) {
    if (d) names.add(d as string)
  }
  return { data: sortTrainingDepartments(names) }
}

// ─── SOP 培训文件登记表 ───

export async function fetchSopRecordYears(): Promise<{ code: number; message: string; data: string[] }> {
  return fetchHrApi('/hr/sop-training-records/years', { errorMessage: '获取年份失败' })
}

export async function fetchSopTrainingRecords(params?: {
  year?: string
  color?: string
  keyword?: string
}): Promise<{ code: number; message: string; data: SopTrainingRecord[] }> {
  const qs = buildQueryString(params || {})
  return fetchHrApi(`/hr/sop-training-records${qs}`, { errorMessage: '获取登记表失败' })
}

/** 按涉及部门查一级培训师（被培训人员），部门多选自动关联用 */
export async function fetchSopDeptTrainers(departments: string[]): Promise<{
  code: number; message: string; data: { department: string; trainer: string | null }[]
}> {
  const params = new URLSearchParams()
  departments.forEach((d) => params.append('departments', d))
  const qs = params.toString() ? `?${params.toString()}` : ''
  return fetchHrApi(`/hr/sop-training-records/dept-trainers${qs}`, { errorMessage: '获取部门培训师失败' })
}

export async function createSopTrainingRecord(data: Partial<SopTrainingRecord>): Promise<{ code: number; message: string; data: { id: string } }> {
  const res = await fetchHrApi('/hr/sop-training-records', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '登记失败',
  })
  revalidatePath('/hr/training/sop-master')
  revalidatePath('/hr/training/sop-secondary')
  return res
}

export async function updateSopTrainingRecord(id: string, data: Partial<SopTrainingRecord>) {
  const res = await fetchHrApi(`/hr/sop-training-records/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '更新失败',
  })
  revalidatePath('/hr/training/sop-master')
  revalidatePath('/hr/training/sop-secondary')
  return res
}

/** 转培训前预览：登记记录涉及的培训管理员姓名列表 */
export async function fetchSopTrainingAdmins(id: string): Promise<{ data: { admins: string[] } }> {
  return fetchHrApi(`/hr/sop-training-records/${id}/training-admins`, {
    errorMessage: '获取培训管理员失败',
  })
}

/** 转培训：自动收录二级表并飞书通知各部门培训管理员（返回通知名单） */
export async function submitSopTrainingRecord(id: string): Promise<{ ok: true; data: { code: number; message: string; data?: { notified_admins?: string[] } } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/sop-training-records/${id}/submit`, {
        method: 'POST',
    errorMessage: '提交失败',
  })
  revalidatePath('/hr/training/sop-master')
  revalidatePath('/hr/training/sop-secondary')
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '提交失败' }
  }
}

export async function deleteSopTrainingRecord(id: string): Promise<{ ok: true; data: void } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi
    (`/hr/sop-training-records/${id}`, {
    method: 'DELETE',
    errorMessage: '删除失败',
  })
  revalidatePath('/hr/training/sop-master')
  revalidatePath('/hr/training/sop-secondary')
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除失败' }
  }
}

/** 导出培训文件登记表（对齐模板版式 xlsx） */
export async function exportSopTrainingRecords(year?: string): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString({ year })
  const { base64, filename } = await fetchHrDownload(`/hr/sop-training-records/export${qs}`, {
    errorMessage: '导出登记表失败',
  })
  return { base64, filename: filename || `培训文件登记表_${year}年.xlsx` }
}

// ─── SOP 培训二级表 ───

export async function fetchSopTrainingEntries(params?: {
  record_id?: string
  department?: string
  status?: string
}): Promise<{ code: number; message: string; data: SopTrainingEntry[] }> {
  const qs = buildQueryString(params || {})
  return fetchHrApi(`/hr/sop-training-entries${qs}`, { errorMessage: '获取二级表失败' })
}

/** 安排场次：同登记一个部门的场次按「日期 + 标签/单独点人/全量」整批保存（增/改/删），
 * 标签与单独点人可混合取并集、都空=全量；保存时把人快照进各场人员；
 * 返回该部门刷新后的条目列表 + traineesDropped + traineesMissing */
export async function syncSopEntrySessions(
  recordId: string,
  data: {
    department: string
    sessions: {
      entry_id?: string | null
      session_name?: string | null
      training_date?: string | null
      /** 分类标签名列表；非空=按标签快照人员，与单独点选取并集，两者都空=全量人员 */
      classification?: string[] | null
      /** 单独点选的工号（2026-12-18）；与标签取并集，都空=全量人员 */
      manual_employee_numbers?: string[] | null
    }[]
    /** 弹窗打开时该部门条目最新的 updated_at（乐观锁） */
    opened_at?: string | null
  },
): Promise<WriteResult<{ entries: SopTrainingEntry[]; traineesDropped: number; traineesMissing: number }>> {
  const result = await writeOp('保存培训场次失败', () =>
    fetchHrApi<{
      code: number
      message: string
      data: { entries: SopTrainingEntry[]; trainees_dropped?: number; trainees_missing?: number }
    }>(
      `/hr/sop-training-records/${recordId}/entry-sessions`,
      { method: 'PUT', body: JSON.stringify(data), errorMessage: '保存培训场次失败' },
    ))
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return {
    ok: result.ok,
    data: result.ok
      ? {
          entries: result.data.entries || [],
          traineesDropped: result.data.trainees_dropped ?? 0,
          traineesMissing: result.data.trainees_missing ?? 0,
        }
      : undefined,
    error: result.ok ? undefined : result.error,
  } as WriteResult<{ entries: SopTrainingEntry[]; traineesDropped: number; traineesMissing: number }>
}

/** 登记表一键写台账（12-17 用户）：把登记记录下全部条目的台账行一次写完（查重跳过） */
export async function writeSopRecordLedgers(
  recordId: string,
  trainingDate: string,
): Promise<WriteResult<{ written: number; skipped: number; entries: number }>> {
  const result = await writeOp('写入培训台账失败', () =>
    fetchHrApi<{
      code: number
      message: string
      data: { written: number; skipped: number; entries: number }
    }>(`/hr/sop-training-records/${encodeURIComponent(recordId)}/write-ledgers`, {
      method: 'POST',
      body: JSON.stringify({ training_date: trainingDate }),
      errorMessage: '写入培训台账失败',
    }),
  )
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return result
}

/** 条目考核题目（12-17 选题赋分）：null=恢复按登记记录编号自动带出；列表=存这套（空=明确清空） */
export async function setSopEntryQuestions(
  entryId: string,
  questions: AssessmentQuestion[] | null,
): Promise<WriteResult<SopTrainingEntry>> {
  const result = await writeOp('保存考核题目失败', () =>
    fetchHrApi<{ code: number; message: string; data: SopTrainingEntry }>(
      `/hr/sop-training-entries/${encodeURIComponent(entryId)}/questions`,
      { method: 'PUT', body: JSON.stringify({ questions }), errorMessage: '保存考核题目失败' },
    ),
  )
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return result
}

/** 登记表考核题目（12-17 生成材料选题赋分）：null=恢复按文件编号自动带出，列表=存这套 */
export async function setSopRecordQuestions(
  recordId: string,
  questions: AssessmentQuestion[] | null,
): Promise<WriteResult<SopTrainingRecord>> {
  const result = await writeOp('保存考核题目失败', () =>
    fetchHrApi<{ code: number; message: string; data: SopTrainingRecord }>(
      `/hr/sop-training-records/${encodeURIComponent(recordId)}/questions`,
      { method: 'PUT', body: JSON.stringify({ questions }), errorMessage: '保存考核题目失败' },
    ),
  )
  if (result.ok) {
    revalidatePath('/hr/training/sop-master')
    revalidatePath('/hr/training/sop-secondary')
  }
  return result
}

/** 登记表一键写台账（12-17 用户）：把登记记录下全部条目的台账行一次写完（查重跳过） */
export async function writeSopRecordLedgers(
  recordId: string,
  trainingDate: string,
): Promise<WriteResult<{ written: number; skipped: number; entries: number }>> {
  const result = await writeOp('写入培训台账失败', () =>
    fetchHrApi<{
      code: number
      message: string
      data: { written: number; skipped: number; entries: number }
    }>(`/hr/sop-training-records/${encodeURIComponent(recordId)}/write-ledgers`, {
      method: 'POST',
      body: JSON.stringify({ training_date: trainingDate }),
      errorMessage: '写入培训台账失败',
    }),
  )
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return result
}

/** 条目考核题目（12-17 选题赋分）：null=恢复按登记记录编号自动带出；列表=存这套（空=明确清空） */
export async function setSopEntryQuestions(
  entryId: string,
  questions: AssessmentQuestion[] | null,
): Promise<WriteResult<SopTrainingEntry>> {
  const result = await writeOp('保存考核题目失败', () =>
    fetchHrApi<{ code: number; message: string; data: SopTrainingEntry }>(
      `/hr/sop-training-entries/${encodeURIComponent(entryId)}/questions`,
      { method: 'PUT', body: JSON.stringify({ questions }), errorMessage: '保存考核题目失败' },
    ),
  )
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return result
}

/** 登记表考核题目（12-17 生成材料选题赋分）：null=恢复按文件编号自动带出，列表=存这套 */
export async function setSopRecordQuestions(
  recordId: string,
  questions: AssessmentQuestion[] | null,
): Promise<WriteResult<SopTrainingRecord>> {
  const result = await writeOp('保存考核题目失败', () =>
    fetchHrApi<{ code: number; message: string; data: SopTrainingRecord }>(
      `/hr/sop-training-records/${encodeURIComponent(recordId)}/questions`,
      { method: 'PUT', body: JSON.stringify({ questions }), errorMessage: '保存考核题目失败' },
    ),
  )
  if (result.ok) {
    revalidatePath('/hr/training/sop-master')
    revalidatePath('/hr/training/sop-secondary')
  }
  return result
}

/** 删除场次条目（软删）：只有「待生成」的能删，已生成的后端 400 拒删 */
export async function deleteSopTrainingEntry(id: string): Promise<WriteResult<{ message: string }>> {
  const result = await writeOp('删除失败', () =>
    fetchHrApi<{ code: number; message: string; data: null }>(
      `/hr/sop-training-entries/${id}`,
      { method: 'DELETE', errorMessage: '删除失败' },
    ).then((res) => ({ code: res.code, message: res.message, data: { message: res.message } })),
  )
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return result
}

/** 二级表条目写入培训台账：配了分类人员按人员写，没配按该部门培训名单在册参训人员写 */
export async function writeSopEntryLedgers(
  id: string,
  trainingDate: string,
): Promise<WriteResult<{ written: number; skipped: number }>> {
  const result = await writeOp('写入培训台账失败', () =>
    fetchHrApi<{
      code: number
      message: string
      data: { written: number; skipped: number }
    }>(`/hr/sop-training-entries/${id}/write-ledger`, {
      method: 'POST',
      body: JSON.stringify({ training_date: trainingDate }),
      errorMessage: '写入培训台账失败',
    }).then((res) => ({
      code: res.code,
      message: res.message,
      data: { written: res.data?.written ?? 0, skipped: res.data?.skipped ?? 0 },
    })),
  )
  if (result.ok) revalidatePath('/hr/training/sop-secondary')
  return result
}

/** 多条SOP生成一套培训材料（zip：通知+签到表+评估表，考核记录按考核方式——问答→问答实操记录表 / 笔试→试卷（题库有题才含））
 *  生成即完成：后端带出培训师、关联分类标签并置「已生成」
 *  stats 非空时评估表预填统计（不合格恒为 0）；缺省保持统计区空白 */
export async function generateSopTrainingMaterials(
  ids: string[],
  stats?: SopEvaluationStats | null,
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload('/hr/sop-training-entries/batch-materials', {
    method: 'POST',
    body: JSON.stringify(stats ? { ids, evaluation_stats: stats } : { ids }),
    errorMessage: '生成材料失败',
  })
  return { base64, filename: filename || 'SOP培训材料.zip' }
}

/** 生成材料弹窗预填用：勾选条目一套材料的应到人数（分类人员并集）与部门病产假数 */
export async function previewSopBatchMaterials(ids: string[]): Promise<SopMaterialsPreview> {
  const res = await fetchHrApi<{ code: number; message: string; data: SopMaterialsPreview }>(
    '/hr/sop-training-entries/materials-preview',
    { method: 'POST', body: JSON.stringify({ ids }), errorMessage: '获取统计基数失败' },
  )
  return res.data
}

/** SOP 二级表分类选项：本人创建的分类（清单 ∪ 打过的标签），人数按标签全量统计 */
export async function fetchSopClassifications(): Promise<{ code: number; message: string; data: SopClassificationOption[] }> {
  return fetchHrApi(`/hr/sop-training-entries/classifications`, { errorMessage: '获取分类失败' })
}

/** 分类人员：跨部门联动，只认本人打的标签，不按二级表记录的部门过滤；多分类取并集 */
export async function fetchSopPersonnel(classifications: string[]): Promise<{ code: number; message: string; data: SopPersonnelOption[] }> {
  const searchParams = new URLSearchParams()
  for (const c of classifications) searchParams.append('classification', c)
  return fetchHrApi(`/hr/sop-training-entries/personnel?${searchParams.toString()}`, { errorMessage: '获取分类人员失败' })
}

/** 导出二级表培训清单（xlsx） */
export async function exportSopTrainingEntries(params?: {
  record_id?: string
  department?: string
  status?: string
}): Promise<{ base64: string; filename: string }> {
  const qs = buildQueryString(params || {})
  const { base64, filename } = await fetchHrDownload(`/hr/sop-training-entries/export${qs}`, {
    errorMessage: '导出培训清单失败',
  })
  return { base64, filename: filename || 'SOP培训清单.xlsx' }
}

/** 按部门列培训岗位及各自的培训大类（入职培训页选择培训岗位用） */

// ─── 内训师台账 ───

export async function fetchTrainers(params?: {
  department?: string
  keyword?: string
  is_level1?: string
  page?: number
  page_size?: number
}): Promise<{ data: unknown[]; meta?: { total: number } }> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 50 })
  return fetchHrApi(`/hr/trainers${qs}`, { errorMessage: '获取内训师列表失败' })
}

export async function createTrainer(data: Record<string, unknown>) {
  return fetchHrApi('/hr/trainers', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '操作失败',
  })
}

export async function updateTrainer(id: string, data: Record<string, unknown>) {
  return fetchHrApi(`/hr/trainers/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '操作失败',
  })
}

export async function deleteTrainer(id: string): Promise<{ ok: true; data: void } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/trainers/${id}`, {
    method: 'DELETE',
    errorMessage: '删除失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除失败' }
  }
}

export async function clearTrainers() {
  return fetchHrApi('/hr/trainers', {
    method: 'DELETE',
    errorMessage: '清空失败',
  })
}

// ─── 部门培训人员表 ───

export async function fetchDeptTrainingPersonnel(params?: {
  department?: string
  keyword?: string
  page?: number
  page_size?: number
}): Promise<{ data: unknown[]; meta?: { total: number } }> {
  const qs = buildQueryString({ ...params, page: params?.page || 1, page_size: params?.page_size || 50 })
  return fetchHrApi(`/hr/dept-training-personnel${qs}`, { errorMessage: '获取部门培训人员失败' })
}

export async function createDeptTrainingPersonnel(data: Record<string, unknown>) {
  return fetchHrApi('/hr/dept-training-personnel', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '操作失败',
  })
}

export async function updateDeptTrainingPersonnel(id: string, data: Record<string, unknown>) {
  return fetchHrApi(`/hr/dept-training-personnel/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '操作失败',
  })
}

export async function deleteDeptTrainingPersonnel(id: string): Promise<{ ok: true; data: void } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/dept-training-personnel/${id}`, {
    method: 'DELETE',
    errorMessage: '删除失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除失败' }
  }
}

// 部门培训人员弹窗四个人员字段（培训管理员/部门负责人/安全员/一级培训师）的
// 下拉选项：该「体现部门」的在职名单人员。名单外的人前端保留手输。
export async function fetchDeptPersonnelNameOptions(displayDepartment: string): Promise<{ data: { names: string[] } }> {
  return fetchHrApi(`/hr/dept-training-personnel/name-options?display_department=${encodeURIComponent(displayDepartment)}`, {
    errorMessage: '获取人员选项失败',
  })
}

// ─── Employee Tags ───

export async function saveEmployeeTag(data: { employee_number: string; tag_name: string; action: 'add' | 'remove' }): Promise<{ code: number; message: string }> {
  return fetchHrApi('/hr/employee-tags', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '操作失败',
  })
}

// ─── 员工分类清单（下拉选项模式） ───

export async function fetchEmployeeClassifications(): Promise<{ code: number; message: string; data: EmployeeClassification[] }> {
  return fetchHrApi('/hr/employee-classifications', { errorMessage: '获取分类清单失败' })
}

export async function createEmployeeClassification(name: string): Promise<{ code: number; message: string; data: { id: string; name: string } }> {
  return fetchHrApi('/hr/employee-classifications', {
    method: 'POST',
    body: JSON.stringify({ name }),
    errorMessage: '新增分类失败',
  })
}

/** 分类改名：后端会把该分类下人员的同名标签一并改掉 */
export async function renameEmployeeClassification(id: string, name: string): Promise<{ code: number; message: string; data: { id: string; name: string } }> {
  return fetchHrApi(`/hr/employee-classifications/${id}`, {
    method: 'PUT',
    body: JSON.stringify({ name }),
    errorMessage: '保存失败',
  })
}

export async function deleteEmployeeClassification(id: string): Promise<{ ok: true; data: { code: number; message: string } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/employee-classifications/${id}`, {
    method: 'DELETE',
    errorMessage: '删除分类失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除分类失败' }
  }
}

export async function fetchClassificationMembers(id: string): Promise<{
  code: number; message: string; data: ClassificationMember[]
}> {
  return fetchHrApi(`/hr/employee-classifications/${id}/members`, { errorMessage: '获取分类人员失败' })
}

export async function removeClassificationMembers(id: string, employee_numbers: string[]): Promise<{ ok: true; data: {
  code: number; message: string; data: { removed: number }
} } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/employee-classifications/${id}/remove-members`, {
    method: 'POST',
    body: JSON.stringify({ employee_numbers }),
    errorMessage: '移除人员失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '移除人员失败' }
  }
}

/** 统筹总表一键生成全套培训材料（zip：通知+签到表+评估表，考核记录按考核方式——问答→问答实操记录表 / 笔试→试卷（题库有题才含））
 *  stats 非空时评估表预填统计（不合格恒为 0）；缺省保持统计区空白 */
export async function downloadSopMasterMaterials(
  recordId: string,
  stats?: SopEvaluationStats | null,
): Promise<{ base64: string; filename: string | null }> {
  const { base64, filename } = await fetchHrDownload(`/hr/sop-training-records/${recordId}/materials`, {
    method: 'POST',
    ...(stats ? { body: JSON.stringify({ evaluation_stats: stats }) } : {}),
  })
  return { base64, filename: filename || 'SOP全套培训材料.zip' }
}

/** 生成材料弹窗预填用：单条材料导出时的应到人数（主办部门名单∪涉及部门一级培训师）与病产假数 */
export async function previewSopMasterMaterials(recordId: string): Promise<SopMaterialsPreview> {
  const res = await fetchHrApi<{ code: number; message: string; data: SopMaterialsPreview }>(
    `/hr/sop-training-records/${recordId}/materials-preview`,
    { errorMessage: '获取统计基数失败' },
  )
  return res.data
}

// ─── 培训导出模板管理（hr:training:template）；上传向导的三个上传接口见 lib/api/hr/training.ts ───

export async function listTrainingExportTemplates(): Promise<{
  code: number; message: string; data: TrainingTemplateDef[]
}> {
  return fetchHrApi('/hr/training-export-templates', { errorMessage: '获取模板清单失败' })
}

export async function listTrainingExportTemplateVersions(key: string): Promise<{
  code: number; message: string; data: TrainingTemplateVersion[]
}> {
  return fetchHrApi(`/hr/training-export-templates/${encodeURIComponent(key)}/versions`, {
    errorMessage: '获取版本历史失败',
  })
}

export async function activateTrainingExportTemplateVersion(key: string, versionId: string): Promise<{ ok: true; data: {
  code: number; message: string; data: TrainingTemplateVersion
} } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(
    `/hr/training-export-templates/${encodeURIComponent(key)}/versions/${versionId}/activate`,
    { method: 'POST', errorMessage: '激活版本失败' },
  )
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '激活版本失败' }
  }
}

export async function restoreTrainingExportTemplateDefault(key: string): Promise<{
  code: number; message: string; data: null
}> {
  return fetchHrApi(`/hr/training-export-templates/${encodeURIComponent(key)}/restore-default`, {
    method: 'POST',
    errorMessage: '恢复默认失败',
  })
}

/** 下载模板文件：current（缺省）/ 历史版本 / 官方默认模板 */
export async function downloadTrainingExportTemplate(
  key: string,
  opts: { versionId?: string; isDefault?: boolean; fallbackName?: string } = {},
): Promise<{ base64: string; filename: string | null }> {
  const params = new URLSearchParams()
  if (opts.versionId) params.set('version_id', opts.versionId)
  if (opts.isDefault) params.set('default', 'true')
  const qs = params.toString()
  const { base64, filename } = await fetchHrDownload(
    `/hr/training-export-templates/${encodeURIComponent(key)}/file${qs ? `?${qs}` : ''}`,
  )
  return { base64, filename: filename || opts.fallbackName || '模板.docx' }
}
