/**
 * 安全模块（新员工三级安全培训档案）的 API 契约类型。
 * 与后端 app/modules/safety/schemas/ 的 ArchiveOut / LevelProgressOut / ChangeLogOut 对齐。
 */

/** 三级：公司级 / 部门级 / 班组级 */
export type LevelCode = 'company' | 'department' | 'team'

/** 档案总状态（后端 constants.STATUS_*） */
export type ArchiveStatus =
  | '待建档'
  | '待启动'
  | '引导中'
  | '待签上岗证'
  | '已归档'
  | '触达失败'
  | '停滞'
  | '已终止'

/** 级次进度状态（后端 constants.LEVEL_*） */
export type LevelStatus =
  | '待启动'
  | '待确认时间'
  | '待约课'
  | '培训中'
  | '待考试'
  | '待成绩回流'
  | '待补考'
  | '待签字'
  | '已完成'

export const LEVEL_NAMES: Record<LevelCode, string> = {
  company: '公司级',
  department: '部门级',
  team: '班组级',
}

const ARCHIVE_STATUSES: ArchiveStatus[] = [
  '待建档', '待启动', '引导中', '待签上岗证', '已归档', '触达失败', '停滞', '已终止',
]

export const ARCHIVE_STATUS_OPTIONS: { value: ArchiveStatus; label: string }[] = ARCHIVE_STATUSES.map(
  (value) => ({ value, label: value }),
)

export const LEVEL_OPTIONS: { value: LevelCode; label: string }[] = (
  Object.keys(LEVEL_NAMES) as LevelCode[]
).map((value) => ({ value, label: LEVEL_NAMES[value] }))

/** 档案上的一条异常标记（如未解析到飞书账号、部门未配安全员） */
export interface SafetyIssue {
  code: string
  message: string
  field: string | null
}

/** 班组级培训师的一位候选（M2 确认前只是候选） */
export interface TrainerCandidate {
  employee_number: string | null
  name: string
  position: string | null
  source_rule: string
}

export interface SafetyArchive {
  id: string
  archive_no: string
  employee_number: string
  name: string
  department: string
  team: string | null
  position: string
  employment_type: string | null
  hire_date: string
  feishu_user_id: string | null
  company_trainer_name: string | null
  company_trainer_feishu_user_id: string | null
  department_trainer_name: string | null
  department_trainer_feishu_user_id: string | null
  team_trainer_name: string | null
  team_trainer_feishu_user_id: string | null
  department_manager_name: string | null
  department_manager_feishu_user_id: string | null
  current_level: LevelCode | null
  overall_status: ArchiveStatus
  approved_work_date: string | null
  archived_at: string | null
  archived_by_name: string | null
  remark: string | null
  issues: SafetyIssue[] | null
  transit_progress_record_id: string | null
  transit_level_record_ids: Record<string, string> | null
  transit_synced_at: string | null
  transit_sync_error: string | null
  created_at: string
}

export interface TrainingContentItem {
  item_no: number
  text: string
}

export interface LevelProgress {
  id: string
  archive_id: string
  level_code: LevelCode
  level_status: LevelStatus
  required_hours: number
  /** 十进制数按字符串序列化 */
  actual_hours: string | number | null
  /** 选中的培训日集合（ISO 日期字符串，升序；M6 预选，培训师可改） */
  scheduled_dates: string[] | null
  training_start_date: string | null
  training_end_date: string | null
  level_started_date: string | null
  level_completed_date: string | null
  training_content_version: string | null
  training_content_snapshot: TrainingContentItem[] | null
  trainer_confirmed_name: string | null
  trainer_confirmed_feishu_user_id: string | null
  trainer_confirmed_at: string | null
  trainer_candidates: TrainerCandidate[] | null
}

