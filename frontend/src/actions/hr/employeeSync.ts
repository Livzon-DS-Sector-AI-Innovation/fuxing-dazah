'use server'

import { revalidatePath } from 'next/cache'
import type {
  EmployeeSyncConfig, EmployeeSyncStats, RosterFollowConfig, RosterFollowConfigInput,
  RosterFollowMode, RosterFollowPreview, RosterFollowSource,
  TrainingRosterFilterOptions, TrainingRosterFilters,
} from '@/types/hr'
import { rosterFiltersToParams } from '@/lib/hr'
import { fetchHrApi, fetchHrDownload } from './_helpers'

// ─── 员工档案多维表格同步 ───

export async function fetchEmployeeSyncConfig(): Promise<{ data: EmployeeSyncConfig }> {
  return fetchHrApi('/hr/employee-sync/config', { errorMessage: '加载员工档案同步配置失败' })
}

export async function saveEmployeeSyncConfig(input: {
  enabled: boolean
  app_token: string
  source_table_id: string
  headcount_table_id?: string
}): Promise<{ data: EmployeeSyncConfig; message: string }> {
  const res = await fetchHrApi<{ data: EmployeeSyncConfig; message: string }>(
    '/hr/employee-sync/config',
    {
      method: 'PUT',
      body: JSON.stringify(input),
      errorMessage: '保存同步配置失败',
    },
  )
  revalidatePath('/hr/settings')
  revalidatePath('/hr/profile')
  revalidatePath('/hr/headcount')
  // 离职台账页头也服务端渲染「绑定状态 + 上次同步时间」，绑定/同步后要一并失效
  revalidatePath('/hr/departure')
  return res
}

export async function triggerEmployeeSync(): Promise<{ data: EmployeeSyncStats; message: string }> {
  const res = await fetchHrApi<{ data: EmployeeSyncStats; message: string }>(
    '/hr/employee-sync/sync',
    { method: 'POST', errorMessage: '同步失败' },
  )
  revalidatePath('/hr/profile')
  revalidatePath('/hr/headcount')
  revalidatePath('/hr/departure')
  return res
}

export interface TrainingRosterRow {
  employee_number: string
  name: string
  department: string
  actual_department?: string | null
  team?: string | null
  position: string
  duty?: string | null
  /** 报表用职级：后端按职级（S13及以上）+职务自动计算 */
  report_level?: string | null
  job_category?: string | null
  variety?: string | null
  concurrent_departments?: string | null
  concurrent_variety?: string | null
  education?: string | null
  graduation_date?: string | null
  /** 学校（2026-12-18 起名单可编辑，进名单复制档案初值） */
  school?: string | null
  /** 专业（名单可编辑，可留空——高中学历没有专业） */
  major?: string | null
  status_category?: string | null
  /** 人员状态（在职/离职/试用期…）：随员工档案同步。名单页和下载的 Excel 不显示这一列，接口照常返回 */
  status: string
  /** 员工状态：在岗 / 产假 / 病假 / 事假（只在名单上维护，缺省在岗；与随档案同步的「人员状态」不是一回事） */
  work_status?: string | null
  work_start_date?: string | null
  factory_entry_date?: string | null
  livo_entry_date?: string | null
  hire_date?: string | null
  departure_date?: string | null
  certificates?: string | null
  qualifications?: string[] | null
  training_id?: string | null
  dept_head_trainer?: string | null
  safety_training_date?: string | null
  safety_training_score?: string | null
  culture_training_date?: string | null
  gmp_training_date?: string | null
  /** 人员分类标签名（随名单行下发；不含已移除的） */
  tags?: string[]
  /** 生效的例外模式（空串/缺省 = 跟随全局字段规则） */
  follow_mode?: RosterFollowMode
  /** 例外来源：member 按工号 / department 按名单体现部门（缺省 = 无例外） */
  follow_source?: RosterFollowSource
}

