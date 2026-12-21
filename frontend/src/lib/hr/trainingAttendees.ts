// 受训人员口径：培训材料取人、病假 / 产假 / 事假人数统一读培训人员名单的「员工状态」。
//
// 与后端 app/modules/hr/service/training_attendees.py 是同一份规则：那边管服务端取人
// （SOP 全套材料、厂级一二级名单、导出通知 / 签到表 / 评估表），这边管页面上已经把名单行
// 取回来之后自己剔人、数人数的地方（培训通知页、厂级培训页）。改规则两边一起改。
//
// 2026-12-11 用户口径：非在岗的人（病假 / 产假 / 事假等）自动排除在培训材料（通知 / 签到表 /
// SOP / 厂级名单）的受训名单之外，人数关联写入培训效果评估表的「缺席原因」栏。「员工花名册」
// 不走这套口径：只剔除离职的人，非在岗的照常在册（2026-12-16 用户补充）。此前这些统计读的是
// 「人员状态」里的病假 / 产假——那一列恒跟随员工档案、名单上改不了，同步启用后没有入口能标成病假 / 产假。

/** 不出席培训的人员状态（随员工档案同步的那一列，与员工状态无关） */
const NON_ATTENDEE_STATUSES = new Set(['离职', '待审批'])

/** 请假（非在岗）的员工状态 → LeaveCounts 的字段 */
const LEAVE_FIELDS: Record<string, keyof LeaveCounts> = {
  病假: 'sick',
  产假: 'maternity',
  事假: 'personal',
}

/** 名单上的请假人数：写培训效果评估表「缺席原因」栏的病假 / 产假 / 事假 */
export interface LeaveCounts {
  sick: number
  maternity: number
  personal: number
}

/** 没人请假（厂级一级名单是合成名单，本就不含请假的人） */
export const NO_LEAVE: LeaveCounts = { sick: 0, maternity: 0, personal: 0 }

/** 员工状态是不是在岗（没写的按在岗：名单列非空、默认在岗，接口上的行一定有值） */
export function isOnDuty(workStatus: string | null | undefined): boolean {
  return (workStatus || '在岗') === '在岗'
}

/** 这个人算不算能出席受训名单：非离职 / 待审批，且员工状态为在岗 */
export function isAttendee(
  status: string | null | undefined,
  workStatus: string | null | undefined,
): boolean {
  return !NON_ATTENDEE_STATUSES.has(status ?? '') && isOnDuty(workStatus)
}

/** 一行行名单数出请假人数；离职 / 待审批的人不算请假（与服务端 query_leave_counts 同口径） */
export function countLeave(
  rows: ReadonlyArray<{ status?: string | null; work_status?: string | null }> | null | undefined,
): LeaveCounts {
  const counts = { ...NO_LEAVE }
  for (const row of rows ?? []) {
    const field = LEAVE_FIELDS[row.work_status ?? '']
    if (field && !NON_ATTENDEE_STATUSES.has(row.status ?? '')) counts[field] += 1
  }
  return counts
}

/** 数请假人数用的名单行形态：工号/姓名用于跨部门去重，品种两列用于范围筛选 */
export interface RosterRow {
  employee_number?: string | null
  name?: string | null
  status?: string | null
  work_status?: string | null
  variety?: string | null
  concurrent_variety?: string | null
}

/**
 * 按「拉取的人员」归口数请假人数（2026-12-18 用户口径）：
 * - varietyFilter 非空时只统计命中品种关键词的人——培训范围被品种筛选收窄后，请假人数跟着收窄；
 * - 同一人（工号，空工号退化姓名）跨部门只算一次，与受训名单的去重口径一致。
 */
export function countLeaveScoped(
  rows: ReadonlyArray<RosterRow> | null | undefined,
  varietyFilter: ReadonlyArray<string>,
): LeaveCounts {
  const seen = new Set<string>()
  const picked: RosterRow[] = []
  for (const row of rows ?? []) {
    if (varietyFilter.length > 0 && !varietyFilter.some((v) =>
      (row.variety || '').includes(v) || (row.concurrent_variety || '').includes(v)
    )) continue
    const key = row.employee_number || `#${row.name || ''}`
    if (seen.has(key)) continue
    seen.add(key)
    picked.push(row)
  }
  return countLeave(picked)
}
