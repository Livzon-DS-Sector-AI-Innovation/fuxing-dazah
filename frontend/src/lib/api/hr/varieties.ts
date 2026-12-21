'use client'

// 培训品种字典：管理页 CRUD（浏览器直连后端）。

import { fetchHrJson, fetchHrUpload } from './_http'
import type { TrainingVarietyItem } from '@/types/hr'

const BASE = '/hr/training-varieties'

/** 字典全量（含停用）+ 还没进字典的存量品种名，供品种管理面板展示 */
export async function fetchTrainingVarieties(): Promise<{
  items: TrainingVarietyItem[]
  legacy: string[]
}> {
  const res = await fetchHrJson<{
    data: TrainingVarietyItem[]
    meta?: { legacy?: string[] }
  }>(BASE, '加载品种列表失败')
  return { items: res.data ?? [], legacy: res.meta?.legacy ?? [] }
}

export async function createTrainingVariety(name: string): Promise<TrainingVarietyItem> {
  const res = await fetchHrJson<{ data: TrainingVarietyItem }>(BASE, '新增品种失败', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  })
  return res.data
}

/** 改名 / 启停用；改名连带更新名单与授权品种限定，message 会说明受影响行数 */
export async function updateTrainingVariety(
  id: string, payload: { name?: string; is_active?: boolean },
): Promise<{ data: TrainingVarietyItem; message: string }> {
  const res = await fetchHrJson<{ data: TrainingVarietyItem; message: string }>(
    `${BASE}/${id}`, '保存失败',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  )
  return { data: res.data, message: res.message || '已保存' }
}

export async function deleteTrainingVariety(id: string): Promise<void> {
  await fetchHrJson(`${BASE}/${id}`, '删除失败', { method: 'DELETE' })
}

/** 一键收录全部存量品种（幂等，管理员触发）：返回本次收录数 */
export async function collectLegacyVarieties(): Promise<number> {
  const res = await fetchHrJson<{ data: { collected: number } }>(
    `${BASE}/collect-legacy`, '收录存量品种失败',
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
  )
  return res.data?.collected ?? 0
}

/** 批量导入品种：Excel 第一列或粘贴文本；返回导入/跳过/非法三份清单 */
export async function importVarieties(params: {
  file?: File
  text?: string
}): Promise<{ imported: string[]; skipped: string[]; invalid: string[] }> {
  const fd = new FormData()
  if (params.file) fd.append('file', params.file)
  if (params.text) fd.append('text', params.text)
  const res = await fetchHrUpload<{
    data: { imported: string[]; skipped: string[]; invalid: string[] }
  }>(`${BASE}/import`, fd, '导入品种失败')
  return res.data
}

/** 名单品种导入结果 */
export interface RosterVarietyImportResult {
  updated: number
  blank: number
  not_found: string[]
  invalid: { employee_number: string; reason: string }[]
  varieties_added: string[]
}

/** 按工号批量导入名单品种（Excel：工号 / 品种 / 兼任品种 列） */
export async function importRosterVarieties(file: File): Promise<RosterVarietyImportResult> {
  const fd = new FormData()
  fd.append('file', file)
  const res = await fetchHrUpload<{ data: RosterVarietyImportResult }>(
    '/hr/employee-sync/training-roster/import-varieties', fd, '导入名单品种失败',
  )
  return res.data
}
