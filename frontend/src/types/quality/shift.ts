// Quality 模块类型：任务看板：班组、轮换配置、排班与计划看板

export interface PlanBoardItem {
  plan_id: string
  department: string
  product_name: string
  batch_no: string | null
  plan_time: string
  status: string
  notified_at: string | null
  task_id: string | null
  task_status: string | null
  sops: { sop_no: string; items: string[]; filled: number; total: number }[]
  assignments: { sop_no: string; assignee_id: string; assignee_name: string | null }[]
}

export interface TaskAssignment {
  sop_no: string
  assignee_id: string
  assignee_name: string | null
  items: string[]
  filled: number
  total: number
  remark: string | null
}

export interface BoardTask {
  task_id: string
  product_name: string
  batch_number: string
  status: string
  report_date: string | null
  filled: number
  total: number
  assignments: TaskAssignment[]
  unassigned_sops: string[]
}

export interface PersonnelItem {
  id: string
  name: string
  employee_no: string | null
  department: string | null
}

/** 班组成员的可选人员（质量控制部）；department 是通讯录同步的最新部门，不是建号时的旧值 */
export interface ShiftMemberCandidate {
  id: string
  name: string
  department: string | null
}

export interface ShiftTeamItem {
  id: string
  name: string
  group_key: string
  member_ids: string[]
  member_names: string[]
  seq: number
  remark: string | null
}

export interface ShiftGroupData {
  groups: { group: string; configured: boolean; teams: { id: string; name: string }[]; members: { id: string; name: string }[]; all_members: { id: string; name: string }[] }[]
  mapping: Record<string, string[]>
}
