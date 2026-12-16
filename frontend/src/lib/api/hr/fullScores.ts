'use client'

// 问答实操记录表的「满分设置」（12-16 用户）：生成材料的弹窗里选中的人恒满分、算进优秀人数、不参与随机。
// 名单存在各自出记录表的载体上——厂级一级存批次、二级存部门场次，SOP 总表存登记记录、二级表存条目；
// 导出记录表与写台账读同一份设置。候选名单与当前设置随批次详情 / 材料预览接口下发，这里只有保存。

import { fetchHrJson } from './_http'
import type { FactoryBatchDetail } from '@/types/hr/factoryTraining'

const JSON_PUT = { method: 'PUT', headers: { 'Content-Type': 'application/json' } } as const

/** 保存厂级一级问答记录表的满分名单（传全量；空数组=清除）。不在一级名单里的人后端丢弃。返回整份批次详情 */
export async function setFactoryLevel1FullScores(batchId: string, names: string[]): Promise<FactoryBatchDetail> {
  const res = await fetchHrJson<{ data: FactoryBatchDetail }>(
    `/hr/factory-training/batches/${batchId}/level1-full-scores`,
    '保存满分名单失败',
    { ...JSON_PUT, body: JSON.stringify({ names }) },
  )
  return res.data
}

/** 保存厂级某场二级转训的问答记录表满分名单（传全量；空数组=清除）。返回整份批次详情（含各部门场次） */
export async function setFactoryRecordFullScores(
  batchId: string, recordId: string, names: string[],
): Promise<FactoryBatchDetail> {
  const res = await fetchHrJson<{ data: FactoryBatchDetail }>(
    `/hr/factory-training/batches/${batchId}/records/${recordId}/full-scores`,
    '保存满分名单失败',
    { ...JSON_PUT, body: JSON.stringify({ names }) },
  )
  return res.data
}

/** 保存 SOP 总表全套材料的问答记录表满分名单（传全量；空数组=清除）。返回生效的名单 */
export async function setSopRecordFullScores(recordId: string, names: string[]): Promise<string[]> {
  const res = await fetchHrJson<{ data: { full_score_names: string[] } }>(
    `/hr/sop-training-records/${recordId}/full-scores`,
    '保存满分名单失败',
    { ...JSON_PUT, body: JSON.stringify({ names }) },
  )
  return res.data.full_score_names
}

/** 保存 SOP 二级表条目的问答记录表满分名单：勾选的每一条都存，选的人按姓名落到各自所在的条目上。
 *  返回 { 条目 ID: 生效的名单 } */
export async function setSopEntriesFullScores(
  entryIds: string[], names: string[],
): Promise<Record<string, string[]>> {
  const res = await fetchHrJson<{ data: { full_scores: Record<string, string[]> } }>(
    '/hr/sop-training-entries/full-scores',
    '保存满分名单失败',
    { ...JSON_PUT, body: JSON.stringify({ ids: entryIds, names }) },
  )
  return res.data.full_scores
}
