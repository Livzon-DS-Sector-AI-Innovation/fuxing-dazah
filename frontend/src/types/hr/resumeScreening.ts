// AI 简历筛选的结果类型 —— 数据源 POST /hr/resume-screening/{job_requirement_id}
// 独立成文件：'use server' 的 actions 文件不能导出类型（turbopack ACTIONS_MANIFEST 陷阱）。

/**
 * AI 类请求的结果信封：错误以返回值透出而非抛出，页面直接按 ok 分支展示真实原因
 * （如「AI 输出超限被截断」）。当初这样定是因为生产模式 Next.js 会把 Server Action
 * 抛出的错误吞成 digest 通用文案；调用方已按 ok 分支，契约保持不变。
 */
export type AiActionResult<T> =
  | { ok: true; data: T }
  | { ok: false; error: string }

/** 分析报告小节（优势/硬伤），结构对齐《岗位适配度分析+复试推荐意见》范例 */
export interface ScreeningSection {
  title: string
  detail: string
}

/** 胜任度打分表行：group 为四组固定框架，组内维度按岗位定制 */
export interface ScreeningScoreRow {
  group: '专业能力' | '基础匹配' | '发展潜力' | '软实力' | null
  dimension: string
  score: number
  comment: string
}

/** 候选人信息卡片（AI 结构化解析，对齐飞书 AI 直聘筛选表） */
export interface CandidateProfile {
  education?: string
  school?: string
  major?: string
  current_position?: string
  current_company?: string
  expected_position?: string
  intended_city?: string
  work_years?: number
  age?: string
  gender?: string
  employment_status?: string
  skills?: string[]
  phone?: string
  email?: string
}

/** 能力维度评估子项（四组固定：专业能力/基础匹配/发展潜力/软实力） */
export interface DimensionAssessmentItem {
  label: string
  text: string
}

export interface ResumeScreeningResultItem {
  id: string
  job_requirement_id: string
  /** 所属岗位（岗位已删时为空，前端回落 jd_snapshot） */
  job_name: string | null
  job_department: string | null
  /** 岗位侧候选人存量简历直接初筛时回链的候选人（上传初筛→转候选人为空） */
  candidate_id: string | null
  jd_snapshot: string
  file_name: string
  candidate_name: string | null
  core_evaluation: string | null
  talent_category: 'A' | 'B' | 'C' | null
  candidate_profile: CandidateProfile
  dimension_assessment: Partial<Record<'专业能力' | '基础匹配' | '发展潜力' | '软实力', DimensionAssessmentItem[]>>
  match_report: string | null
  total_score: number
  recommendation: '强烈推荐' | '推荐' | '待定' | '不推荐'
  advantages: ScreeningSection[]
  flaws: ScreeningSection[]
  score_table: ScreeningScoreRow[]
  final_verdict: string | null
  final_reasons: string[]
  model_version: string | null
  created_by_name: string | null
  created_at: string | null
}
