import type { AssessmentQuestion } from './assessmentQuestions'

export interface Employee {
  id: string
  employee_number: string
  name: string
  /** 飞书头像（后端按工号对齐通讯录账号带出；列表 / 详情接口有，没对齐到账号的为空） */
  avatar_url?: string | null
  domain_account?: string
  department: string
  position: string
  duty?: string
  report_grade?: string
  job_category?: string
  certificates?: string
  level?: string
  gender?: string
  native_place?: string
  ethnicity?: string
  marital_status?: string
  household_type?: string
  status_category?: string
  hr_analysis?: string
  birth_year?: number
  birth_month?: number
  birth_day?: number
  work_start_date?: string
  hire_date: string
  graduation_date?: string
  departure_date?: string
  departure_reason?: string
  company_tenure?: string
  education?: string
  classification?: string
  school?: string
  major?: string
  degree_type?: string
  graduation_certificate?: string
  id_card?: string
  id_card_expiry?: string
  current_address?: string
  contract_start_date?: string
  contract_end_date?: string
  phone?: string
  emergency_contact_name?: string
  emergency_contact_phone?: string
  emergency_contact_relation?: string
  transfer_history?: string
  status: string
  feishu_record_id?: string
  feishu_synced_at?: string
  /** 是否重点岗位（影响试用期时长/应交证件清单） */
  is_key_position?: boolean | null
  /** 直属上级姓名 */
  direct_manager_name?: string | null
  /** 来源候选人（招聘入职回链），可用于跳转候选人详情页 */
  candidate_id?: string
  created_at?: string
  updated_at?: string
  /** 从出生日期动态计算的年龄（优先于飞书静态值） */
  computed_age?: number
  /** 从入职日期动态计算的司龄，格式如"3年5个月" */
  computed_tenure?: string
  /** 转正到期日（试用期员工；显式值优先否则入职+3月-1天） */
  computed_probation_end?: string
  /** 距转正到期天数（负数=已过期；非试用期为空） */
  computed_probation_days_left?: number
}

export interface EmployeeCreateInput {
  employee_number: string
  name: string
  domain_account?: string
  department: string
  position: string
  job_category?: string
  level?: string
  gender?: string
  native_place?: string
  ethnicity?: string
  marital_status?: string
  household_type?: string
  status_category?: string
  hr_analysis?: string
  birth_year?: number
  birth_month?: number
  birth_day?: number
  work_start_date?: string
  hire_date: string
  graduation_date?: string
  education?: string
  classification?: string
  school?: string
  major?: string
  degree_type?: string
  graduation_certificate?: string
  id_card?: string
  id_card_expiry?: string
  current_address?: string
  contract_start_date?: string
  contract_end_date?: string
  phone?: string
  emergency_contact_name?: string
  emergency_contact_phone?: string
  emergency_contact_relation?: string
  transfer_history?: string
  status?: string
}

export interface EmployeeUpdateInput {
  employee_number?: string
  name?: string
  domain_account?: string
  department?: string
  position?: string
  job_category?: string
  level?: string
  gender?: string
  native_place?: string
  ethnicity?: string
  marital_status?: string
  household_type?: string
  status_category?: string
  hr_analysis?: string
  birth_year?: number
  birth_month?: number
  birth_day?: number
  work_start_date?: string
  hire_date?: string
  graduation_date?: string
  education?: string
  classification?: string
  school?: string
  major?: string
  degree_type?: string
  graduation_certificate?: string
  id_card?: string
  id_card_expiry?: string
  current_address?: string
  contract_start_date?: string
  contract_end_date?: string
  phone?: string
  emergency_contact_name?: string
  emergency_contact_phone?: string
  emergency_contact_relation?: string
  transfer_history?: string
  status?: string
  probation_end_date?: string | null
  regularization_date?: string
  departure_date?: string
  departure_reason?: string
}

export interface EmployeeListResponse {
  code: number
  message: string
  data: Employee[]
  meta?: {
    page: number
    page_size: number
    total: number
  }
}

/** 员工筛选面板：各可枚举字段的现有取值（后端聚合，跟随数据变化） */
export interface EmployeeFilterOptions {
  department?: string[]
  position?: string[]
  duty?: string[]
  job_category?: string[]
  level?: string[]
  report_grade?: string[]
  status_category?: string[]
  gender?: string[]
  ethnicity?: string[]
  native_place?: string[]
  marital_status?: string[]
  household_type?: string[]
  education?: string[]
  degree_type?: string[]
  classification?: string[]
  school?: string[]
  major?: string[]
  hr_analysis?: string[]
}

/**
 * 员工档案字段级筛选（筛选面板状态）：
 * 下拉/文本为单值；日期范围为 [起, 止]（YYYY-MM-DD）；出生年份为 [起年, 止年]。
 */
export interface EmployeeFieldFilters {
  position?: string
  duty?: string
  job_category?: string
  level?: string
  report_grade?: string
  status_category?: string
  gender?: string
  ethnicity?: string
  native_place?: string
  marital_status?: string
  household_type?: string
  education?: string
  degree_type?: string
  classification?: string
  school?: string
  major?: string
  hr_analysis?: string
  domain_account?: string
  departure_reason?: string
  age_min?: number
  age_max?: number
  birth_year?: [number, number]
  graduation_date?: [string, string]
  work_start_date?: [string, string]
  hire_date?: [string, string]
  departure_date?: [string, string]
  contract_start_date?: [string, string]
  contract_end_date?: [string, string]
}

/**
 * 员工列表/导出共用的筛选参数（导出与列表同口径，保证所见即所得）。
 * 住在 types 而非 actions：client 侧工具（lib/hr/employeeFilters）需要引用它，
 * 从 'use server' 模块引类型会让 turbopack 的 client 依赖图触碰 server action 边界。
 */
export interface EmployeeFilterParams {
  department?: string
  status?: string
  keyword?: string
  /** 仅「未归类」人员（部门为空或不在部门表中）；对应档案页独立的「未归类」页签 */
  uncategorized_only?: boolean
  // ── 字段级筛选（档案筛选面板；下拉精确匹配，选项来自 filter-options）──
  position?: string
  duty?: string
  job_category?: string
  level?: string
  report_grade?: string
  status_category?: string
  gender?: string
  ethnicity?: string
  native_place?: string
  marital_status?: string
  household_type?: string
  education?: string
  degree_type?: string
  classification?: string
  school?: string
  major?: string
  hr_analysis?: string
  domain_account?: string
  departure_reason?: string
  age_min?: number
  age_max?: number
  birth_year_min?: number
  birth_year_max?: number
  hire_date_after?: string
  hire_date_before?: string
  work_start_date_after?: string
  work_start_date_before?: string
  graduation_date_after?: string
  graduation_date_before?: string
  departure_date_after?: string
  departure_date_before?: string
  contract_start_date_after?: string
  contract_start_date_before?: string
  contract_end_date_after?: string
  contract_end_date_before?: string
}

/** 员工异动记录（晋升/转岗/产假复岗等，档案页行内「异动记录」维护） */
export interface EmployeeTransfer {
  id?: string
  employee_id?: string
  transfer_type: string
  from_department?: string | null
  to_department?: string | null
  from_position?: string | null
  to_position?: string | null
  effective_date: string
  reason?: string | null
}

/** 离职台账筛选下拉选项（部门/离职类型现有取值，后端聚合） */
export interface DepartureFilterOptions {
  departments?: string[]
  offboarding_types?: string[]
}

/** 入职台账筛选下拉选项（入职年份现有取值，后端聚合） */
export interface OnboardingFilterOptions {
  years?: number[]
}

/** 入职培训下拉候选（与入职台账列表同源：员工档案 + 在职） */
export interface TrainingCandidate {
  id: string
  employee_id: string
  employee_number: string
  name: string
  department: string
  position: string
  hire_date: string | null
  education: string | null
  school: string | null
  graduation_date: string | null
  /** 入职台账记录来源；无台账记录时为「新入职」 */
  source: string
  /** 已完成入职培训：最近一次职位变动生效日期之后存在入职培训记录表导出写入的记录 */
  prejob_completed: boolean
  /** 职位变动记录（晋升/转岗/产假复岗），按生效日期降序，[0] 为最近一次 */
  transfers: EmployeeTransfer[]
}

/** 部门下的培训岗位及其培训大类（岗位培训关联表与 SOP 目录取并集） */
export interface EmployeeResponse {
  code: number
  message: string
  data: Employee
}

export interface SyncStatusResponse {
  code: number
  message: string
  data: {
    local_total: number
    feishu_total: number
    synced_count: number
    unsynced_count: number
    conflict_count: number
    last_sync_at: string | null
  }
}

/** 部门负责人 / 分管领导的账号就绪状态（能否按姓名解析到飞书账号，与后端 department_manager_status 对齐）：
 *  ok 就绪 / no_account 未登录过系统（收不到）/ ambiguous 同名多账号（不会发）/ left 已离职（会发给已离职的人） */
export type ManagerAccountStatus = 'ok' | 'no_account' | 'ambiguous' | 'left'

export interface Department {
  id: string
  name: string
  code: string
  description?: string
  /** 部门负责人 */
  department_manager_name?: string | null
  /** 分管领导 */
  supervising_leader_name?: string | null
  /** 账号就绪状态；没填姓名时为空串 */
  manager_account_status?: ManagerAccountStatus | ''
  leader_account_status?: ManagerAccountStatus | ''
  employee_count?: number
  created_at?: string
  updated_at?: string
}

export interface DepartmentCreateInput {
  name: string
  code: string
  description?: string
}

export interface DepartmentUpdateInput {
  name?: string
  code?: string
  description?: string
  /** 传 null 表示清空（undefined 会被 JSON.stringify 丢弃，后端按「不更新」处理） */
  department_manager_name?: string | null
  supervising_leader_name?: string | null
}

export interface DepartmentListResponse {
  code: number
  message: string
  data: Department[]
  meta?: {
    page: number
    page_size: number
    total: number
  }
}