/** 一场考试尝试（后端 ExamSessionOut）：每次补考一行，成绩以最近取到分为准 */
export interface ExamSession {
  session_no: number
  level_code: LevelCode
  status: '待作答' | '已取分' | '已作废'
  invited_at: string | null
  /** 十进制数按字符串序列化 */
  score: string | number | null
  result: '合格' | '不合格' | null
  pass_score: number
  pass_score_version: string
  wjx_jid: number | null
  wjx_index: number | null
  submitted_at: string | null
  fetched_at: string | null
}

/** 一个签字点的存证（后端 SignRecordOut）：状态、应签人、签字时间与退回情况 */
export interface SignRecord {
  id: string
  level_code: string
  sign_role: 'educatee' | 'educator' | 'manager'
  signee_name: string | null
  status: '待建行' | '待签' | '已取证' | '不一致' | '已作废'
  bitable_record_id: string | null
  card_edition: number
  signer_name: string | null
  signed_at: string | null
  captured_at: string | null
  return_count: number
  last_returned_at: string | null
  uncertain: boolean
  error: string | null
}

export interface ChangeLog {
  id: string
  archive_id: string | null
  entity: string
  entity_id: string
  field_name: string
  old_value: string | null
  new_value: string | null
  operator_type: string
  operator_name: string
  reason: string | null
  changed_at: string
}

/** 卡片类型（后端 constants.CARD_*） */
export type CardType =
  | 'welcome'
  | 'task'
  | 'notice'
  | 'team_confirm'
  | 'correction'
  | 'result'
  | 'exam_invite'
  | 'exam_result'
  | 'sign'
  | 'work_cert'

export const CARD_NAMES: Record<CardType, string> = {
  welcome: '欢迎卡',
  task: '确定培训时间卡',
  notice: '上课通知卡',
  team_confirm: '班组级确认卡',
  correction: '待补正卡',
  result: '结果卡',
  exam_invite: '考试邀请卡',
  exam_result: '成绩卡',
  sign: '签字卡',
  work_cert: '上岗证卡',
}

/** 卡片投递状态（后端 constants.DELIVERY_*） */
export type CardDeliveryStatus =
  | 'pending'
  | 'sending'
  | 'sent'
  | 'unreachable'
  | 'failed'
  | 'lost'
  | 'superseded'

/** 出口表里的一张卡：发给谁、发没发出去、试了几次、卡在哪 */
export interface CardDelivery {
  id: string
  card_type: CardType
  level_code: LevelCode | null
  /** 受众：employee / company_trainer / dept_trainer / team_trainer / safety_office / result */
  audience: string
  /** 收件人的飞书 user_id；发送时才确定 */
  recipient_feishu_user_id: string | null
  status: CardDeliveryStatus
  attempts: number
  error: string | null
  created_at: string
  sent_at: string | null
  /** 退避或静默时段结束后下次再试的时间 */
  next_attempt_at: string | null
}

/** 员工对进度总表「本人那一行」的查看权限（运行状态，不记变更） */
export interface AccessStatus {
  /** 已给哪个账号开通 */
  granted_to: string | null
  attempts: number
  error: string | null
}

export interface SafetyArchiveDetail extends SafetyArchive {
  levels: LevelProgress[]
  change_logs: ChangeLog[]
  cards: CardDelivery[]
  exam_sessions: ExamSession[]
  sign_records: SignRecord[]
  access: AccessStatus
}

export interface SafetyArchiveListParams {
  /** 总状态 */
  status?: string
  /** 部门全名（精确匹配） */
  department?: string
  /** 当前级次：company / department / team */
  level?: string
  /** 档案编号、工号或姓名 */
  keyword?: string
  /** 只看有未完成必修线上任务的档案（L3） */
  required_pending?: boolean
  page?: number
  page_size?: number
}

// ── 在线学习（L1：课程库；学习与计时在 L2）──

/** 课程级次标签（company/department/team 之外还有不挂级的 common） */
export type LearnLevelTag = 'company' | 'department' | 'team' | 'common'
/** 课程状态 */
export type LearnCourseStatus = 'draft' | 'published' | 'unpublished'
/** 媒体处理状态（六态固定） */
export type LearnMediaStatus = 'uploading' | 'pending' | 'processing' | 'ready' | 'untranscoded' | 'failed'

