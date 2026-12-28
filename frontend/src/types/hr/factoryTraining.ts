/** 厂级培训两级化（一级集中 + 部门二级转训）类型定义。 */

import type { AssessmentQuestion } from './assessmentQuestions'

export interface FactoryLevel1RosterRow {
  employee_number: string
  name: string
  department: string
  roles: string[]
  reasons: string[]
}

/**
 * 手动移出的一级人员：名单表里那一行的快照，「已移出」列表按它展示、可恢复。
 * was_extra：这个人原本是手动补进来的（规则名单里没有他），恢复时要补回手动补充。
 */
export interface FactoryLevel1Exclusion extends FactoryLevel1RosterRow {
  was_extra?: boolean
}

export interface FactoryDeptPlanItem {
  mode: 'level1_all' | 'level2' | 'none'
  trainers: string[]
  member_count: number
}

/** 授课人（年度计划「培训师」列里的名单员工）：不是学员，不进任何级别的签到表 */
export interface FactoryLecturer {
  employee_number: string
  name: string
}

/** 二级培训师：默认=该部门参加一级培训的角色人，登记时可改 */
export interface FactoryLevel2Trainer {
  employee_number: string
  name: string
  role: string
}

export interface FactoryLevel1RosterResult {
  /** 学员名单（授课人不在其中） */
  rows: FactoryLevel1RosterRow[]
  dept_plan: Record<string, FactoryDeptPlanItem>
  warnings: string[]
  suggested_departments: string[]
  /** 这次培训的授课人（名单里对应的员工） */
  lecturers?: FactoryLecturer[]
}

/** 批次关联的年度计划明细现在的值（随批次接口下发） */
export interface FactoryBatchPlanItem {
  /** 明细是否已从年度计划里删除（删了就没有可同步的内容） */
  is_deleted: boolean
  content_and_textbook: string | null
  /** 实施日期（对应批次的一级培训日期） */
  confirm_date: string | null
  /** 培训师（对应批次的授课人） */
  position_and_count: string | null
}

/**
 * 计划明细保存带到执行批次的结果：synced 是按计划改了的项（培训主题 / 一级培训日期 / 授课人），
 * skipped 是没带的项和原因（年度计划这项是空的、二级场次早于新日期等）
 */
export interface PlanBatchSyncResult {
  synced: string[]
  skipped: { field: string; label: string; reason: string }[]
}

/** 年度计划重传 Excel 后带到培训执行的汇总：有项目没带过去时页面弹窗逐条说明（row 是 Excel 行号） */
export interface PlanUploadBatchSync {
  synced_rows: number
  skipped: { row: number; field: string; label: string; reason: string }[]
}