export interface OnboardingRecord {
  id: string
  seq_number?: number
  employee_number: string
  name: string
  domain_account?: string
  department: string
  team?: string
  position: string
  job_category?: string
  status_category?: string
  is_employed?: string
  hire_date: string
  factory_entry_date?: string
  livo_entry_date?: string
  work_start_date?: string
  graduation_date?: string
  birth_month?: number
  birth_day?: number
  contract_type?: string
  contract_start_date?: string
  contract_end_date?: string
  contract_start_2?: string
  contract_end_2?: string
  contract_start_3?: string
  contract_end_3?: string
  contract_start_4?: string
  contract_end_4?: string
  age?: number
  work_years?: number
  factory_tenure?: string
  company_tenure?: string
  hire_month?: string
  school?: string
  education?: string
  major?: string
  classification?: string
  id_card?: string
  id_card_expiry?: string
  id_card_address?: string
  current_address?: string
  marital_status?: string
  household_type?: string
  political_status?: string
  phone?: string
  email?: string
  emergency_contact_phone?: string
  emergency_contact_relation?: string
  bank_account?: string
  bank_account_location?: string
  training_id?: string
  transfer_history?: string
  remarks?: string[]
  feishu_record_id?: string
  feishu_synced_at?: string
  created_at?: string
  updated_at?: string
}

export interface OnboardingRecordListResponse {
  code: number
  message: string
  data: OnboardingRecord[]
  meta?: {
    page: number
    page_size: number
    total: number
  }
}

export interface DepartureRecord {
  id: string
  name: string
  /** 工号（飞书离职人员管理表同步） */
  employee_number?: string
  department: string
  team?: string
  position: string
  duty?: string
  rank?: string
  rank_category?: string
  job_category?: string
  /** 员工性质（转正员工/退休返聘等） */
  employee_category?: string
  gender?: string
  status_category?: string
  livo_entry_date?: string
  factory_entry_date?: string
  work_start_date?: string
  offboarding_date: string
  company_tenure_at_leave?: string
  education?: string
  school?: string
  major?: string
  degree_type?: string
  classification?: string
  id_card?: string
  id_card_expiry?: string
  native_place?: string
  ethnicity?: string
  household_type?: string
  marital_status?: string
  political_status?: string
  residence_address?: string
  phone?: string
  emergency_contact_name?: string
  emergency_contact_phone?: string
  emergency_contact_relation?: string
  bank_account?: string
  contract_type?: string
  contract_start_date?: string
  contract_end_date?: string
  transfer_history?: string
  offboarding_type: string
  offboarding_reason?: string[]
  offboarding_reason_2?: string[]
  offboarding_remarks?: string[]
  remarks?: string[]
  certificates?: string
  feishu_record_id?: string
  feishu_synced_at?: string
  created_at?: string
  updated_at?: string
  /** 解除劳动关系证明开具时间（离职办理流程回写） */
  cert_issued_at?: string | null
  cert_sign_status?: string
  cert_signed_at?: string
  cert_sign_name?: string
  cert_sign_image?: string
}

export interface DepartureRecordListResponse {
  code: number
  message: string
  data: DepartureRecord[]
  meta?: {
    page: number
    page_size: number
    total: number
  }
}

export interface TrainingLedgerRecord {
  id: string
  employee_number: string
  training_date: string
  training_subject: string
  training_method?: string
  duration_hours?: number
  location?: string
  trainer?: string
  assessment_result?: string
  source_type: string
  source_id?: string
  remarks?: string
  created_at?: string
  updated_at?: string
}

export interface TrainingLedgerCreateInput {
  employee_number: string
  training_date: string
  training_subject: string
  training_method?: string
  duration_hours?: number
  location?: string
  trainer?: string
  assessment_result?: string
  source_type?: string
  source_id?: string
  remarks?: string
}

export interface TrainingLedgerUpdateInput {
  employee_number?: string
  training_date?: string
  training_subject?: string
  training_method?: string
  duration_hours?: number
  location?: string
  trainer?: string
  assessment_result?: string
  source_type?: string
  source_id?: string
  remarks?: string
}

export interface TrainingLedgerListResponse {
  code: number
  message: string
  data: TrainingLedgerRecord[]
  meta?: {
    page: number
    page_size: number
    total: number
  }
}

// ─── SOP 目录 ───

/** SOP 目录条目：某部门、某岗位需要培训的一份 SOP/文件，新员工入职培训的培训内容从这里取。
 *  position_name 为空 = GMP 文件目录 Word 文档解析出的条目，只挂在部门下。
 *  导入的岗位名多带部门前缀（如「提炼工程一部精制操作工」），组织架构岗位表里对不上 */
// ─── SOP 培训文件登记表 / 二级表 ───

export interface SopTrainingRecord {
  id: string
  year: string
  training_date: string | null
  file_name: string
  file_no: string | null
  effective_date: string | null
  method: string | null
  /** 考核方式：阅读并理解/问答/笔试；空 = 后端按培训方式取默认（R→阅读并理解，T→问答） */
  assessment_method?: string | null
  /** 合并登记的文件列表；空 = 单文件（看 file_name/file_no） */
  files?: { file_name: string; file_no: string | null }[] | null
  complete_time: string | null
  trainer: string | null
  trainees: string | null
  involved_departments: string[]
  change_note: string | null
  color: string
  status: string
  initiator_department: string | null
  created_by: string | null
  created_at: string
  updated_at: string
  /** 「满分设置」：总表全套材料的问答实操记录表上恒满分、算进优秀人数、不参与随机的人 */
  full_score_names?: string[]
  /** 登记自己选的考核题目快照（12-17 生成材料选题赋分）；null=按文件编号从题库自动带出 */
  assessment_questions?: AssessmentQuestion[] | null
  /** 培训目的（一级输入，二级复用；写入通知/签到/问答实操/评估四类材料） */
  training_purpose?: string | null
}

export interface SopTrainingPersonnel {
  employee_number: string
  name: string
}

export interface SopTrainingEntry {
  id: string
  record_id: string | null
  department: string
  /** 场次名称（同部门多场/分批次培训时的标识；null=默认条目） */
  session_name: string | null
  file_name: string | null
  file_no: string | null
  method: string | null
  /** 登记记录的「课时/完成时间」原串（T 场次按它的时长自动算结束时间；条目自己的 complete_time 是该部门的） */
  record_complete_time?: string | null
  trainer: string | null
  status: string
  complete_time: string | null
  /** 转训日期（安排场次时按场填；生成材料/写台账默认取它，没填按当天） */
  training_date: string | null
  /** 该场面授开始时间 HH:mm（2026-12-23 培训时间规则：T（面授）场次可选；R（自学）不用） */
  time_start?: string | null
  /** 该场面授结束时间 HH:mm（选开始时间时按登记的课时时长自动算出，可手动微调） */
  time_end?: string | null
  /** 自定义分类，多选按「；」连接（对应创建人员工标签），展示用 splitSopEntryClassifications 拆 */
  classification: string | null
  /** 单独点选的人员快照（2026-12-18）：与分类标签并列取并集；空=没手动选人 */
  manual_personnel?: SopTrainingPersonnel[] | null
  personnel: SopTrainingPersonnel[]
  personnel_count: number
  generated_by: string | null
  generated_at: string | null
  /** 最近一次写入培训台账的时间（null=还没写过） */
  ledgers_written_at: string | null
  /** 自己选的考核题目与分值（12-17 选题赋分）：null=按登记记录编号自动带出；[]=明确清空 */
  questions: AssessmentQuestion[] | null
  /** 「满分设置」：这条的问答实操记录表上恒满分、算进优秀人数、不参与随机的人 */
  full_score_names?: string[]
  created_at: string
  updated_at: string
}

export interface SopClassificationOption {
  tag_name: string
  count: number
}

/** 培训效果评估表统计预填（生成材料弹窗）：不合格恒为 0，优秀+合格=参加考核 */
export interface SopEvaluationStats {
  actual_count: number
  exam_count: number
  excellent_count: number
  qualified_count: number
}

/** 生成材料弹窗的统计基数（materials-preview 接口返回）：请假人数按培训名单的「员工状态」统计，
 *  不占应到人数，写评估表「缺席原因」栏 */
export interface SopMaterialsPreview {
  expected_count: number
  sick_leave: number
  maternity_leave: number
  personal_leave: number
  /** 这套材料实际出的考核方式（阅读并理解 / 问答 / 笔试）：只有问答才出问答实操记录表、才有满分设置 */
  assessment_method?: string
  /** 这套材料问答实操记录表上的受训人员：满分设置只能从这里选（培训师的工号没有来源、留空） */
  trainees?: SopMaterialsTrainee[]
  /** 已设的满分名单：问答记录表上恒满分、算进优秀人数、不参与随机（二级表勾选多条时是各条目的并集） */
  full_score_names?: string[]
  /** 这套材料实际要用的题目（登记表=快照或题库带出；二级表=条目自己的或登记表口径） */
  questions?: AssessmentQuestion[] | null
  /** 题目是否来自自己存的快照（true=更换/恢复可点；false=题库自动带出） */
  questions_custom?: boolean
  /** 培训目的（一级的值；二级材料预览回传登记表的值供只读展示） */
  training_purpose?: string | null
}

export interface SopMaterialsTrainee {
  name: string
  employee_number: string
}

export interface SopPersonnelOption {
  employee_number: string
  name: string
  position: string
  status: string
}

// ─── 培训人员名单 · 人员分类 ───

/** 人员分类：按创建人隔离，人员通过同名标签归入分类 */
export interface EmployeeClassification {
  id: string
  name: string
  count: number
}

export interface ClassificationMember {
  employee_number: string
  name: string
  department: string
  position: string
}

// ─── AI 出题相关类型 ───

export interface ChoiceOption {
  label: string
  text: string
}

export interface ChoiceQuestion {
  number: number
  question: string
  options: ChoiceOption[]
  answer?: string
}

export interface TrueFalseQuestion {
  number: number
  question: string
  answer?: string
}

export interface ExamGenerateResponse {
  code: number
  message: string
  data: {
    choice_questions: ChoiceQuestion[]
    true_false_questions: TrueFalseQuestion[]
    multi_choice_questions?: ChoiceQuestion[]
    fill_blank_questions?: TrueFalseQuestion[]
  }
}