export interface LearnMedia {
  id: string
  media_type: 'video' | 'doc'
  original_filename: string
  extension: string
  content_type: string
  size_bytes: number
  sha256: string
  status: LearnMediaStatus
  attempts: number
  duration_seconds: number | null
  width: number | null
  height: number | null
  page_count: number | null
  last_error: string | null
  processed_at: string | null
  created_at: string
  updated_at: string
}

export interface LearnLesson {
  id: string
  course_id: string
  title: string
  lesson_type: 'video' | 'doc'
  media_id: string | null
  media_status: LearnMediaStatus | null
  media_filename: string | null
  /** 版本号：换媒体 +1（L2 据此要求重学），改标题不变 */
  version: number
  position: number
}

export interface LearnCourse {
  id: string
  title: string
  level_tag: LearnLevelTag
  is_required: boolean
  description: string | null
  status: LearnCourseStatus
  published_at: string | null
  lesson_count: number
  total_duration_seconds: number | null
  lesson_status_counts: Record<string, number>
  created_at: string
  updated_at: string
}

export interface LearnCourseDetail extends LearnCourse {
  lessons: LearnLesson[]
}

export interface LearnAdminAssignment {
  id: string
  employee_no: string
  employee_name: string
  department: string | null
  course_id: string
  course_title: string
  level_tag: string
  is_required: boolean
  archive_id: string | null
  archive_level: string | null
  status: string
  deadline_at: string | null
  started_at: string | null
  completed_at: string | null
  card_dedupe_version: number
  studied_seconds: number
  card_status: string | null
}

export interface LearnAssignResult {
  created: number
  skipped: { employee_no: string; reason: string }[]
  no_account: string[]
  /** 在职名单里找不到的目标（工号 dict 带 employee_no、部门 dict 带 department，都带 reason） */
  unknown_targets?: { employee_no?: string; department?: string; reason: string }[]
}

export interface LearnCourseListParams {
  level?: string
  status?: string
  keyword?: string
  page?: number
  page_size?: number
}

// ── 培训记录（L3：每一级 = 线下培训日＋线上学习条目，按时间排在一起）──

export interface OfflineDay {
  date: string
  is_scheduled: boolean
  actual_hours: number | null
  trainer: string | null
  level_status: string
}

export interface OnlineEntry {
  date: string
  course_title: string
  lesson_title: string
  record_type: string
  studied_seconds: number
  is_required: boolean
  /** 该（任务, 小节）是否学完——条目是小节级的，与导出样张口径一致 */
  course_completed: boolean
  challenge_issued: number
  challenge_passed: number
  challenge_timeout: number
  /** 该任务核验方式：face（有底照且人脸通过过）/ tap */
  verification_method: 'face' | 'tap'
}

export interface LevelTrainingRecords {
  level_code: string
  offline_days: OfflineDay[]
  online_entries: OnlineEntry[]
  online_total_seconds: number
}

export interface TrainingTimelineItem {
  kind: 'offline' | 'online'
  date: string
  level_code: string
  // 线下日
  is_scheduled?: boolean | null
  actual_hours?: number | null
  trainer?: string | null
  level_status?: string | null
  // 线上条目
  course_title?: string | null
  lesson_title?: string | null
  record_type?: string | null
  studied_seconds?: number | null
  is_required?: boolean | null
  course_completed?: boolean | null
  challenge_issued?: number | null
  challenge_passed?: number | null
  challenge_timeout?: number | null
  /** 该任务核验方式：face（有底照且人脸通过过）/ tap */
  verification_method?: 'face' | 'tap' | null
}

export interface SafetyTrainingRecords {
  levels: LevelTrainingRecords[]
  timeline: TrainingTimelineItem[]
  online_total_seconds: number
  required_pending_levels: string[]
  required_pending_count: number
}