export interface FactoryTrainingBatch {
  id: string
  year: number
  plan_item_id: string | null
  /**
   * 关联的年度计划明细现在的值（没关联明细为 null）：批次的培训主题 / 一级培训日期 / 授课人
   * 是发起执行那一刻从明细带过来的，页面拿它对比出「与年度计划不一致」的项
   */
  plan_item?: FactoryBatchPlanItem | null
  subject: string
  /** 培训师（授课人）文本：年度计划明细带出，发起执行时可改 */
  trainer_text: string | null
  initiator_department: string
  level1_date: string | null
  /** 一级面授开始时间 HH:mm（2026-12-23 培训时间规则：计划培训方式含面授时可选；null=没选） */
  level1_time_start?: string | null
  /** 一级面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调） */
  level1_time_end?: string | null
  /** 双模式（面授+自学）的一级自学时间 [开始ISO, 结束ISO]；空=没选 */
  level1_self_study_dates?: string[]
  /** 关联计划明细的培训方式（只读带出）：弹窗据此条件渲染钟点/自学时间 */
  plan_training_method?: string | null
  /** 关联计划明细的课时（只读带出）：选开始时间时自动算结束时间用 */
  plan_duration_hours?: number | null
  level1_all_departments: string[]
  level1_include_roles: string[] | null
  /** 一级名单里的学员（授课人不在其中） */
  level1_roster: FactoryLevel1RosterRow[]
  level1_meta: {
    warnings?: string[]
    dept_plan?: Record<string, FactoryDeptPlanItem>
  }
  level1_extras: { employee_number: string; name: string }[]
  /** 手动移出的人：不在一级名单里，刷新名单也不会回来，可恢复 */
  level1_exclusions: FactoryLevel1Exclusion[]
  /** 授课人名单：不是学员，二级名单也不带出他们 */
  lecturers: FactoryLecturer[]
  /**
   * 这场培训实际的考核方式（批次上改过的原值）：null=跟随年度计划，''=不出考核材料，'问答' / '笔试'
   */
  assessment_method_override: string | null
  /** 年度计划明细「考核方式」列的主方式（没填为 null） */
  plan_assessment_method: string | null
  /** 材料上实际写的考核方式：改过用改的，没改过用年度计划的 */
  assessment_method: string | null
  assessment_method_source: 'batch' | 'plan'
  /** 这场培训的考核题目（一级材料的考核材料与考核矩阵共用） */
  assessment_questions: AssessmentQuestion[]
  status: string
  remark: string | null
  /** 最近一次按一级名单写入培训台账的时间（null=还没写过） */
  level1_ledgers_written_at: string | null
  /** 「满分设置」：一级问答实操记录表上恒满分、算进优秀人数、不参与随机的人（只能是一级名单里的学员） */
  level1_full_score_names?: string[]
  created_at: string | null
  updated_at: string | null
  level1_count?: number
  level2_total?: number
  level2_done?: number
  /** 培训目的（厂级一级输入，各部门二级复用；写入问答实操/评估材料——通知/签到表模板本身没有这个项目，不写） */
  training_purpose?: string | null
}

export interface FactoryDeptRecord {
  id: string
  batch_id: string
  department: string
  /** 场次名称（同部门多场/分批次转训时的标识；null=默认场次） */
  session_name: string | null
  trainer_employee_number: string | null
  trainer_name: string | null
  /** 该部门的二级培训师（首位同步到上面单人两列） */
  trainers: FactoryLevel2Trainer[]
  training_date: string | null
  /** 该场面授开始时间 HH:mm（2026-12-23 培训时间规则：面授/双模式可选；纯自学不用） */
  time_start?: string | null
  /** 该场面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调） */
  time_end?: string | null
  /** 双模式部门级自学时间 [开始ISO, 结束ISO]（登记弹窗按部门选，套用该部门全部场次） */
  self_study_dates?: string[]
  trainees: { employee_number: string; name: string }[]
  /** 该场按分类拉人时选的标签（保存时快照，回显用；null=未按标签/手动名单） */
  classification_tags: string[] | null
  /** 该场单独点选的人员快照（与标签取并集；都空=全量人员）；保存时快照，回显用 */
  manual_personnel: { employee_number: string; name: string }[] | null
  status: string
  /**
   * 这个部门自己选的考核题目：null=用批次（一级）那套；[] 这个部门明确清空（考题区空白手写/不出试卷）
   */
  assessment_questions: AssessmentQuestion[] | null
  /** 「满分设置」：这场二级转训的问答实操记录表上恒满分的人（只能这场参训名单里选） */
  full_score_names?: string[]
  ledgers_written_at: string | null
  /** 最近修改时间（分场次弹窗乐观锁 opened_at 用它） */
  updated_at: string | null
}

/** 分场次安排的一行（带 recordId=改已有场，不带=新建） */
export interface FactoryDeptSessionRowInput {
  record_id?: string | null
  session_name?: string | null
  training_date?: string | null
  /** 该场面授开始时间 HH:mm（2026-12-23：面授/双模式可选；传空串=清除） */
  time_start?: string | null
  /** 该场面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调；传空串=清除） */
  time_end?: string | null
  classification_tags?: string[] | null
  /** 单独点选的工号（与 classification_tags 取并集；两者都空=全量人员） */
  manual_employee_numbers?: string[] | null
}