export interface ExamExportData {
  title: string
  examiner?: string
  exam_date?: string
  assessment_date: string
  choice_questions: ChoiceQuestion[]
  true_false_questions: TrueFalseQuestion[]
  multi_choice_questions?: ChoiceQuestion[]
  fill_blank_questions?: TrueFalseQuestion[]
}

// ─── AnnualTrainingPlan Types ───

export interface AnnualTrainingPlan {
  id: string
  year: number
  department: string
  status: string
  /** 上传人用户 ID（上传/新建链路写入；存量老计划为空） */
  created_by?: string | null
  /** 上传人姓名（列表接口反查 identity.users 回填） */
  uploader_name?: string | null
  created_at?: string
  updated_at?: string
}

export interface AnnualTrainingPlanCreateInput {
  year: number
  department: string
  status?: string
}

export interface AnnualTrainingPlanUpdateInput {
  year?: number
  department?: string
  status?: string
}

export interface AnnualTrainingPlanListResponse {
  code: number
  message: string
  data: AnnualTrainingPlan[]
  meta?: {
    page: number
    page_size: number
    total: number
  }
}

export interface AnnualTrainingPlanItem {
  id: string
  plan_id: string
  month?: string
  trainee_count?: number
  duration_hours?: number
  content_and_textbook?: string
  target_audience?: string
  position_and_count?: string
  training_method?: string
  training_hours?: number
  confirmer?: string
  confirm_date?: string
  remarks?: string
  tracking_status?: string
  sort_order: number
  created_at?: string
  updated_at?: string
}

export interface AnnualTrainingPlanItemBatchUpdateInput {
  items: Omit<AnnualTrainingPlanItem, 'id' | 'plan_id' | 'created_at' | 'updated_at'>[]
}

// ─── 招聘相关类型 ───

/**
 * 简历解析结果（POST /hr/candidates/parse-resume 的 data）：后端规则抽取 + LLM 补全，
 * 字段口径以 hr/service/resume_parser.py 为准。抽取不到时字符串字段为空串或 null，
 * 工作年限由最早一段工作经历的起始年份推算、推不出为 null。
 */
export interface ResumeParseResult {
  name: string | null
  phone: string | null
  email: string | null
  gender: string | null
  school: string | null
  education: string | null
  major: string | null
  current_company: string | null
  work_years: number | null
  expected_salary: string | null
  source: string | null
  /** 解析后落盘的对象键 / 路径，建档时写进候选人的 resume_url */
  resume_file_path: string
}

export interface JobRequirement {
  id: string
  position_name: string
  department: string
  headcount: number
  hired_count: number
  requirements?: string
  /** 岗位职责（胜任度分析报告、AI 简历初筛用） */
  duties?: string
  status: string
  urgency?: string
  owner?: string
  deadline?: string
  created_at?: string
}

export interface JobRequirementCreateInput {
  position_name: string
  department: string
  headcount?: number
  requirements?: string
  duties?: string
  urgency?: string
  owner?: string
  deadline?: string
}

/** 更新时没传的字段不会改；岗位描述两个传空串表示清空 */
export interface JobRequirementUpdateInput {
  position_name?: string
  department?: string
  headcount?: number
  requirements?: string
  duties?: string
  status?: string
  urgency?: string
  owner?: string
  deadline?: string
}

// ─── 招聘岗位信息（岗位库上每个岗位保存一份，新建岗位需求时带出） ───

/** 列表概要：不带描述正文 */
export interface RecruitmentPositionInfoSummary {
  position_id: string
  department: string
  position_name: string
  /** 岗位职责或任职要求任一有内容 */
  configured: boolean
  duties_length: number
  requirements_length: number
  /** 描述开头的一小段 */
  excerpt: string | null
  updated_at: string | null
  updated_by_name: string | null
}

export interface RecruitmentPositionInfo extends RecruitmentPositionInfoSummary {
  duties: string | null
  requirements: string | null
}

export interface RecruitmentPositionInfoInput {
  duties?: string | null
  requirements?: string | null
}

export interface Candidate {
  id: string
  name: string
  phone?: string
  email?: string
  position?: string
  department?: string
  gender?: string
  school?: string
  education?: string
  major?: string
  graduation_date?: string
  resume_url?: string
  status?: string
  recommendation_level?: string
  match_report?: string
  job_requirement_id?: string
  candidate_type?: string
  offer_status?: string
  offer_sent_at?: string
  source?: string
  expected_salary?: string
  current_company?: string
  work_years?: number
  notes?: string
  created_at?: string
  updated_at?: string
}

export interface CandidateCreateInput {
  name: string
  phone?: string
  email?: string
  position?: string
  department?: string
  gender?: string
  school?: string
  education?: string
  major?: string
  graduation_date?: string
  resume_url?: string
  status?: string
  recommendation_level?: string
  job_requirement_id?: string
  candidate_type?: string
  source?: string
  expected_salary?: string
  current_company?: string
  work_years?: number
  match_report?: string
  notes?: string
}

export interface CandidateUpdateInput {
  name?: string
  phone?: string
  email?: string
  position?: string
  department?: string
  gender?: string
  school?: string
  education?: string
  major?: string
  status?: string
  recommendation_level?: string
  job_requirement_id?: string
  candidate_type?: string
  offer_status?: string
  source?: string
  expected_salary?: string
  current_company?: string
  work_years?: number
  match_report?: string
  notes?: string
}

export interface CandidateStatusTransition {
  status: string
  remark?: string
}

export interface Interview {
  id: string
  candidate_id: string
  job_requirement_id?: string
  interview_type: string
  interview_date?: string
  start_time?: string
  end_time?: string
  interviewer?: string
  location?: string
  status: string
  transcript_text?: string
  notes?: string
  calendar_event_id?: string
  calendar_sync_error?: string | null
  /** 评分卡推送时间（非空=已推送评分表单卡给面试官，待其飞书内提交） */
  score_pushed_at?: string
  created_at?: string
}

export interface InterviewCreateInput {
  candidate_id: string
  job_requirement_id?: string
  interview_type?: string
  interview_date?: string
  start_time?: string
  end_time?: string
  interviewer?: string
  location?: string
  notes?: string
  create_calendar_event?: boolean
  force_conflict?: boolean
}

export interface InterviewUpdateInput {
  interview_type?: string
  interview_date?: string
  start_time?: string
  end_time?: string
  interviewer?: string
  location?: string
  status?: string
  transcript_text?: string
  notes?: string
  create_calendar_event?: boolean
  force_conflict?: boolean
}

export interface InterviewOverviewItem extends Interview {
  candidate_name?: string | null
  candidate_position?: string | null
  /** 人工面试评价结论（通过/待定/不通过）与四维度均分（1-5） */
  feedback_result?: string | null
  feedback_score?: number | null
  /** AI 胜任度报告综合分（0-100）与推荐等级 */
  ai_total_score?: number | null
  ai_recommend_level?: string | null
}

export interface InterviewFeedbackDimension {
  name: string
  score: number
  comment?: string
}

export interface InterviewFeedback {
  id: string
  interview_id: string
  candidate_id: string
  evaluator: string
  dimensions?: InterviewFeedbackDimension[] | null
  overall_comment?: string | null
  result: string
  created_at?: string
  updated_at?: string
}

export interface InterviewFeedbackInput {
  evaluator: string
  dimensions?: InterviewFeedbackDimension[]
  overall_comment?: string
  result: string
}

export interface AiEvaluation {
  id: string
  candidate_id: string
  job_requirement_id?: string
  interview_id?: string
  jd_match_score?: number
  professional_score?: number
  communication_score?: number
  learning_score?: number
  stability_score?: number
  overall_score?: number
  strengths?: string
  weaknesses?: string
  ai_summary?: string
  risk_flags?: string
  model_version?: string
  evaluated_at?: string
  created_at?: string
}

// ─── 入职子任务 ───

export interface OnboardingTask {
  id: string
  candidate_id: string
  task_type: string
  status: string
  sort_order: number
  completed_at?: string
  completed_by?: string
  notes?: string
  created_at?: string
}

// ─── 招聘统计增强 ───

export interface ConversionRate {
  from: string
  to: string
  rate: number
}

export interface JobProgress {
  id: string
  position_name: string
  department: string
  headcount: number
  hired_count: number
}

export interface RecruitmentStats {
  total_candidates: number
  active_jobs: number
  funnel: Array<{ status: string; count: number }>
  conversion_rates: ConversionRate[]
  avg_cycle_days?: number
  job_progress: JobProgress[]
  monthly_hires?: Array<{ month: string; count: number }>
  source_stats?: Array<{ source: string; count: number }>
}

// ─── 问答/实操考核 ───

export interface QaQuestion {
  file_no: string | null
  question: string
  answer: string
  score: number
}

export interface QaAssessment {
  id: string
  subject: string
  department?: string | null
  training_date?: string | null
  training_method?: string | null
  assessment_method: string
  trainer?: string | null
  questions?: QaQuestion[] | null
  question_count: number
  full_score: number
  excellent_line: number
  pass_line: number
}

export interface QaAssessmentScore {
  id: string
  employee_name: string
  employee_number?: string | null
  wrong_questions?: number[] | null
  total_score: number
  grade?: string | null
  result_text?: string | null
  assessed_date?: string | null
}

export interface QaAssessmentCreateInput {
  subject: string
  department?: string
  training_date?: string
  training_method?: string
  assessment_method?: string
  trainer?: string
  questions?: QaQuestion[]
  question_count?: number
  full_score?: number
  excellent_line?: number
  pass_line?: number
  trainee_names: string[]
  /** 培训对象全文（厂级一级培训：发起部门、勾选部门全体员工，及其余部门勾选的角色）；存下场次，导出记录表/评估表照这句写 */
  trainee_target?: string
}

export interface QaScoreSaveInput {
  assessed_date?: string
  scores: { employee_name: string; employee_number?: string; wrong_questions: number[] }[]
}