// ── 工人端（/learn，L2 起；类型与后端契约一一对应，api 层 re-export）──

export interface WorkerMe {
  name: string
  department: string | null
  employee_no: string
  today_seconds: number
  total_seconds: number
  pending_count: number
}

export interface WorkerAssignment {
  id: string
  course_id: string
  course_title: string
  level_tag: string
  is_required: boolean
  status: string
  deadline_at: string | null
  completed_at: string | null
  studied_seconds: number
  /** 学到第几节（当前版本里已开始/已学的最大序号；没开始为 0） */
  last_lesson_position: number
}

export interface WorkerLessonState {
  lesson_id: string
  title: string
  lesson_type: 'video' | 'doc'
  position: number
  version: number
  studied_seconds: number
  completed: boolean
  unlocked: boolean
  review_mode: boolean
}

export interface WorkerAssignmentDetail extends WorkerAssignment {
  archive_id: string | null
  archive_level: string | null
  card_status: string | null
  lessons: WorkerLessonState[]
}

export interface WorkerChallenge {
  challenge_id: string
  remaining_seconds: number
  /** tap 点按 / face 人脸（L4）——前端据此渲染不同遮罩 */
  challenge_type: 'tap' | 'face'
}

export interface WorkerSessionView {
  session_token: string
  status: string
  review_mode?: boolean
  boundary?: number | null
  page?: number | null
  challenge: WorkerChallenge | null
}

export interface WorkerHeartbeatView {
  session_status: string
  recorded_seconds: number
  boundary: number | null
  page: number | null
  challenge: WorkerChallenge | null
  lesson_completed: boolean
  abnormal: boolean
  /** 本拍为什么没记：daily_cap（单日上限）/ wall_cap（会话余额用完）；有值应暂停并明说原因 */
  not_recorded_reason: 'daily_cap' | 'wall_cap' | null
}

export interface FaceConsentView {
  consent: { version: string; notice: string; consent: string; sha256: string }
  enrolled: boolean
  face_mode: 'required' | 'optional' | 'off'
  liveness_enabled: boolean
  id_check_enabled: boolean
  warning: string | null
}

export interface WorkerRecordItem {
  date: string
  course_title: string
  lesson_title: string
  record_type: 'video' | 'doc'
  recorded_seconds: number
  completed: boolean
}

export interface WorkerRecords {
  summary: Record<string, { video: number; doc: number }>
  challenge_stats: { issued: number; passed: number; timeout: number; all_responded: boolean }
  items: WorkerRecordItem[]
  page: number
  page_size: number
  total: number
}

// ── 学习台账（L4-05）──

export interface LedgerRow {
  id: string
  employee_no: string
  employee_name: string
  department: string | null
  course_id: string
  course_title: string
  level_tag: string
  level_label: string
  is_required: boolean
  lesson_total: number
  lesson_done: number
  progress_percent: number
  video_seconds: number
  doc_seconds: number
  total_seconds: number
  status: 'not_started' | 'in_progress' | 'completed' | 'paused' | 'abnormal' | string
  base_status: string
  overdue: boolean
  paused_reason: string | null
  deadline_at: string | null
  started_at: string | null
  completed_at: string | null
  face_issued: number
  face_passed: number
  face_failed: number
  /** 该人是否注册了有效底照（「未注册底照」列态用） */
  face_enrolled: boolean
  tap_issued: number
  tap_passed: number
  tap_timeout: number
  card_status: string | null
  last_study_at: string | null
  abnormal_at: string | null
  abnormal_reason: string | null
  resolved_at: string | null
}

export interface LedgerDetailEvent {
  event_type: string
  detail: string | null
  created_at: string
}

export interface LedgerDetailSnapshot {
  id: string
  kind: string
  result: string
  score: number | null
  created_at: string
  has_image: boolean
}

