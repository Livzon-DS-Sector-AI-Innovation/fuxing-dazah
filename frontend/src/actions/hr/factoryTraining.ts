'use server'

import type {
  FactoryBatchCreateInput,
  FactoryBatchDetail,
  FactoryBatchUpdateInput,
  FactoryCascadePreview,
  FactoryCascadeSendResult,
  FactoryCoverageResult,
  FactoryDeptSessionsSyncInput,
  FactoryLevel1Exclusion,
  FactoryLevel1RosterResult,
  FactoryLevel2Trainer,
} from '@/types/hr/factoryTraining'
import type { AssessmentQuestion } from '@/types/hr/assessmentQuestions'
import type { SopEvaluationStats, SopPersonnelOption } from '@/types/hr'
import { fetchHrApi, fetchHrDownload } from './_helpers'
import { buildQueryString } from './_utils'

// ─── 只读计算（培训通知页复用，hr:training:read） ───

/**
 * 建议勾选「全员参加一级」的部门：无在职一级培训师、无法开展二级转训的部门。
 * departments 是培训人员名单上的体现部门清单——一级名单按体现部门取人，
 * 发起部门/全员部门的下拉选项取它，不取部门表（名单里没有的部门名选了带不出人）。
 */
export async function fetchFactoryLevel1Suggestions(): Promise<{
  departments: string[]
  suggested_departments: string[]
  warnings: string[]
}> {
  const res = await fetchHrApi<{
    code: number
    data: { departments: string[]; suggested_departments: string[]; warnings: string[] }
  }>(
    '/hr/factory-training/suggest-level1-departments',
    { errorMessage: '获取建议部门失败' },
  )
  return res.data
}

/**
 * 合成厂级一级培训名单（预览不落库）：发起部门全员+勾选部门全员+三角色，按工号去重。
 * rows 只有学员，授课人单独在 lecturers 里（讲课的人不是学员，不进签到表）。
 */
export async function previewFactoryLevel1Roster(params: {
  initiator_department: string
  level1_all_departments?: string[]
  include_roles?: string[] | null
  /** 关联培训执行批次时传批次的手动补人：改勾选重算后名单口径仍与批次一致 */
  extras?: { employee_number: string; name: string }[]
  /** 关联培训执行批次时传批次的手动移出：改勾选重算后这些人仍然不在名单里 */
  exclusions?: { employee_number: string; name: string }[]
  /** 授课人（培训师文本）：名单里对应的人不当学员带出 */
  trainer_text?: string
}): Promise<FactoryLevel1RosterResult> {
  const res = await fetchHrApi<{ code: number; data: FactoryLevel1RosterResult }>(
    '/hr/factory-training/level1-roster',
    {
      method: 'POST',
      body: JSON.stringify({
        initiator_department: params.initiator_department,
        level1_all_departments: params.level1_all_departments || [],
        include_roles: params.include_roles ?? null,
        extras: params.extras || [],
        exclusions: params.exclusions || [],
        trainer_text: params.trainer_text || null,
      }),
      errorMessage: '合成一级名单失败',
    },
  )
  return res.data
}

// ─── 批次管理（权限与 SOP 培训同一套口径：查看=培训查看、生成材料=培训文档、其余操作=培训管理；
//     单独的「厂级培训」权限对全部接口照常有效） ───

export async function fetchFactoryBatches(params?: { year?: number; plan_item_id?: string }): Promise<FactoryBatchDetail[]> {
  const qs = buildQueryString({ ...params })
  const res = await fetchHrApi<{ code: number; data: FactoryBatchDetail[] }>(
    `/hr/factory-training/batches${qs}`,
    { errorMessage: '获取厂级培训批次失败' },
  )
  return res.data
}

export async function fetchFactoryBatch(batchId: string): Promise<FactoryBatchDetail> {
  const res = await fetchHrApi<{ code: number; data: FactoryBatchDetail }>(
    `/hr/factory-training/batches/${batchId}`,
    { errorMessage: '获取批次详情失败' },
  )
  return res.data
}

export async function createFactoryBatch(data: FactoryBatchCreateInput): Promise<{
  batch: FactoryBatchDetail
  warnings: string[]
  level2_created: string[]
}> {
  const res = await fetchHrApi<{
    code: number
    message: string
    data: FactoryBatchDetail & { warnings: string[]; level2_created: string[] }
  }>('/hr/factory-training/batches', {
    method: 'POST',
    body: JSON.stringify(data),
    errorMessage: '创建批次失败',
  })
  const { warnings, level2_created, ...batch } = res.data
  return { batch: batch as FactoryBatchDetail, warnings, level2_created }
}