export interface QuestionBankItem {
  id: string
  /** SOP号 / 文件编号（题库基础信息，选填） */
  file_no: string | null
  /** 主题（题库基础信息，必填）：从厂级 / 年度培训计划的培训内容里选的，或手输 */
  subject?: string | null
  /** 主题选自计划时关联的年度计划明细 ID（「厂级」那份计划 = 厂级培训计划）；手输的为空 */
  plan_item_id?: string | null
  /** 归属板块（后端按关联的计划明细部门推导）：factory=厂级计划、annual=年度计划；null=手输主题/SOP培训 */
  plan_kind?: 'factory' | 'annual' | null
  /** 关联的 SOP 培训登记表记录 ID（12-18）：挂了记录的题严格绑定该条登记 */
  sop_record_id?: string | null
  question: string
  answer: string
  source: string
  department?: string | null
  usage_count: number
  last_used_date?: string | null
}

/** 题库主题的可选项：年度培训计划的培训内容（「厂级」那份 = 厂级培训计划，其余 = 年度培训计划） */
export interface QuestionBankPlanTopic {
  id: string
  subject: string
  year: number | null
  month?: string | null
  department: string
  plan_kind: 'factory' | 'annual'
}

/** 题库主题选择器的值：选了计划主题带计划明细 ID；SOP培训带文件编号；手输的只有主题文字 */
export interface QuestionBankTopicValue {
  plan_item_id: string | null
  subject: string
  file_no: string | null
  /** 关联的 SOP 培训登记表记录 ID（12-18）：主题从登记表记录里选时存这条记录，严格绑定 */
  sop_record_id: string | null
}

/** 上传题库文档后的解析预览（不入库），给上传者完善基础信息前看 */
export interface QuestionBankParsePreview {
  /** 文档里认出的主题（培训记录表的「培训内容」/ 段落式题库的首段），用来预填主题 */
  subject: string
  /** 全部题共用的文件编号；没有、或各题编号不一致时为 null（SOP号由上传者填） */
  file_no: string | null
  questions: { file_no?: string | null; question: string; answer?: string | null }[]
  total: number
}

/** 和一场培训关联的题库（培训时自动带出）：关联到同一条计划明细，或主题与这场培训一致 */
export interface LinkedQuestionBank {
  questions: QuestionBankItem[]
  /** 按题库（主题 + SOP号）分组计数 */
  banks: { subject: string | null; file_no: string | null; question_count: number }[]
  total: number
}

// ─── 培训文档生成 / 台账页面 / 职位选项（原 lib/hr/api.ts 中的类型） ───

export interface TrainingSignInSheetData {
  training_date: string
  training_time_start?: string
  training_time_end?: string
  department: string
  training_subject?: string
  topic: string
  instructor?: string
  location?: string
  training_method?: string
  assessment_method?: string
  employee_names: string[]
  /** 培训对象全文（提供时后端原样写入；厂级一级培训：发起部门、勾选部门全体员工，及其余部门勾选的角色） */
  trainee_target?: string
  remarks?: string
}

export interface TrainingNotificationData {
  department: string
  training_date?: string
  training_date_start?: string
  training_date_end?: string
  subject: string
  training_time_start?: string
  training_time_end?: string
  face_to_face_time_start?: string
  face_to_face_time_end?: string
  self_study_time_start?: string
  self_study_time_end?: string
  location?: string
  trainer?: string
  training_method?: string
  assessment_method?: string
  content?: string
  trainee_names: string[]
  /** 培训对象全文（提供时后端原样写入；厂级一级培训：发起部门、勾选部门全体员工，及其余部门勾选的角色） */
  trainee_target?: string
  issuer_department?: string
}

/** 培训品种字典条目：名单「品种/兼任品种」与授权「品种限定」的选项来源 */
export interface TrainingVarietyItem {
  id: string
  name: string
  /** false = 停用：不出现在编辑下拉与授权选项，名单存量值不受影响 */
  is_active: boolean
}

export interface TrainingLedgerPageRecord {
  id: string
  employee_number: string
  employee_name: string
  department?: string
  created_at: string
  updated_at: string
}

export interface PositionOption {
  id: string
  department: string
  name: string
  categories?: string[]
  headcount: number | null
}

// ─── 月度绩效考核 ───

export interface PerformanceItem {
  id?: string
  category: 'key_work' | 'routine_work' | 'reward_penalty'
  indicator: string
  standard?: string | null
  weight: number
  self_score?: number | null
  leader_score?: number | null
  final_score?: number | null
  completion?: string | null
  sort_order: number
}

export interface PerformanceEvaluation {
  id: string
  department: string
  department_head: string
  evaluator_leader?: string | null
  evaluation_month: string
  headcount?: number | null
  status: 'draft' | 'self_submitted' | 'leader_scored' | 'confirmed'
  self_submitted_at?: string | null
  leader_submitted_at?: string | null
  created_at?: string | null
  updated_at?: string | null
  items: PerformanceItem[]
}

// ─── 仪表盘 ───

/** KPI 悬停人员明细（姓名 + 部门） */
export interface DashboardPersonItem {
  name: string
  department: string
}

export interface DashboardSummary {
  total_employees: number
  new_hires_this_month: number
  new_hires_this_month_detail?: DashboardPersonItem[]
  departures_this_month: number
  departures_this_month_detail?: DashboardPersonItem[]
  today_hires: number
  today_hires_detail?: DashboardPersonItem[]
  today_departures: number
  today_departures_detail?: DashboardPersonItem[]
  age_avg: number
  probation_count: number
  avg_tenure: number
  net_growth_this_month: number
  passive_departures: number
  contract_expiry_90: number
  quota_total: number
  quota_rate: number
  work_injury_count: number
  labor_dispute_count: number
  underperforming_count: number
  interviews_today: number
  interviews_this_week: number
  performance_submitted_count: number
  active_departure_rate: number
  passive_departure_rate: number
}

export interface DistributionItem {
  name: string
  value: number
}

export interface MonthlyByDeptItem {
  month: string
  department: string
  value: number
}

export interface MonthlyByCategoryItem {
  month: string
  category: string
  value: number
}

export interface MonthlyItem {
  month: string
  value: number
}

export interface MonthlyComparisonItem {
  month: string
  label: string
  last_year: number
  current_year: number
}

/** 各部门编制 vs 在编（部门定编表同步数据；空数组=未绑定定编表） */
export interface HeadcountDeptItem {
  name: string
  quota: number
  actual: number
}

export interface DashboardStats {
  summary: DashboardSummary
  education_distribution: DistributionItem[]
  department_distribution: DistributionItem[]
  monthly_hires_by_dept: MonthlyByDeptItem[]
  monthly_hires_by_category: MonthlyByCategoryItem[]
  monthly_departures_by_category: MonthlyByCategoryItem[]
  hires_by_dept_year: DistributionItem[]
  monthly_hires: MonthlyItem[]
  monthly_departures: MonthlyItem[]
  monthly_departure_comparison: MonthlyComparisonItem[]
  departures_by_dept: DistributionItem[]
  headcount_by_dept: HeadcountDeptItem[]
  distributions: Record<string, DistributionItem[]>
  position_departure_top: DistributionItem[]
  monthly_departure_rate: MonthlyItem[]
  contract_expiry: DistributionItem[]
}

// ─── 职称评审（v2 投票制） ───

export type TitleActivityStatus = 'draft' | 'open' | 'reviewing' | 'closed'
export type TitleApplicationStatus =
  | 'submitted' | 'voting' | 'passed' | 'failed'
  | 'final_passed' | 'final_failed' | 'invalid'

export interface TitleReviewLevel {
  id?: string
  activity_id?: string
  sequence: string
  level_name: string
  sort_order?: number
}

export interface TitleReviewActivity {
  id: string
  name: string
  status: TitleActivityStatus
  apply_deadline?: string
  review_deadline?: string
  pass_ratio: number
  feishu_app_token?: string
  apply_table_id?: string
  vote_table_id?: string
  feishu_folder_token?: string
  approval_code?: string
  created_at?: string
  levels: TitleReviewLevel[]
}

export interface TitleReviewActivityListItem extends Omit<TitleReviewActivity, 'levels'> {
  application_count?: number
  voted_judge_count?: number
  total_judge_count?: number
}

export interface TitleReviewActivityCreateInput {
  name: string
  apply_deadline?: string
  review_deadline?: string
  pass_ratio?: number
  feishu_app_token?: string
  apply_table_id?: string
  vote_table_id?: string
  approval_code?: string
  levels?: TitleReviewLevel[]
}

export interface TitleReviewActivityUpdateInput {
  name?: string
  apply_deadline?: string
  review_deadline?: string
  pass_ratio?: number
  feishu_app_token?: string
  apply_table_id?: string
  vote_table_id?: string
  levels?: TitleReviewLevel[]
}

export interface TitleReviewCommitteeMember {
  employee_id: string
  name: string
  employee_no?: string
}

export interface TitleReviewDeptCommittee {
  id: string
  department: string
  committee_members?: TitleReviewCommitteeMember[]
}

export interface TitleReviewDeptCommitteeInput {
  department: string
  committee_members: TitleReviewCommitteeMember[]
}

export interface TitleReviewApplication {
  id: string
  activity_id: string
  employee_id?: string
  employee_no: string
  name: string
  department?: string
  sequence?: string
  tech_domain?: string
  apply_level?: string
  current_level?: string
  is_exception: boolean
  exception_reason?: string
  tenure_start?: string
  tenure_end?: string
  self_evaluations?: Record<string, string>
  work_statements?: Record<string, string>
  attachments?: Record<string, { file_token: string; name: string; size: number }[]>
  profile?: Record<string, string> | null
  feishu_record_id?: string
  status: TitleApplicationStatus
  agree_votes: number
  oppose_votes: number
  abstain_votes: number
  final_result?: 'passed' | 'failed'
  final_opinion?: string
  result_notified_at?: string
  created_at?: string
}