export interface LedgerDetail {
  id: string
  employee_no: string
  employee_name: string
  department: string | null
  course_title: string
  level_tag: string
  is_required: boolean
  status: string
  deadline_at: string | null
  started_at: string | null
  completed_at: string | null
  studied_seconds: number
  card_status: string | null
  archive_id: string | null
  lessons: {
    lesson_id: string
    title: string
    lesson_type: string
    position: number
    version: number
    studied_seconds: number
    completed: boolean
  }[]
  events: LedgerDetailEvent[]
  snapshots: LedgerDetailSnapshot[]
  verification: { face_issued?: number; face_passed?: number; face_failed?: number; tap_issued?: number; tap_passed?: number; tap_timeout?: number }
  /** 状态与列表同一口径（异常/暂停优先显示） */
  paused_reason: string | null
  abnormal_at: string | null
  abnormal_reason: string | null
  resolved_at: string | null
}

export interface SnapshotRow {
  id: string
  employee_no: string
  employee_name: string
  kind: string
  result: string
  score: number | null
  created_at: string
  has_image: boolean
}

/** 台账筛选下拉里的一门课程（GET /learn/ledger/filters） */
export interface LedgerFilterCourse {
  id: string
  title: string
}

/** 台账筛选选项：当前台账里出现过的部门（HR 归一名）与课程（不含已撤回任务） */
export interface LedgerFilterOptions {
  departments: string[]
  courses: LedgerFilterCourse[]
}

// ── 模块设置（L4-06）──

export interface SafetySettingsMetaField {
  field: string
  key: string
  label: string
  description: string
  type: string
  group: string
  default: unknown
  read_only: boolean
  min?: number
  max?: number
  unit?: string
  options?: string[]
}

export interface SafetySettingsView {
  values: Record<string, unknown>
  descriptions: Record<string, string>
  meta: Record<string, SafetySettingsMetaField>
  runtime: {
    face_credentials_configured: boolean
    transcoder_ready: boolean
    active_learners: number
    face_warning: string
  }
}

// ── 手动操作与配置（设置页「手动操作／部门安全员／培训内容」页签、档案列表页）──

/** 一轮建档扫描的统计（后端 ScanStatsOut） */
export interface SafetyScanStats {
  enabled: boolean
  skipped_reason: string
  scanned: number
  built: number
  failed: number
  duplicates: number
  transit_synced: number
  transit_failed: number
}

/** 一轮调度的统计（后端 DispatchStatsOut） */
export interface SafetyDispatchStats {
  events_retried: number
  archives_repaired: number
  cards_sent: number
  cards_unreachable: number
  cards_retrying: number
  cards_failed: number
  cards_lost: number
  cards_deferred: number
  welcome_backfilled: number
  correction_cards: number
  skipped_reason: string
  access_granted: number
  access_failed: number
  access_exhausted: number
  transit_synced: number
  transit_failed: number
  transit_breaker_tripped: boolean
}

/** 一轮跟进的统计（后端 FollowupRoundStatsOut） */
export interface SafetyFollowupRoundStats {
  archives_scanned: number
  cases_found: number
  reminders_sent: number
  reminders_suppressed: number
  global_reminders: number
  stalled_marked: number
  skipped_reason: string
}

/** 一条部门安全员配置（后端 DeptOfficerOut） */
export interface SafetyDeptOfficer {
  department_name: string
  leader_name: string | null
  supervising_leader_name: string | null
  safety_officer_name: string | null
}

/** 新增／覆盖一个部门的配置（后端 DeptOfficerIn）：没传的字段保持原值，传 null 表示清空 */
export interface SafetyDeptOfficerInput {
  department_name: string
  leader_name?: string | null
  supervising_leader_name?: string | null
  safety_officer_name?: string | null
}

/** 一条培训内容条目（后端 TrainingContentItemOut） */
export interface SafetyTrainingContentItem {
  item_no: number
  text: string
}