export async function updateFactoryBatch(
  batchId: string,
  data: FactoryBatchUpdateInput,
): Promise<{ batch: FactoryBatchDetail; warnings: string[]; level2_created: string[]; level2_removed: string[] }> {
  const res = await fetchHrApi<{
    code: number
    message: string
    data: FactoryBatchDetail & { warnings: string[]; level2_created: string[]; level2_removed: string[] }
  }>(`/hr/factory-training/batches/${batchId}`, {
    method: 'PUT',
    body: JSON.stringify(data),
    errorMessage: '更新批次失败',
  })
  const { warnings, level2_created, level2_removed, ...batch } = res.data
  return { batch: batch as FactoryBatchDetail, warnings, level2_created, level2_removed }
}

export async function deleteFactoryBatch(batchId: string): Promise<{ ok: true; data: { message: string } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi<{ code: number; message: string }>(
      `/hr/factory-training/batches/${batchId}`,
      { method: 'DELETE', errorMessage: '删除批次失败' },
    )
    return { ok: true, data: { message: res.message } }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除批次失败' }
  }
}

export async function refreshFactoryBatchRoster(
  batchId: string,
): Promise<{ batch: FactoryBatchDetail; warnings: string[] }> {
  const res = await fetchHrApi<{
    code: number
    message: string
    data: FactoryBatchDetail & { warnings: string[] }
  }>(`/hr/factory-training/batches/${batchId}/roster/refresh`, {
    method: 'POST',
    errorMessage: '刷新名单失败',
  })
  const { warnings, ...batch } = res.data
  return { batch: batch as FactoryBatchDetail, warnings }
}

export async function setFactoryBatchExtras(
  batchId: string,
  extras: { employee_number: string; name: string }[],
): Promise<{ batch: FactoryBatchDetail; warnings: string[] }> {
  const res = await fetchHrApi<{
    code: number
    message: string
    data: FactoryBatchDetail & { warnings: string[] }
  }>(`/hr/factory-training/batches/${batchId}/roster/extras`, {
    method: 'PUT',
    body: JSON.stringify({ extras }),
    errorMessage: '保存手动补充失败',
  })
  const { warnings, ...batch } = res.data
  return { batch: batch as FactoryBatchDetail, warnings }
}

/**
 * 移出一级名单人员：传全量移出名单（规则带进来的、手动补的都可以移）。
 * 移出的人不进一级名单和材料，刷新名单也不会回来；恢复=把他从名单里去掉再保存。
 */
export async function setFactoryBatchExclusions(
  batchId: string,
  exclusions: FactoryLevel1Exclusion[],
): Promise<{ batch: FactoryBatchDetail; warnings: string[]; message: string }> {
  const res = await fetchHrApi<{
    code: number
    message: string
    data: FactoryBatchDetail & { warnings: string[] }
  }>(`/hr/factory-training/batches/${batchId}/roster/exclusions`, {
    method: 'PUT',
    body: JSON.stringify({ exclusions }),
    errorMessage: '移出人员失败',
  })
  const { warnings, ...batch } = res.data
  return { batch: batch as FactoryBatchDetail, warnings, message: res.message }
}

/**
 * 保存这场培训的考核题目（传全量；空数组=清除）。
 * 一级材料的考核材料和考核矩阵录成绩用的是这同一套题。
 */
export async function setFactoryBatchQuestions(
  batchId: string,
  questions: AssessmentQuestion[],
): Promise<FactoryBatchDetail> {
  const res = await fetchHrApi<{ code: number; message: string; data: FactoryBatchDetail }>(
    `/hr/factory-training/batches/${batchId}/questions`,
    { method: 'PUT', body: JSON.stringify({ questions }), errorMessage: '保存考核题目失败' },
  )
  return res.data
}

export async function fetchFactoryBatchCoverage(batchId: string): Promise<FactoryCoverageResult> {
  const res = await fetchHrApi<{ code: number; data: FactoryCoverageResult }>(
    `/hr/factory-training/batches/${batchId}/coverage`,
    { errorMessage: '获取覆盖核查失败' },
  )
  return res.data
}

/**
 * 二级转训选题的题目池：一级培训生成的题——批次上存的那套 + 题库里按这场培训的
 * 培训主题归档的题；其他题库的题目不在池里（12-10 用户口径：二级只能选一级生成的题库）。
 */
export async function fetchFactoryQuestionPool(
  batchId: string,
): Promise<{ subject: string; questions: AssessmentQuestion[] }> {
  const res = await fetchHrApi<{ code: number; data: { subject: string; questions: AssessmentQuestion[] } }>(
    `/hr/factory-training/batches/${batchId}/question-pool`,
    { errorMessage: '获取题目池失败' },
  )
  return res.data
}