export interface TitleReviewJudge {
  id: string
  application_id: string
  judge_employee_id: string
  judge_name: string
  judge_employee_no?: string
  judge_code: string
  judge_role?: string
  feishu_record_id?: string
  vote_result?: '同意' | '不同意' | '弃权'
  comprehensive_grade?: '合格' | '不合格'
  review_comment?: string
  voted_at?: string
}

export interface TitleReviewScore {
  id: string
  judge_id: string
  dimension_id: string
  dimension_name: string
  grade?: '合格' | '不合格'
  voted_at?: string
}

export interface TitleReviewResultRow {
  application: TitleReviewApplication
  judges: (TitleReviewJudge & { scores: TitleReviewScore[] })[]
  vote_ratio?: number
}

export interface TitleReviewReconcileStats {
  applications_created: number
  applications_removed: number
  votes_updated: number
  errors: string[]
}

export interface TitleReviewJudgeAssignItem {
  employee_id: string
  role: string
}


export interface IncidentRecord {
  id: string
  incident_type: 'work_injury' | 'labor_dispute'
  employee_name: string | null
  employee_number: string | null
  department: string | null
  occurred_date: string | null
  description: string | null
  status: string
  remark: string | null
}

// ─── 员工档案多维表格同步 ───

export interface EmployeeSyncStats {
  created?: number
  updated?: number
  deleted?: number
  total?: number
  errors?: string[]
  copy_created?: number
  copy_updated?: number
  copy_deleted?: number
  skipped?: string
  rebuilt?: number
  removed?: number
  /** 定编数表附加同步统计（绑定 headcount_table_id 后出现；error=失败原因） */
  headcount?: {
    created?: number
    updated?: number
    deleted?: number
    total?: number
    errors?: string[]
    error?: string
  }
  /** 离职台账表附加同步统计（绑定 departure_table_id 后出现） */
  departures?: {
    created?: number
    updated?: number
    deleted?: number
    total?: number
    errors?: string[]
    error?: string
  }
}

export interface EmployeeSyncColumnReport {
  mapped: string[]
  ignored: string[]
  has_employee_number: boolean
  mapped_count: number
}

export interface EmployeeSyncConfig {
  enabled: boolean
  app_token: string
  source_table_id: string
  source_table_name: string
  /** 定编数表（可选附加同步：与员工档案同一 Base，一次同步顺带拉取） */
  headcount_table_id: string
  headcount_table_name: string
  headcount_ready: boolean
  /** 离职人员管理表（可选附加同步：写入离职台账） */
  departure_table_id: string
  departure_table_name: string
  departure_ready: boolean
  is_ready: boolean
  last_sync_at: string | null
  last_stats: EmployeeSyncStats | null
  column_report?: EmployeeSyncColumnReport
}

// ─── 编制数（部门定编） ───

/** 岗位明细解析结果（「经理×1」→ {name:'经理', count:1}；无数量时 count=null） */
export interface HeadcountPosition {
  name: string
  count: number | null
}

export interface HeadcountPlanRow {
  department: string
  department_quota: number
  /** 本地实时统计的在编人数（未离职口径） */
  actual_count: number
  /** 飞书定编表手填的「现有人数」（仅对账参考，不作计算口径） */
  source_current_count: number | null
  /** 缺编 = 定编 - 在编（负数=超编） */
  vacancy: number
  position_detail: string
  positions: HeadcountPosition[]
  sort_order: number
  /** 部门名是否匹配到员工档案部门（false=建议核对名称写法） */
  matched: boolean
  feishu_synced_at: string | null
}

export interface HeadcountSummary {
  total_quota: number
  total_actual: number
  total_vacancy: number
  achievement_rate: number
  department_count: number
  unmatched_departments: string[]
}

export interface HeadcountData {
  plans: HeadcountPlanRow[]
  summary: HeadcountSummary
}

/** 员工档案页所需的同步状态精简形态（服务端注入） */
export interface EmployeeSyncBanner {
  app_token: string
  source_table_id: string
  last_sync_at: string | null
}

// ─── 新员工信息收集（飞书机器人表单卡片 → HR 审核合并档案） ───

/** 逐字段差异对比项（档案现值 vs 员工填写值） */
export interface InfoCollectionDiffEntry {
  field: string
  label: string
  current: string
  submitted: string
}

/** 信息收集任务 */
export interface EmployeeInfoCollectionItem {
  id: string
  employee_id: string
  employee_name: string
  employee_number: string | null
  /** 飞书头像（按工号对齐通讯录账号带出） */
  avatar_url?: string | null
  department: string | null
  position: string | null
  status: 'sent' | 'submitted' | 'approved' | 'rejected'
  form_data: Record<string, string> | null
  diff: InfoCollectionDiffEntry[]
  reject_reason: string | null
  submitted_at: string | null
  reviewed_by: string | null
  reviewed_at: string | null
  created_at: string | null
}

// ─── 转正资料（员工档案页签）───

/** 一份转正资料：转正申请表、评估表、审批单等文件的扫描件 */
export interface RegularizationFile {
  id: string
  file_name: string
  content_type: string
  /** 字节 */
  size: number
  remark: string | null
  uploaded_by_name: string | null
  /** 带时区的 ISO 时间串 */
  uploaded_at: string | null
}

/** 「转正资料」页签的数据：文件列表（新→旧）+ 当前用户能否上传 / 删除（仅 HR） */
export interface RegularizationFilesView {
  files: RegularizationFile[]
  can_manage: boolean
}

// ─── 员工证件资料库 ───

export type CertificateCategory =
  | 'id_card' | 'graduation' | 'professional_qualification'
  | 'special_operation' | 'health' | 'other'

export const CERTIFICATE_CATEGORY_LABELS: Record<CertificateCategory, string> = {
  id_card: '身份证',
  graduation: '学历证',
  professional_qualification: '职业资格证',
  special_operation: '特种作业操作证',
  health: '健康证',
  other: '其他',
}

export interface EmployeeCertificate {
  id: string
  employee_id: string
  category: CertificateCategory
  certificate_name: string | null
  certificate_no: string | null
  issue_date: string | null
  expiry_date: string | null
  is_permanent: boolean
  version_no: number
  is_current: boolean
  filename: string
  content_type: string
  size: number
  remark: string | null
  created_at: string | null
  /** 台账场景附带员工信息 */
  employee_name?: string
  employee_number?: string
  department?: string
  position?: string
}

export interface CertificateCategoryView {
  category: CertificateCategory
  label: string
  required: boolean
  current: EmployeeCertificate | null
  history: EmployeeCertificate[]
}

export interface EmployeeCertificatesView {
  employee: {
    id: string
    employee_number: string
    name: string
    department: string
    position: string
    status: string
    is_key_position: boolean | null
  }
  categories: CertificateCategoryView[]
  missing: { category: CertificateCategory; label: string }[]
}

export interface MissingCertificateItem {
  employee_id: string
  employee_name: string
  employee_number: string
  department: string
  is_key_position: boolean
  category: CertificateCategory
  category_label: string
}

export interface CertificateRequirement {
  id: string
  category: CertificateCategory
  applies_to: 'all' | 'key_position'
}

/** 批量导入：员工补选项（姓名/工号模糊搜索） */
export interface CertificateImportEmployeeOption {
  id: string
  name: string
  employee_number: string | null
  department: string | null
}

/** 证件批量导入的状态：ok=自动归属 / unmatched=没对上员工 / ambiguous=重名待选 /
 *  conflict=有互相矛盾的地方要人工确认 / unreliable=没识别出证件内容 */
export type CertificateImportStatus = 'ok' | 'unmatched' | 'ambiguous' | 'conflict' | 'unreliable'

/** 自动归属是按什么对上人的：身份证号 / 证件上的姓名 / 文件名里的姓名或工号 */
export type CertificateImportMatchKind = 'id_card' | 'name' | 'filename'

/** 识别行：一行 = 一个文件的一个类别；一份文件含几类证件就拆成几行（key、filename 相同） */
export interface CertificateImportRow {
  /** 行唯一标识；同一文件拆出的多行文件名相同，行键/勾选/编辑一律用它 */
  row_id: string
  /** 所属文件的标识 */
  key: string
  filename: string
  status: CertificateImportStatus
  /** 没能自动归属的原因 */
  error: string | null
  /** 对上了人、但值得看一眼的提示 */
  notes: string[]
  match_kind: CertificateImportMatchKind | null
  /** 证件上读到的姓名，只作参考（生僻字可能读错） */
  name_hint: string | null
  employee: CertificateImportEmployeeOption | null
  /** 重名、或档案里重复登记同一个身份证号时的候选 */
  candidates: CertificateImportEmployeeOption[]
  category: CertificateCategory
  /** false = 证件类型没认出来，默认「其他」待确认 */
  category_matched: boolean
  /** 暂存键（确认提交时原样带回） */
  storage_key: string
  content_type: string
  size: number
  /** 识别出的登记要素；没读准的留空 */
  certificate_name: string | null
  certificate_no: string | null
  issue_date: string | null
  expiry_date: string | null
  is_permanent: boolean
  remark: string | null
  /** 识别时没读准、留空待补的字段名 */
  pending: string[]
  /** 该员工该类别已有当前版本 → 本次导入将升版本换证 */
  replaces: { version_no: number; expiry_date: string | null; is_permanent: boolean } | null
  /** 这一行存原件的第几页（从 1 起）：一份文件里有多类证件时各存各的页，不重复存；
   *  空或等于全部页 = 存整个文件。确认提交时原样带回 */
  pages: number[]
}

/** 批量导入里入暂存的一个文件 */
export interface CertificateImportFile {
  key: string
  storage_key: string
  filename: string
  size: number
  page_count: number
  content_type: string
}

/** 上传一个扫描件的结果：入暂存的文件 + 不合法的文件及原因 */
export interface CertificateImportStageResult {
  staged: CertificateImportFile[]
  invalid: { filename: string; error: string }[]
}

/** 一份暂存文件的识别结果；识别没做成时 status=failed、rows 为空，可以重试 */
export interface CertificateImportRecognizeResult {
  key: string
  status: 'recognized' | 'failed'
  error: string | null
  rows: CertificateImportRow[]
}