export async function fetchTrainingRoster(params?: {
  department?: string
  keyword?: string
  page?: number
  page_size?: number
  /** 列头筛选（与「下载名单」同口径） */
  filters?: TrainingRosterFilters
  /** 仅名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入（其他页面不要传） */
  include_no_variety?: boolean
}): Promise<{
  data: TrainingRosterRow[]
  meta?: {
    total: number
    scoped_departments?: string[] | null
    /** 全局已设为跟随员工档案的字段 */
    follow_fields?: string[]
    /** 可跟随员工档案的字段范围（档案里没有来源的字段不在此列，只能在名单维护） */
    followable_fields?: string[]
  }
}> {
  const qs = new URLSearchParams()
  if (params?.department) qs.set('department', params.department)
  if (params?.keyword) qs.set('keyword', params.keyword)
  if (params?.page) qs.set('page', String(params.page))
  qs.set('page_size', String(params?.page_size ?? 20))
  if (params?.include_no_variety) qs.set('include_no_variety', 'true')
  for (const [key, value] of Object.entries(rosterFiltersToParams(params?.filters ?? {}))) {
    qs.set(key, value)
  }
  return fetchHrApi(`/hr/employee-sync/training-roster?${qs.toString()}`, {
    errorMessage: '加载培训人员名单失败',
  })
}

/** 培训人员名单列头筛选的下拉选项：各可筛选列在名单上出现过的取值（后端按数据范围聚合）。 */
export async function fetchTrainingRosterFilterOptions(params?: {
  /** 仅名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入（其他页面不要传） */
  include_no_variety?: boolean
}): Promise<TrainingRosterFilterOptions> {
  const qs = params?.include_no_variety ? '?include_no_variety=true' : ''
  const res = await fetchHrApi<{ code: number; message: string; data: TrainingRosterFilterOptions }>(
    `/hr/employee-sync/training-roster/filter-options${qs}`,
    { errorMessage: '加载名单筛选选项失败' },
  )
  return res.data || {}
}

/** 取全量名单（自动翻页）：选人/通知/统计等无翻页 UI 的场景必须用它，防止超过单页上限时静默漏人。 */
export async function fetchAllTrainingRoster(params?: {
  department?: string
  keyword?: string
}): Promise<{ data: TrainingRosterRow[]; scoped_departments: string[] | null }> {
  const pageSize = 500
  const rows: TrainingRosterRow[] = []
  let scoped: string[] | null = null
  for (let page = 1; ; page += 1) {
    const res = await fetchTrainingRoster({ ...params, page, page_size: pageSize })
    rows.push(...(res.data || []))
    scoped = res.meta?.scoped_departments ?? null
    const total = res.meta?.total ?? 0
    if (!(res.data || []).length || rows.length >= total) break
  }
  return { data: rows, scoped_departments: scoped }
}

/**
 * 培训取人用的部门清单：培训人员名单上出现过的体现部门（有非离职人员的），按培训系统的
 * 部门顺序排（后端排好，页面直接用）。
 * 培训管理里「选部门带人」的下拉都取它，不取部门表——受训名单按名单的体现部门取人，
 * 部门表里的部门名在名单上可能根本没有（新旧组织架构并存），选了带不出人。
 */
export async function fetchTrainingRosterDepartments(): Promise<{
  data: { department: string; member_count: number }[]
}> {
  return fetchHrApi('/hr/employee-sync/training-roster/departments', {
    errorMessage: '加载培训部门清单失败',
  })
}

/**
 * 名单编辑弹窗的选项：「体现部门 / 实际部门」下拉 = 部门表的全部部门，「职位」下拉 = 职位表的
 * 全部职位，都按培训系统的部门顺序排（后端排好，页面直接用）；「品种 / 兼任品种」下拉共用
 * 一份 = 名单上出现过的值（「——」也是一项，表示没有品种；按名称排，「——」在最前）。
 * 全量、不按数据范围过滤——数据范围只管培训管理员能改谁，不管能把人改成哪个部门；
 * 也不取组织架构 / 职位表自己的接口：那两个按范围收敛，纯培训角色没有读权限、调不通。
 * 需要培训管理权限（谁能编辑名单谁才能取）。
 */
export async function fetchTrainingRosterEditOptions(): Promise<{
  data: {
    departments: string[]
    positions: { department: string; name: string }[]
    varieties: string[]
  }
}> {
  return fetchHrApi('/hr/employee-sync/training-roster/edit-options', {
    errorMessage: '加载名单编辑选项失败',
  })
}