/**
 * 保存一个部门二级转训的考核题目（按部门存）。
 * questions 传列表 = 存这个部门自己的那套（空数组 = 明确清空）；传 null = 回到用批次（一级）那套。
 * 生成二级材料时没自选的部门用批次那套题。返回整份批次详情（含各部门 records）。
 */
export async function setFactoryRecordQuestions(
  batchId: string,
  recordId: string,
  questions: AssessmentQuestion[] | null,
): Promise<FactoryBatchDetail> {
  const res = await fetchHrApi<{ code: number; message: string; data: FactoryBatchDetail }>(
    `/hr/factory-training/batches/${batchId}/records/${recordId}/questions`,
    { method: 'PUT', body: JSON.stringify({ questions }), errorMessage: '保存考核题目失败' },
  )
  return res.data
}

// ─── 二级转训材料（培训通知 + 培训签到表 + 培训效果评估表） ───

/**
 * 一个部门的材料打包 zip；须先登记转训日期与参训名单（没登记后端返回 422 提示）。
 * stats 缺省 = 效果评估表按默认口径预填（名单人员全部实到，优秀/合格按比例）；
 * 传 null = 统计区留空；传具体数字 = 按弹窗里改过的写。
 */
export async function exportFactoryRecordMaterials(
  batchId: string,
  recordId: string,
  stats?: SopEvaluationStats | null,
): Promise<{ base64: string; filename: string }> {
  const body =
    stats === undefined ? undefined : stats === null ? { blank: true } : { evaluation_stats: stats }
  const { base64, filename } = await fetchHrDownload(
    `/hr/factory-training/batches/${batchId}/records/${recordId}/materials`,
    {
      method: 'POST',
      errorMessage: '生成二级转训材料失败',
      ...(body ? { body: JSON.stringify(body) } : {}),
    },
  )
  return { base64, filename: filename || '二级转训材料.zip' }
}

/** 已登记的部门各出一套，按部门分文件夹打包 zip；未登记的部门跳过 */
export async function exportFactoryBatchMaterials(
  batchId: string,
): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(
    `/hr/factory-training/batches/${batchId}/materials`,
    { method: 'POST', errorMessage: '打包二级转训材料失败' },
  )
  return { base64, filename: filename || '二级转训材料.zip' }
}

// ─── 一级培训材料（培训通知 + 培训签到表 + 培训效果评估表） ───

/**
 * 一级培训的一套材料打包 zip；须先填一级培训日期（没填后端返回 422 提示）。
 * stats 口径同二级材料：缺省=评估表按默认全员实到预填；传 null=统计区留空。
 */
export async function exportFactoryLevel1Materials(
  batchId: string,
  stats?: SopEvaluationStats | null,
): Promise<{ base64: string; filename: string }> {
  const body =
    stats === undefined ? undefined : stats === null ? { blank: true } : { evaluation_stats: stats }
  const { base64, filename } = await fetchHrDownload(
    `/hr/factory-training/batches/${batchId}/level1-materials`,
    {
      method: 'POST',
      errorMessage: '生成一级培训材料失败',
      ...(body ? { body: JSON.stringify(body) } : {}),
    },
  )
  return { base64, filename: filename || '一级培训材料.zip' }
}

// ─── 转训通知（按部门汇总，飞书通知各部门培训管理员） ───

/** 发送前的确认清单：各部门的待转训内容、培训管理员，以及每个人能不能在飞书找到 */
export async function fetchFactoryCascadeNotifyPreview(planId: string): Promise<FactoryCascadePreview> {
  const res = await fetchHrApi<{ code: number; data: FactoryCascadePreview }>(
    `/hr/factory-training/plans/${planId}/cascade-notify-preview`,
    { errorMessage: '获取转训通知清单失败' },
  )
  return res.data
}

/** 给每位培训管理员发一条飞书卡片，返回谁收到了、哪些部门和人没发出去 */
export async function sendFactoryCascadeNotify(planId: string): Promise<FactoryCascadeSendResult> {
  const res = await fetchHrApi<{ code: number; data: FactoryCascadeSendResult }>(
    `/hr/factory-training/plans/${planId}/cascade-notify`,
    { method: 'POST', errorMessage: '发送转训通知失败' },
  )
  return res.data
}

// ─── 二级转训记录 ───

// 写操作统一结构化返回（review 6）：'use server' 生产构建会把 throw 的错误脱敏成英文摘要，
// 这里改成 {ok:false, error} 把中文原因带回页面（同 sopDirectory.ts 的 write() 口径）
type WriteResult<T> =
  | { ok: true; data: T; message: string }
  | { ok: false; error: string }