/** 批量导入确认提交行 */
export interface CertificateImportCommitRow {
  storage_key: string
  filename: string
  employee_id: string
  category: CertificateCategory
  certificate_name?: string | null
  certificate_no?: string | null
  issue_date?: string | null
  expiry_date?: string | null
  is_permanent?: boolean
  remark?: string | null
  /** 只存原件的这几页（识别行给的）；不带 = 存整个文件 */
  pages?: number[]
}

export interface CertificateImportCommitResult {
  results: {
    filename: string
    employee_name: string | null
    category_label: string
    version_no: number | null
    ok: boolean
    error: string | null
  }[]
  summary: { imported: number; failed: number }
}

export interface CertificateAccessLog {
  id: string
  action: string
  employee_id: string | null
  employee_name: string | null
  category: string | null
  version_no: number | null
  user_id: string | null
  user_name: string | null
  created_at: string | null
}

export interface CertificateUploadInput {
  category: CertificateCategory
  certificate_name?: string
  certificate_no?: string
  issue_date?: string
  expiry_date?: string
  is_permanent?: boolean
  remark?: string
}

// ─── 台账 Excel 导入（两步预检式）───

/** 可导入的台账类型（与后端 ledger_import.LEDGER_IMPORT_SPECS 对齐） */
export type LedgerImportLedger = 'onboarding' | 'departure' | 'training' | 'incident'

/** 预检结果：新增/重复/错误统计及明细（明细截断 50 条） */
export interface LedgerImportPrecheck {
  total: number
  new_count: number
  duplicate_count: number
  duplicates: { row: number; key: string }[]
  error_count: number
  errors: string[]
  skipped_scope: number
  dup_key_display: string
}

/** 落库结果：created/updated/skipped 计数及行级错误 */
export interface LedgerImportResult {
  created: number
  updated: number
  skipped: number
  skipped_scope: number
  errors: string[]
}

// ─── 劳动合同档案 ───

export type LaborContractTermType = 'fixed_3y' | 'fixed_6y' | 'fixed' | 'open'

/** 台账行的来源：电子合同档案，或员工档案里登记的合同期（只读兜底） */
export type ContractSource = 'contract' | 'employee_archive'

/** 合同状态：每位员工最新一份合同的现算结果（后端按到期日和续签记录算，只下发给 HR） */
export type ContractStatus = 'normal' | 'renewing' | 'unrenewed' | 'terminated'

/** 续签记录的状态；只有未结束的那条会随台账行下发 */
export type ContractRenewalStatus = 'pending' | 'agreed' | 'declined' | 'terminated'

/** 一条未结束的续签记录：合同状态是「续签中 / 终止」时的来龙去脉 */
export interface ContractRenewal {
  id: string
  status: ContractRenewalStatus
  status_label: string
  /** 部门负责人姓名（部门管理里选的那位）；人事手动标记终止时为空 */
  leader_name: string | null
  leader_decision: 'agree' | 'decline' | null
  leader_decided_at: string | null
  /** 发起时有没有解析到员工本人的飞书账号 */
  employee_reachable: boolean
  /** 员工本人有没有收到签约通知 */
  employee_notified: boolean
  /** 被续签那份合同的到期日 */
  current_end_date: string
  created_at: string | null
}

/** 签收确认的状态：由这份合同的签字记录现算（未发送 / 待签署 / 已签收 / 已过期） */
export type ContractReceiptStatus = 'none' | 'pending' | 'signed' | 'expired'

/** 一次签收确认的发送记录（外部签字服务上的一条签署） */
export interface ContractReceiptRecord {
  token: string
  status: 'pending' | 'signed' | 'expired'
  status_label: string
  created_at: string | null
  expires_at: string
  signed_at: string | null
  /** 签署链接被员工打开的次数；null = 还没从签字服务刷新到 */
  opened_count: number | null
  last_opened_at: string | null
  /** 签署时的设备校验结论：first_binding / matched / unmatched / unknown */
  device_check: string | null
  has_signature: boolean
}

/** 一份合同的签收情况：状态、现在能不能发（不能发的原因）、历次发送记录 */
export interface ContractReceipt {
  status: ContractReceiptStatus
  status_label: string
  can_send: boolean
  blocked_reason: string | null
  current: ContractReceiptRecord | null
  history: ContractReceiptRecord[]
}

/** 一份劳动合同档案：起止日期与签订次数 + 扫描件。合同行本身不做状态流转；
 *  「合同状态」按到期日和续签记录现算，随行下发 */
export interface LaborContract {
  /** 员工档案合同期虚拟行没有合同 id（只读，不能编辑/调阅扫描件） */
  id: string | null
  employee_number: string
  name: string
  /** 飞书头像（按工号对齐通讯录账号带出；台账列表与详情有） */
  avatar_url?: string | null
  department: string
  position?: string | null
  /** 第几次签订 */
  seq_no: number | null
  seq_label: string
  /** 期限只是合同实际起止日期的归纳 */
  term_type: LaborContractTermType
  term_label: string
  term_years?: number | null
  start_date?: string | null
  /** 空 = 无固定期限 */
  end_date?: string | null
  sign_date?: string | null
  remark?: string | null
  /** 这份合同怎么来的：手工录入 / 批量导入 / 离职台账建档 */
  origin?: ContractOrigin | null
  origin_label?: string | null
  source: ContractSource
  source_label?: string | null
  /** 是不是这位员工最新的一份合同：到期提示只看最新的一份 */
  is_latest?: boolean
  /** 电子档案：合同行上的当前版扫描件快照 */
  archive_status?: ContractArchiveStatus | null
  archive_status_label?: string | null
  archive_file_name?: string | null
  archive_uploaded_at?: string | null
  /** 合同状态：只在每人最新的一份上有；历史合同行、非 HR 为空 */
  contract_status?: ContractStatus | null
  contract_status_label?: string | null
  /** 未结束的续签记录（仅 HR 可见） */
  renewal?: ContractRenewal | null
  /** 能否发起续签 / 标记终止 / 撤销：全量数据范围且有「管理劳动合同」权限 */
  can_renew?: boolean
  created_at?: string | null
  updated_at?: string | null
}

export type ContractOrigin = 'manual' | 'import' | 'migration' | 'employee_archive'

export interface LaborContractListParams {
  keyword?: string
  /** 只看每人最新一份合同里 N 天内到期的 */
  expiring_days?: number
  department?: string
  /** 按合同状态筛选（只出每人最新的一份；仅 HR） */
  status?: ContractStatus
  page?: number
  page_size?: number
}

export interface LaborContractCreateInput {
  employee_number: string
  start_date: string
  /** 空 = 无固定期限 */
  end_date?: string | null
  sign_date?: string | null
  /** 空 = 放进这位员工的合同时间线自动推算 */
  seq_no?: number | null
  remark?: string | null
}

/** 录入预推：缺省签订次数（这位员工已有的合同 + 新合同排成时间线推算） */
export interface ContractEntryPreview {
  employee_number: string
  seq_no: number
  seq_label: string
  term_type: string
  term_years: number | null
  end_date: string | null
  years_employed: number | null
  existing_contracts: number
}

/** 编辑是整体替换：表单里的值都要带上，没传的会被清空 */
export interface LaborContractUpdateInput {
  seq_no: number
  start_date: string
  end_date?: string | null
  sign_date?: string | null
  position?: string | null
  remark?: string | null
}

/** 合同详情（含同一员工历次合同） */
export interface LaborContractDetail extends LaborContract {
  history: LaborContract[]
  /** 归档能力随数据范围变化，由后端下发：can_archive 上传/删除扫描件（仅 HR）；
   *  can_access_file 原件预览/下载（HR 与员工本人） */
  can_archive?: boolean
  can_access_file?: boolean
}

// ─── 合同扫描件（电子档案）───

export type ContractArchiveStatus = 'unarchived' | 'archived'

/** 合同扫描件版本（一份合同一个合并文件；换传升版本，旧版保留可查） */
export interface ContractArchiveVersion {
  id: string
  contract_id: string
  version_no: number
  is_current: boolean
  /** 展示/下载名：工号+姓名+签订次数+起止日期（服务端生成） */
  file_name: string
  content_type: string
  size: number
  remark?: string | null
  /** 换传原因：已有扫描件时再传必须填写 */
  reason?: string | null
  source: 'single' | 'batch'
  uploaded_by?: string | null
  uploaded_at?: string | null
}

/** 扫描件归档类写操作（上传 / 删除一次归档）的返回：归档后的合同与全部版本 */
export interface ArchiveMutation {
  data: { contract: LaborContract; versions: ContractArchiveVersion[] }
  message: string
}

/** 合同扫描件调阅/下载记录 */
export interface ContractAccessLog {
  id: string
  viewer_name: string
  action: 'view' | 'download'
  action_label: string
  version_no?: number | null
  created_at?: string | null
}

/** 员工历次合同视图（员工档案「劳动合同」页签：一人一事一档） */
export interface EmployeeContractsView {
  contracts: LaborContract[]
  /** 原件调阅权限：HR 与员工本人为 true，部门范围只有基本信息 */
  can_access_file: boolean
  /** 上传/删除扫描件：仅 HR */
  can_archive?: boolean
}

// ─── 存量合同批量导入（逐份上传 PDF → 识别对人 → 核对 → 推算次数 → 导入）───

/** 员工简况（识别对上的人 / 同名等待选的候选人） */
export interface ContractImportPerson {
  employee_number: string
  name: string
  department: string
  position?: string | null
  hire_date?: string | null
}

/** 核对提示：error 必须处理才能导入，hint 请人确认 */
export interface ContractImportFlag {
  level: 'error' | 'hint'
  code: string
  text: string
}

/** 识别时实际读的那块页面（核对页放大同一块给人比对） */
export interface ContractScanRegion {
  page: number
  /** x0, y0, x1, y1，相对页面宽高的 0~1 比例 */
  rect: [number, number, number, number]
}

