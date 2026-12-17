/**
 * 考核题目的统一形态（与后端 assessment_questions 同构）。
 * 考核矩阵选题、题库、厂级一级材料之间流转的题目都用这一种：
 * 从题库选的、上传文件解析的、AI 生成的、手工录入的，进了「已选题目」就是同一个形状。
 */

/** 题型：问答/简答、单选、判断、多选、填空 */
export type AssessmentQuestionType = 'qa' | 'choice' | 'true_false' | 'multi_choice' | 'fill_blank'

/** 这道题怎么来的 */
export type AssessmentQuestionSource = '题库' | '上传' | 'AI生成' | '手工录入'

export interface AssessmentQuestionOption {
  label: string
  text: string
}

export interface AssessmentQuestion {
  type: AssessmentQuestionType
  question: string
  /** 选择题的选项；问答/判断/填空没有 */
  options?: AssessmentQuestionOption[]
  answer: string
  score: number
  source: AssessmentQuestionSource
  /** 题库题目的 SOP/文件编号，其他来源为空 */
  file_no?: string | null
  /** 题库里这道题的 ID（来源为题库时有） */
  bank_id?: string
  /** 所属题库的主题：二级题目池里的题库题带它（一级那套题没有），用来标出是哪份关联题库的题 */
  subject?: string | null
}

export const ASSESSMENT_QUESTION_TYPE_LABELS: Record<AssessmentQuestionType, string> = {
  qa: '问答',
  choice: '单选',
  true_false: '判断',
  multi_choice: '多选',
  fill_blank: '填空',
}