/** 编辑名单条目。结构化返回、不 throw：生产构建下 'use server' 抛错的中文会被脱敏成
 * digest 文案，后端的「职位不能为空」/ 数据范围 403 等提示到不了用户眼前。 */
export async function updateTrainingRosterEntry(
  employee_number: string,
  data: Partial<TrainingRosterRow>,
): Promise<{ ok: true; message: string } | { ok: false; error: string }> {
  try {
    const res = await fetchHrApi<{ message: string }>(
      `/hr/employee-sync/training-roster/${encodeURIComponent(employee_number)}`,
      {
        method: 'PUT',
        body: JSON.stringify(data),
        errorMessage: '保存失败',
      },
    )
    revalidatePath('/hr/training/personnel')
    return { ok: true, message: res.message || '已保存' }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '保存失败' }
  }
}

/** 保存「调整顺序」抽屉里拖出的整部门顺序（列表、下载名单、花名册、个人培训登记表同序）；
 * reset=true 恢复默认排序（职位自动序）。结构化返回、不 throw，同 updateTrainingRosterEntry。 */
export async function reorderTrainingRoster(input: {
  department: string
  employeeNumbers?: string[]
  reset?: boolean
}): Promise<{ ok: true; message: string } | { ok: false; error: string }> {
  try {
    const res = await fetchHrApi<{ message: string }>(
      '/hr/employee-sync/training-roster/reorder',
      {
        method: 'PUT',
        body: JSON.stringify({
          department: input.department,
          employee_numbers: input.employeeNumbers,
          reset: input.reset ?? false,
        }),
        errorMessage: '保存顺序失败',
      },
    )
    revalidatePath('/hr/training/personnel')
    return { ok: true, message: res.message || '已保存' }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '保存顺序失败' }
  }
}

export async function fetchTrainingRosterFollowConfig(): Promise<{ data: RosterFollowConfig }> {
  return fetchHrApi('/hr/employee-sync/training-roster/follow-config', {
    errorMessage: '加载名单跟随规则失败',
  })
}

/** 保存名单跟随规则。apply=false 只预览影响（不落库）；apply=true 保存并立即按规则覆盖一遍。
 * 需要系统配置权限（hr:settings:manage）。 */
export async function saveTrainingRosterFollowConfig(
  input: RosterFollowConfigInput,
): Promise<{ data: RosterFollowConfig & { preview: RosterFollowPreview }; message: string }> {
  const res = await fetchHrApi<{ data: RosterFollowConfig & { preview: RosterFollowPreview }; message: string }>(
    '/hr/employee-sync/training-roster/follow-config',
    {
      method: 'PUT',
      body: JSON.stringify(input),
      errorMessage: '保存名单跟随规则失败',
    },
  )
  if (input.apply) revalidatePath('/hr/training/personnel')
  return res
}

/** 导出培训人员名单 Excel（含报表用职级列；学校/专业是名单列、性别按工号回查员工档案补上），按当前筛选范围导出全量。
 * 只负责取数：返回 base64 + 文件名，文件落地由客户端组件调 downloadBase64File 完成
 * （'use server' 环境无 window，不能在这里触发浏览器下载）。 */
export async function exportTrainingRoster(params?: {
  department?: string
  keyword?: string
  /** 列头筛选：与列表同一组条件，下载的就是列表当前筛选出的那些人 */
  filters?: TrainingRosterFilters
  /** 仅名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入（其他页面不要传） */
  include_no_variety?: boolean
}): Promise<{ base64: string; filename: string | null }> {
  const qs = new URLSearchParams()
  if (params?.department) qs.set('department', params.department)
  if (params?.keyword) qs.set('keyword', params.keyword)
  if (params?.include_no_variety) qs.set('include_no_variety', 'true')
  for (const [key, value] of Object.entries(rosterFiltersToParams(params?.filters ?? {}))) {
    qs.set(key, value)
  }
  return fetchHrDownload(
    `/hr/employee-sync/training-roster/export?${qs.toString()}`,
    { errorMessage: '下载培训人员名单失败' },
  )
}