/** 一份扫描件上识别出的合同信息（未落库，全部等人确认） */
export interface ContractScanRecognition {
  /** 手写姓名的辨认结果，只给人看、不参与对人 */
  name?: string | null
  /** 完整值：录入人员要对着扫描件逐位确认 */
  id_card?: string | null
  /** 校验位是否正确 */
  id_card_valid?: boolean
  term_kind?: 'fixed' | 'open' | 'task' | null
  start_date?: string | null
  /** 空 = 无固定期限 */
  end_date?: string | null
  /** 「有固定期限：__年」横线上写的年数原文 */
  years_text?: string | null
  /** 模型说哪里字迹拿不准 */
  notes?: string[]
  /** 封面 / 期限各是在哪一步读出来的：region 按模板版式 / located 版式偏移、按锚点重新定位 / page 整页 */
  sources?: { person?: string; term?: string }
  regions?: { person?: ContractScanRegion; term?: ContractScanRegion }
}

/** 上传一份扫描件后得到的核对行 */
export interface ContractImportFile {
  key: string
  storage_key: string
  filename: string
  size: number
  page_count: number
  /** failed = 识别没做成（文件读不了、AI 不可用），这一行转手工填写 */
  status: 'recognized' | 'failed'
  error?: string | null
  recognized?: ContractScanRecognition | null
  employee?: ContractImportPerson | null
  /** 对不上唯一的人时供选择的候选人 */
  candidates?: ContractImportPerson[]
  flags: ContractImportFlag[]
}

/** 核对页补选员工（按姓名 / 工号搜在职员工） */
export type ContractImportOption = ContractImportPerson

/** 送推算的一行：核对页确认的员工与起止日期 */
export interface ContractImportSequenceInput {
  key: string
  employee_number: string
  start_date: string
  end_date?: string | null
  /** 人工明确填写的次数；空 = 推算 */
  seq_no?: number | null
}

export interface ContractImportSequenceResult {
  key: string
  /** 空 = 这一行不能导入（看 flags） */
  seq_no: number | null
  /** 系统里已有同一份合同（同工号、同起始日）：导入时只挂扫描件 */
  existing_contract: {
    id: string
    seq_no: number
    archive_status: ContractArchiveStatus
  } | null
  flags: ContractImportFlag[]
}

export interface ContractImportCommitRow {
  key: string
  storage_key: string
  filename: string
  employee_number: string
  start_date: string
  end_date?: string | null
  seq_no: number
  existing_contract_id?: string | null
}

export interface ContractImportCommitResult {
  results: {
    key: string
    filename: string
    employee_name?: string | null
    seq_label?: string | null
    version_no?: number | null
    ok: boolean
    error?: string | null
  }[]
  summary: { imported: number; failed: number }
}

// ─── 离职合同台账（P3）───

/** 合同终止方式：expiry 到期终止 / resign 员工辞职解除 / employer 公司解除 / retire 退休终止 /
 *  transfer 调动转签解除 / other 其他 / none 无合同记录 */
export type ContractTerminationType =
  | 'expiry'
  | 'resign'
  | 'employer'
  | 'retire'
  | 'transfer'
  | 'other'
  | 'none'

/** 离职合同台账行：人员 / 合同 / 离职信息 / 手续状态四块 */
export interface DepartureContractView {
  id: string
  // 人员信息
  name: string
  employee_number?: string | null
  /** 飞书头像（按工号对齐通讯录账号带出） */
  avatar_url?: string | null
  department: string
  position: string
  employee_category?: string | null
  // 合同信息（按工号从合同表实时聚合；无合同行时退回离职记录自带起止日期）
  has_contract_rows: boolean
  has_contract: boolean
  contract_count: number
  /** false = 份数仅来自离职台账登记（历史离职人员不在合同表） */
  contract_count_known: boolean
  contracts: {
    id: string
    seq_no: number
    seq_label: string
    term_label: string
    start_date?: string | null
    end_date?: string | null
    archive_status: ContractArchiveStatus
    archive_status_label: string
  }[]
  contract_periods_text: string
  contract_start_date?: string | null
  contract_end_date?: string | null
  term_type_last?: string | null
  term_label_last?: string | null
  archive_status: ContractArchiveStatus
  archive_status_label: string
  // 离职信息
  offboarding_date?: string | null
  offboarding_type: string
  offboarding_reason?: string[] | string | null
  termination_type: ContractTerminationType
  termination_type_label: string
  /** true = HR 人工更正过（否则按离职日期与离职类型自动判定） */
  termination_type_overridden: boolean
  termination_date?: string | null
  approval_ref?: string | null
  approval_refs: string[]
  // 手续状态
  separation_process_no?: string | null
  /** case 离职办结单编号 / manual 人工补录 / null 未登记 */
  process_no_source?: 'case' | 'manual' | null
  certificate_status: 'pending' | 'issued' | 'delivering' | 'signed'
  certificate_status_label: string
  contract_original_status: 'unrecovered' | 'recovered' | 'waived'
  contract_original_status_label: string
}

export interface DepartureContractListParams {
  department?: string
  date_from?: string
  date_to?: string
  termination_type?: ContractTerminationType
  keyword?: string
  page?: number
  page_size?: number
}

export interface DepartureContractFilterOptions {
  termination_types: { value: ContractTerminationType; label: string }[]
  certificate_statuses: { value: string; label: string }[]
  original_statuses: { value: NonNullable<DepartureContractView['contract_original_status']>; label: string }[]
}

/** 离职合同台账人工项（终止方式更正 / 审批依据 / 流程单号 / 原件回收状态） */
export interface DepartureContractProcedureInput {
  /** 传空串 = 清除更正，恢复自动判定 */
  termination_type?: string | null
  approval_ref?: string | null
  separation_process_no?: string | null
  contract_original_status: NonNullable<DepartureContractView['contract_original_status']>
}

// ─── 离职办理（OffboardingCase 状态机）───

export type OffboardingCaseStatus =
  | 'draft'
  | 'approving'
  | 'clearing'
  | 'cert_issuing'
  | 'delivering'
  | 'signed'
  | 'closed'
  | 'canceled'

export type ClearanceCategory = 'admin' | 'finance' | 'hr' | 'work'

export interface OffboardingClearanceItem {
  id: string
  category: ClearanceCategory
  category_label: string
  item_name: string
  status: 'pending' | 'confirmed' | 'deducted'
  status_label: string
  deduction_amount?: number | null
  supplement_amount?: number | null
  remark?: string | null
  confirmed_by?: string | null
  confirmed_at?: string | null
  /** manual HR 登记 / feishu_form 飞书实例回读 / seed 进入清退时落的默认清单 */
  source?: 'manual' | 'feishu_form' | 'seed'
}

export interface OffboardingCase {
  id: string
  case_no: string
  employee_id: string
  departure_record_id?: string | null
  employee_number: string
  name: string
  department: string
  position?: string | null
  level?: string | null
  /** 发起人姓名快照 */
  initiator_name?: string | null
  offboarding_date: string
  offboarding_type: string
  reason?: string | null
  employee_category?: string | null
  application_submitted: boolean
  status: OffboardingCaseStatus
  status_label: string
  approval_track?: 'staff' | 'director' | null
  resignation_instance_code?: string | null
  resignation_finished_at?: string | null
  clearance_instance_code?: string | null
  clearance_finished_at?: string | null
  /** 清退交接审批挂起待发起：还没到建议发起日（离职日前 2 天），到期由轮询自动发起 */
  clearance_pending?: boolean
  /** 清退交接建议发起日（离职日前 2 天） */
  clearance_due_date?: string
  /** 交接人（部门审批后转办） */
  handover_to?: string | null
  /** 部门办事员（确认工作交接事项） */
  dept_clerk?: string | null
  health_check_required: boolean
  health_check_done: boolean
  health_check_date?: string | null
  health_check_file_name?: string | null
  has_health_check_file?: boolean
  /** electronic 电子单张（可邮件发送 PDF）/ paper 纸质两联（含员工签收栏）；
   *  两种都在员工到人事办公室时签收：公司电脑上手写签名，或纸质件上签字后登记 */
  cert_template?: 'electronic' | 'paper' | null
  cert_issued_at?: string | null
  /** 开具人（HR 经办人姓名快照） */
  cert_issued_by?: string | null
  has_cert_file?: boolean
  mail_recipient?: string | null
  mail_sent_at?: string | null
  mail_status?: string | null
  /** 签收方式：handwriting 当面手写签名 / paper 纸质签收登记（存量 mail 为早期线上签字） */
  delivery_channel?: string | null
  paper_signed_at?: string | null
  paper_signed_by?: string | null
  account_deactivated: boolean
  closed_at?: string | null
  remark?: string | null
  created_at?: string | null
}

/** 办理详情：含清退明细与台账签收状态 */
export interface OffboardingCaseDetail extends OffboardingCase {
  clearance_items?: OffboardingClearanceItem[]
  /** 两个审批环节是否接了飞书：未接则走站内登记办结 */
  resignation_feishu?: boolean
  clearance_feishu?: boolean
  /** 档案手机号 / 入职台账登记的邮箱：送达缺省值，HR 不必手填 */
  employee_phone?: string | null
  employee_email?: string | null
  contact?: string
  /** 关联的台账行来自飞书同步：离职日期 / 类型以飞书表为准，平台只读 */
  ledger_synced?: boolean
  /** 签收结果（写在离职台账行上；手写签名与纸质登记都会回写） */
  sign_state?: {
    cert_sign_status?: string | null
    cert_signed_at?: string | null
    cert_sign_name?: string | null
    has_sign_image?: boolean
    cert_issued_at?: string | null
  } | null
}

/** 员工手写签名图（无敏感信息权限时 masked=true、image 为空） */
export interface OffboardingSignatureImage {
  masked: boolean
  image?: string | null
  signed_at?: string | null
  signed_name?: string | null
}

/** 某员工最近的离职办理单（员工档案「离职材料」用）；没有办理单时 case 为 null */
export interface OffboardingCaseByEmployee {
  case: OffboardingCase | null
  /** 还可以发起办理（没有办理单，或最近一张已办结 / 已取消） */
  startable: boolean
}