/** 某一级的培训内容清单（后端 TrainingContentOut；预置受控数据，只读） */
export interface SafetyTrainingContent {
  level_code: LevelCode
  level_name: string
  required_hours: number
  version: string | null
  items: SafetyTrainingContentItem[]
}

// ── 档案更正（后端 ArchiveCorrectionIn：必须填原因，逐字段留痕；已归档一律拒绝）──

/** 可更正的档案字段（后端 CorrectionFieldsIn 白名单；字段之外的会被 422 拒绝） */
export type SafetyCorrectionFieldKey =
  | 'company_trainer_name'
  | 'department_trainer_name'
  | 'team_trainer_name'
  | 'department_manager_name'
  | 'feishu_user_id'

/** 档案字段的更正值：只传要改的（当前值在档案详情里，改回原值等于没改、不留痕） */
export type SafetyCorrectionFields = Partial<Record<SafetyCorrectionFieldKey, string | null>>

/** 一级的培训记录更正（后端 LevelCorrectionIn）：三项至少改一项、不能传 null */
export interface SafetyLevelCorrection {
  level_code: LevelCode
  training_start_date?: string
  training_end_date?: string
  actual_hours?: number
}

/** 一次档案更正的请求体（后端 ArchiveCorrectionIn）：原因必填，其余至少做一项 */
export interface SafetyCorrectionPayload {
  reason: string
  fields?: SafetyCorrectionFields
  levels?: SafetyLevelCorrection[]
  /** 重置补考：级次须停在「待补考」且补考次数已用完、最新一场已取分不合格 */
  exam_resets?: { level_code: LevelCode }[]
  /** 重开考试：级次须停在「待成绩回流」且最新一场「待作答」没取到分；作废旧场次、新开一场并推卷 */
  exam_reopens?: { level_code: LevelCode }[]
  /** 重置签字点：删行重建、重发签字卡（已取证的也作废，证据留存） */
  sign_resets?: { level_code: string; sign_role: string }[]
}

// ── 责任书在线签发（R1）──

/** 一个责任书模板版本（后端 RespTemplateOut） */
export interface RespTemplate {
  id: string
  name: string
  audience: string
  version: number
  sha256: string
  status: 'active' | 'retired'
  remark: string | null
  created_at: string
}

/** 一条签署任务（后端 RespTaskOut） */
export interface RespTask {
  id: string
  title: string
  year: number
  template_id: string
  template_version: number
  template_sha256: string
  scope_kind: 'all' | 'departments'
  scope_payload: { departments?: string[]; skipped_unresolved?: number } | null
  kind: 'annual' | 'onboarding'
  status: 'in_progress' | 'completed' | 'closed'
  total_count: number
  signed_count: number
  frozen_count: number
  created_at: string
}

/** 发起结果（后端 RespTaskCreatedOut） */
export interface RespTaskCreated {
  task: RespTask
  created_count: number
  skipped_unresolved: number
}

/** 催签结果（后端 RespRemindOut）：本次新排出去的签署卡张数 */
export interface RespRemindResult {
  queued: number
}

/** 台账里的一条签署记录（后端 RespLedgerItemOut） */
export interface RespLedgerItem {
  id: string
  task_id: string
  resp_no: string
  employee_no: string
  employee_name: string
  department: string
  status: '待建行' | '待签' | '已取证' | '已固化' | '不一致' | '已作废'
  return_count: number
  signer_user_id: string | null
  signed_at: string | null
  frozen_sha256: string | null
  created_at: string
}

/** 签署进度统计（后端 RespStatsOut） */
export interface RespStats {
  total: number
  signed: number
  unsigned: number
  inconsistent: number
  frozen: number
  voided: number
  sign_rate: number
}

/** 任务详情（后端 RespTaskDetailOut） */
export interface RespTaskDetail {
  task: RespTask
  records: {
    id: string
    resp_no: string
    employee_no: string
    employee_name: string
    department: string
    status: RespLedgerItem['status']
  }[]
}
