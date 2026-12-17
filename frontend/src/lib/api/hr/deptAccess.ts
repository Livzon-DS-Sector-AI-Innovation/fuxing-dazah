'use client'

// 部门数据权限（系统配置）：授权「指定人员」的候选搜索，浏览器直连后端。
// 授权本身的增改查仍走 actions/hr/system.ts（存量 Server Action：后端 400 的文案要结构化带回页面）。

import type { GrantPerson } from '@/types/hr'
import { fetchHrJson } from './_http'

// 下拉一次只放得下几十个人；后端按名单顺序（部门顺序 + 职位由高到低）给前 N 个
const PERSON_OPTIONS_LIMIT = 50

/** 「指定人员」的候选：全名单按姓名 / 工号搜，不按部门限制（兼任在别处体现的人要从授权部门以外选）。
 *  不传关键词时返回前 50 个，下拉一打开不至于空白。只含名单上未离职的人 */
export async function fetchGrantPersonOptions(keyword?: string): Promise<GrantPerson[]> {
  const query = new URLSearchParams({ limit: String(PERSON_OPTIONS_LIMIT) })
  const trimmed = keyword?.trim()
  if (trimmed) query.set('keyword', trimmed)
  const res = await fetchHrJson<{ data: GrantPerson[] }>(
    `/hr/user-department-access/person-options?${query.toString()}`,
    '搜索人员失败',
  )
  return res.data
}