/** 看板页头统计：各状态单数 + 临期单数（审批 / 清退中且距离职日 ≤ 2 天） */
export interface OffboardingCaseStats {
  counts: Partial<Record<OffboardingCaseStatus, number>>
  overdue: number
  /** 全部有效单（不含已取消之外的历史单都算） */
  total: number
  /** 进行中：待发起 ~ 已签字 */
  active: number
}

/** 员工手写签名图（无敏感信息权限时 masked=true、image 为空） */
export interface OffboardingSignatureImage {
  masked: boolean
  image?: string | null
  signed_at?: string | null
  signed_name?: string | null
}

/** 当面手写签名的入参：员工在人事办公室的公司电脑上签，签名图随档案留存 */
export interface OffboardingSignatureInput {
  signature: string
  signed_name?: string
}

// ─── 离职台账增强（筛选 / 勾选导出 / 保存视图 / 导出留痕）───

/** 台账筛选条件：键名与后端一致，保存视图 / 导出留痕里存的就是它 */
export interface DepartureLedgerFilters {
  keyword?: string
  department?: string
  position?: string
  offboarding_type?: string
  offboarding_reason?: string
  gender?: string
  education?: string
  employee_category?: string
  offboarding_date_from?: string
  offboarding_date_to?: string
  /** 办结单状态；'none' = 未发起办理 */
  approval_status?: string
  cert_issued?: boolean
  cert_signed?: boolean
}

export interface DepartureLedgerSort {
  sort_by?: 'offboarding_date' | 'name' | 'department'
  sort_order?: 'asc' | 'desc'
}

/** 台账行 = 离职台账记录 + 办理流程信息（按工号挂最近一张办结单） */
export interface DepartureLedgerRow extends DepartureRecord {
  has_sign_image?: boolean
  case_id?: string | null
  case_no?: string | null
  approval_status?: OffboardingCaseStatus | null
  approval_status_label?: string
  cert_issued?: boolean
  cert_signed?: boolean
  /** 四部门清退进度与扣补金额（没有办结单时各项为 0） */
  clearance?: Record<ClearanceCategory, ClearanceSummary>
  /** 该行来自飞书离职表同步：离职日期 / 类型以飞书表为准 */
  ledger_synced?: boolean
  /** 员工档案 ID（台账里只有工号，关联档案后带出） */
  employee_id?: string | null
  /** 能否从这一行直接发起离职办理；不能的话原因在 start_block_reason */
  startable?: boolean
  start_block_reason?: string | null
  /** 证明模板与 HR 负责人（开具人） */
  cert_template?: 'electronic' | 'paper' | null
  hr_owner?: string | null
}

export interface ClearanceSummary {
  total: number
  done: number
  deduction: number
  supplement: number
}

export interface DepartureLedgerFilterOptions {
  departments?: string[]
  positions?: string[]
  offboarding_types?: string[]
  genders?: string[]
  educations?: string[]
  employee_categories?: string[]
  offboarding_reasons?: string[]
  approval_statuses?: { value: string; label: string }[]
}

export interface DepartureExportColumn {
  key: string
  label: string
  group: string
}

export interface DepartureExportColumnCatalog {
  columns: DepartureExportColumn[]
  default_keys: string[]
}

/** 保存视图（个人维度）：常用筛选条件 + 导出字段一键调用 */
export interface DepartureSavedView {
  id: string
  name: string
  filters: DepartureLedgerFilters
  columns: string[]
  is_default: boolean
  created_at?: string | null
}

/** 导出留痕：操作人 / 时间 / 筛选条件 / 字段 / 条数 */
export interface DepartureExportLog {
  id: string
  operator_name: string
  created_at?: string | null
  /** 键已还原成中文字段名 */
  filters: Record<string, unknown>
  columns: string[]
  row_count: number
}

export interface DepartureLedgerQueryParams extends DepartureLedgerFilters, DepartureLedgerSort {
  page?: number
  page_size?: number
}

/** 培训人员名单「跟随员工档案」：生效的例外模式（空串 = 跟随全局字段规则） */
export type RosterFollowMode = '' | 'follow' | 'manual'

/** 例外来自哪里：member 按工号 / department 按名单体现部门；空串 = 无例外 */
export type RosterFollowSource = '' | 'member' | 'department'

export interface RosterFollowOption {
  /** 后端 ORM 字段名 */
  attr: string
  label: string
}

/** 按工号的例外；已移出名单的人姓名/部门为 null（例外保留，重新进名单仍生效） */
export interface RosterFollowException {
  employee_number: string
  mode: 'follow' | 'manual'
  name: string | null
  department: string | null
}

/** 按部门的例外：对员工档案里属于该部门的所有名单人员生效（低于人员例外）。
 *  部门以员工档案为准（组织架构的源头），不是名单上显示的部门名。
 *  count 是名单上属于该部门的人数；为 0 说明已匹配不到人（档案里部门改名 / 人员调走），规则暂不生效 */
export interface RosterFollowDepartmentException {
  department: string
  mode: 'follow' | 'manual'
  count: number
}

/** 员工档案里出现过的部门及名单上属于该部门的人数（不含兜底占位「未分类」） */
export interface RosterFollowDepartmentOption {
  name: string
  count: number
}

export interface RosterFollowConfig {
  /** 全局跟随档案的字段（ORM 字段名） */
  fields: string[]
  department_modes: Record<string, 'follow' | 'manual'>
  department_exceptions: RosterFollowDepartmentException[]
  /** 可选部门清单（已配置的不在其中） */
  departments: RosterFollowDepartmentOption[]
  member_modes: Record<string, 'follow' | 'manual'>
  exceptions: RosterFollowException[]
  /** 可配置为跟随的字段 */
  followable: RosterFollowOption[]
  /** 恒跟随、不开放配置的字段（人员状态） */
  locked: RosterFollowOption[]
  /** 员工档案没有来源、只能在名单维护的字段 */
  unsupported: RosterFollowOption[]
}

export interface RosterFollowConfigInput {
  fields: string[]
  member_modes: Record<string, 'follow' | 'manual'>
  department_modes: Record<string, 'follow' | 'manual'>
  /** true=保存并立即应用；false=只预览影响，不落库 */
  apply: boolean
}

/** 保存前的影响预览：将用档案覆盖多少人、各字段多少个值 */
export interface RosterFollowPreview {
  total: number
  changed: number
  field_changes: Record<string, number>
  dry_run: boolean
}

// ─── 培训人员名单的列头筛选 ───

/** 名单列头筛选的下拉选项：各可筛选列在名单上出现过的取值（后端聚合，跟随数据变化） */
export interface TrainingRosterFilterOptions {
  actual_department?: string[]
  team?: string[]
  position?: string[]
  duty?: string[]
  report_level?: string[]
  job_category?: string[]
  variety?: string[]
  concurrent_variety?: string[]
  education?: string[]
  status_category?: string[]
  work_status?: string[]
  certificates?: string[]
  /** 「资格」是多项，选项是出现过的单项 */
  qualification?: string[]
  training_id?: string[]
  dept_head_trainer?: string[]
  safety_training_score?: string[]
}

/**
 * 培训人员名单的列头筛选（页面状态）：下拉为单值；日期列为 [起, 止]（YYYY-MM-DD）。
 * 键 = 名单行字段名；「资格」列的键是 qualification（包含其中一项）。
 * 列表与「下载名单」共用，保证所见即所得。
 */
export interface TrainingRosterFilters {
  actual_department?: string
  team?: string
  position?: string
  duty?: string
  report_level?: string
  job_category?: string
  variety?: string
  concurrent_variety?: string
  education?: string
  status_category?: string
  work_status?: string
  certificates?: string
  qualification?: string
  training_id?: string
  dept_head_trainer?: string
  safety_training_score?: string
  graduation_date?: [string, string]
  hire_date?: [string, string]
  departure_date?: [string, string]
  safety_training_date?: [string, string]
  culture_training_date?: [string, string]
  gmp_training_date?: [string, string]
}

/** 名单列表 / 导出接口的筛选参数：下拉列原样传，日期区间拆成 <字段>_after / <字段>_before */
export interface TrainingRosterFilterParams {
  actual_department?: string
  team?: string
  position?: string
  duty?: string
  report_level?: string
  job_category?: string
  variety?: string
  concurrent_variety?: string
  education?: string
  status_category?: string
  work_status?: string
  certificates?: string
  qualification?: string
  training_id?: string
  dept_head_trainer?: string
  safety_training_score?: string
  graduation_date_after?: string
  graduation_date_before?: string
  hire_date_after?: string
  hire_date_before?: string
  departure_date_after?: string
  departure_date_before?: string
  safety_training_date_after?: string
  safety_training_date_before?: string
  culture_training_date_after?: string
  culture_training_date_before?: string
  gmp_training_date_after?: string
  gmp_training_date_before?: string
}

// ─── 考核题目（考核矩阵选题 / 题库 / 厂级一级材料共用的统一形态） ───

export type {
  AssessmentQuestion,
  AssessmentQuestionOption,
  AssessmentQuestionSource,
  AssessmentQuestionType,
} from './assessmentQuestions'
export { ASSESSMENT_QUESTION_TYPE_LABELS } from './assessmentQuestions'

/** 邮件通知记录：系统发出的录用通知 / 离职证明邮件的发送日志 */
export interface NotificationLog {
  id: string
  created_at: string | null
  employee_name: string | null
  recipient: string
  /** offer=录用通知 departure_cert=离职证明 */
  email_type: string
  subject: string
  /** sent=已发送 failed=未发送 */
  status: string
  error_message: string | null
}

/** 删除通知记录的结果：失败不抛错、带中文原因（Server Action 抛出的错误在线上构建会被脱敏成英文） */
export type NotificationLogDeleteResult =
  | { ok: true; message: string }
  | { ok: false; error: string }

// ─── AI 简历筛选 ───

export type {
  AiActionResult,
  CandidateProfile,
  DimensionAssessmentItem,
  ResumeScreeningResultItem,
  ScreeningScoreRow,
  ScreeningSection,
} from './resumeScreening'

// ─── 部门数据权限（系统配置）：授权「指定人员」 ───

export type { GrantPerson } from './deptAccess'