/** 一个部门的场次整批保存（列表=提交后的全量场次，列表外的已有场次会被删除） */
export interface FactoryDeptSessionsSyncInput {
  department: string
  /** 二级培训师（部门级，套用到提交的全部场次）；须已参加一级培训 */
  trainers?: { employee_number: string; name: string; role?: string }[]
  /**
   * 双模式部门级自学时间 [开始ISO, 结束ISO]（2026-12-23）：套用到操作人可见的全部场次，
   * 只写进材料、不触发任何功能；传空列表=清除
   */
  self_study_dates?: string[] | null
  sessions: FactoryDeptSessionRowInput[]
  /** 弹窗打开时该部门场次的最新 updated_at（乐观锁：后端发现之后有变更则 422） */
  opened_at?: string | null
}

export interface FactoryBatchDetail extends FactoryTrainingBatch {
  records: FactoryDeptRecord[]
}

export interface FactoryCoverageResult {
  total_active: number
  covered_count: number
  uncovered: { employee_number: string; name: string; department: string }[]
  /** 手动移出的人（没被二级转训覆盖到的）：不算漏训，单列出来 */
  excluded: { employee_number: string; name: string; department: string }[]
  excluded_count: number
}

export interface FactoryBatchCreateInput {
  year: number
  plan_item_id?: string | null
  include_roles?: string[] | null
  subject: string
  /** 培训师（授课人）：缺省取年度计划明细的「培训师」列，传空串=这场没有授课人 */
  trainer_text?: string | null
  initiator_department: string
  level1_date?: string | null
  /** 一级面授开始时间 HH:mm（2026-12-23：计划培训方式含面授时可选） */
  level1_time_start?: string | null
  /** 一级面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调） */
  level1_time_end?: string | null
  /** 双模式的一级自学时间 [开始ISO, 结束ISO]；不选不传 */
  level1_self_study_dates?: string[] | null
  level1_all_departments?: string[]
  remark?: string | null
}

export interface FactoryBatchUpdateInput {
  year?: number
  include_roles?: string[] | null
  subject?: string
  trainer_text?: string | null
  initiator_department?: string
  level1_date?: string | null
  /** 一级面授开始时间 HH:mm；传空串=清除（2026-12-23 培训时间规则） */
  level1_time_start?: string | null
  /** 一级面授结束时间 HH:mm；传空串=清除 */
  level1_time_end?: string | null
  /** 双模式的一级自学时间 [开始ISO, 结束ISO]；传空列表=清除 */
  level1_self_study_dates?: string[] | null
  level1_all_departments?: string[]
  status?: string
  remark?: string | null
  /** 这场培训实际的考核方式：'问答' / '笔试' / ''（不出考核材料）；null=回到跟随年度计划 */
  assessment_method?: string | null
  /** 培训目的（厂级一级输入，各部门二级复用；写入问答实操/评估材料——通知/签到表模板本身没有这个项目，不写） */
  training_purpose?: string | null
}

/** 一条待转训的培训内容（转训通知用） */
export interface FactoryCascadeContent {
  batch_id: string
  subject: string
  level1_date: string | null
  /** 已登记的二级转训日期 */
  training_date: string | null
  trainers: string[]
}

export interface FactoryCascadeDepartment {
  department: string
  /** 培训管理员；reachable 只在预览里有——能不能在飞书找到这个人 */
  admins: { name: string; reachable?: boolean }[]
  contents: FactoryCascadeContent[]
}

/** 转训通知发送前的确认清单 */
export interface FactoryCascadePreview {
  departments: FactoryCascadeDepartment[]
  content_count: number
  no_admin_departments: string[]
}

/** 转训通知发送结果：谁收到了、哪些部门和人没发出去 */
export interface FactoryCascadeSendResult {
  department_count: number
  content_count: number
  notified: string[]
  no_admin_departments: string[]
  unreachable_admins: string[]
  failed_admins: string[]
}