async function writeOp<T>(
  fallback: string,
  run: () => Promise<{ code: number; message: string; data: T }>,
): Promise<WriteResult<T>> {
  try {
    const res = await run()
    return { ok: true, data: res.data, message: res.message }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : fallback }
  }
}

/** 登记弹窗的培训场次整批保存（日期 + 标签/全量选人）：返回整份批次详情 + trainees_dropped */
export async function syncFactoryDeptSessions(
  batchId: string,
  data: FactoryDeptSessionsSyncInput,
): Promise<WriteResult<{ detail: FactoryBatchDetail; traineesDropped: number }>> {
  return writeOp('保存培训场次失败', async () => {
    const res = await fetchHrApi<{
      code: number
      message: string
      data: FactoryBatchDetail & { trainees_dropped?: number }
    }>(
      `/hr/factory-training/batches/${batchId}/dept-sessions`,
      { method: 'PUT', body: JSON.stringify(data), errorMessage: '保存培训场次失败' },
    )
    const { trainees_dropped, ...detail } = res.data
    return {
      code: res.code,
      message: res.message,
      data: { detail, traineesDropped: trainees_dropped ?? 0 },
    }
  })
}

export async function updateFactoryDeptRecord(
  batchId: string,
  recordId: string,
  data: {
    /** 二级培训师（须已参加一级培训），传空数组=清除 */
    trainers?: FactoryLevel2Trainer[]
    trainer_employee_number?: string | null
    trainer_name?: string | null
    training_date?: string | null
    trainees?: { employee_number: string; name: string }[]
    status?: string
    /** 场次名称（改名用）；空串=改回默认场次 */
    session_name?: string | null
  },
): Promise<{ message: string; traineesDropped: number }> {
  const res = await fetchHrApi<{ code: number; message: string; data: { trainees_dropped?: number } }>(
    `/hr/factory-training/batches/${batchId}/records/${recordId}`,
    { method: 'PUT', body: JSON.stringify(data), errorMessage: '更新二级转训记录失败' },
  )
  return { message: res.message, traineesDropped: res.data?.trainees_dropped ?? 0 }
}

// ─── 分类标签拉人（与 SOP 二级表同一套口径，分批次转训用） ───

/** 当前用户的分类选项（清单+打过的标签）与人数；只认本人创建的、跨部门联动 */
export async function fetchFactoryClassificationOptions(): Promise<
  { tag_name: string; count: number }[]
> {
  const res = await fetchHrApi<{ code: number; data: { tag_name: string; count: number }[] }>(
    '/hr/factory-training/classification-options',
    { errorMessage: '获取分类选项失败' },
  )
  return res.data
}

/** 按分类拉人（可传多个取并集）：排除离职/待审批与非在岗，数据范围同培训名单 */
export async function fetchFactoryClassificationPersonnel(
  classification: string[],
): Promise<SopPersonnelOption[]> {
  const params = new URLSearchParams()
  for (const c of classification) params.append('classification', c)
  const res = await fetchHrApi<{ code: number; data: SopPersonnelOption[] }>(
    `/hr/factory-training/classification-personnel?${params.toString()}`,
    { errorMessage: '按分类拉人失败' },
  )
  return res.data
}

export async function writeFactoryRecordLedgers(
  batchId: string,
  recordId: string,
): Promise<{ message: string; written: number; skipped: number }> {
  const res = await fetchHrApi<{
    code: number
    message: string
    data: { written: number; skipped: number }
  }>(`/hr/factory-training/batches/${batchId}/records/${recordId}/write-ledger`, {
    method: 'POST',
    errorMessage: '写入培训台账失败',
  })
  return {
    message: res.message,
    written: res.data?.written ?? 0,
    skipped: res.data?.skipped ?? 0,
  }
}

export async function writeFactoryLevel1Ledgers(
  batchId: string,
): Promise<WriteResult<{ written: number; skipped: number; writtenAt: string | null }>> {
  return writeOp('一级名单写入培训台账失败', async () => {
    const res = await fetchHrApi<{
      code: number
      message: string
      data: { written: number; skipped: number; level1_ledgers_written_at: string | null }
    }>(`/hr/factory-training/batches/${batchId}/write-level1-ledger`, {
      method: 'POST',
      errorMessage: '一级名单写入培训台账失败',
    })
    return {
      code: res.code,
      message: res.message,
      data: {
        written: res.data?.written ?? 0,
        skipped: res.data?.skipped ?? 0,
        writtenAt: res.data?.level1_ledgers_written_at ?? null,
      },
    }
  })
}
