'use client'

import { qualityFetch } from './_http'
import type { ActionResult, PersonnelItem, PlanBoardItem, ShiftGroupData, ShiftMemberCandidate, ShiftTeamItem } from '@/types/quality'

export async function fetchPersonnel(keyword?: string): Promise<ActionResult<{ data: { items: PersonnelItem[]; total: number } }>> {
  const q = new URLSearchParams()
  if (keyword) q.set('keyword', keyword)
  // 拉全量：看板里的选人是本地过滤，截断后排在名单外的人永远搜不到
  q.set('limit', '9999')
  return qualityFetch<{ data: { items: PersonnelItem[]; total: number } }>(`/api/v1/identity/personnel?${q.toString()}`, { fallback: '获取人员名单失败' })
}

/**
 * 班组成员的可选人员（质量控制部）。
 * 规则只在后端（按通讯录同步的最新部门算，调岗后跟着变）；人员名单上的 department 是建号时的旧值，
 * 不能拿它在前端自己筛。
 */
export async function fetchShiftMemberCandidates(): Promise<ActionResult<{ data: ShiftMemberCandidate[] }>> {
  return qualityFetch<{ data: ShiftMemberCandidate[] }>(`/api/v1/quality/shift/member-candidates`, { fallback: '获取班组成员候选失败' })
}

export async function fetchShiftTeams(): Promise<ActionResult<{ data: ShiftTeamItem[] }>> {
  return qualityFetch<{ data: ShiftTeamItem[] }>(`/api/v1/quality/shift/teams`, { fallback: '获取班组失败' })
}

export async function createShiftTeam(input: { name: string; group_key?: string; member_ids: string[]; seq: number; remark?: string }): Promise<ActionResult<{ message: string; data: { id: string; name: string } }>> {
  return qualityFetch<{ message: string; data: { id: string; name: string } }>(`/api/v1/quality/shift/teams`, { method: 'POST', json: input, fallback: '保存班组失败' })
}

export async function updateShiftTeam(id: string, input: { name: string; group_key?: string; member_ids: string[]; seq: number; remark?: string }): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/shift/teams/${id}`, { method: 'PUT', json: input, fallback: '更新班组失败' })
}

export async function deleteShiftTeam(id: string): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/shift/teams/${id}`, { method: 'DELETE', fallback: '删除班组失败' })
}

export async function fetchShiftConfig(): Promise<ActionResult<{ data: { start_date: string | null; period_days: number; duty_teams: number; team_order: string[] | null } }>> {
  return qualityFetch<{ data: { start_date: string | null; period_days: number; duty_teams: number; team_order: string[] | null } }>(`/api/v1/quality/shift/config`, { fallback: '获取轮换配置失败' })
}

export async function saveShiftConfig(input: { start_date: string; period_days: number; duty_teams: number; team_order?: string[]; group?: string }): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/shift/config`, { method: 'PUT', json: input, fallback: '保存轮换配置失败' })
}

export async function fetchShiftGroups(): Promise<ActionResult<{ data: ShiftGroupData; meta?: { scope_groups?: string[] } | null }>> {
  return qualityFetch<{ data: ShiftGroupData; meta?: { scope_groups?: string[] } | null }>(`/api/v1/quality/shift/groups`, { fallback: '获取组别失败' })
}

export async function saveShiftItemGroups(mapping: Record<string, string[]>): Promise<ActionResult<{ message: string }>> {
  return qualityFetch<{ message: string }>(`/api/v1/quality/shift/item-groups`, { method: 'PUT', json: mapping, fallback: '保存组别映射失败' })
}

export async function fetchPlanBoard(): Promise<ActionResult<{ data: PlanBoardItem[]; meta?: { scope_groups?: string[] } | null }>> {
  return qualityFetch<{ data: PlanBoardItem[]; meta?: { scope_groups?: string[] } | null }>(`/api/v1/quality/plans/board`, { fallback: '获取排班看板失败' })
}

export async function savePlanAssignments(planId: string, assignments: { sop_no: string; assignee_id: string }[]): Promise<ActionResult<{ message: string; data: PlanBoardItem }>> {
  return qualityFetch<{ message: string; data: PlanBoardItem }>(`/api/v1/quality/inspection-plans/${planId}/assignments`, { method: 'PUT', json: { assignments }, fallback: '排班保存失败' })
}

export async function notifyPlanAssignments(planId: string): Promise<ActionResult<{ message: string; data: { notified: number; skipped: number } }>> {
  return qualityFetch<{ message: string; data: { notified: number; skipped: number } }>(`/api/v1/quality/inspection-plans/${planId}/notify`, { method: 'POST', json: {}, fallback: '排班通知下发失败' })
}
