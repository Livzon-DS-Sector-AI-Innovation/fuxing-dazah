'use client'

// SOP 目录（文件板块 / 岗位目录 / 过时文件库）与厂级培训分类拉人的浏览器直连请求
// （review 15：读操作禁止走 Server Action——没有缓存去重、客户端串联派发；写操作仍留在
// actions/hr/sopDirectory.ts，与全站写口径一致）。文件导入的直传见文件尾 importSopDirectoryDirect。

import { apiFetchPaginated, apiGet, apiGetWithMeta } from '@/lib/http-client'
import { fetchHrBlob } from './_http'
import { sortTrainingDepartments } from '@/lib/hr'
import type { SopClassificationOption, SopPersonnelOption } from '@/types/hr'
import type {
  SopDirectoryDepartments,
  SopDocument,
  SopDocumentListParams,
  SopImportResult,
  SopObsoleteDocument,
  SopObsoleteListParams,
  SopPosition,
  SopPositionCatalog,
  SopPositionDetail,
  SopSection,
  SopSectionDetail,
} from '@/types/hr/sopDirectory'

const API_BASE = `${process.env.NEXT_PUBLIC_API_BASE_URL}/api/v1`

interface PagedEnvelope<T> {
  data: T[]
  meta: { total: number; page: number; page_size: number }
}

function qs(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.append(key, String(value))
  }
  const s = search.toString()
  return s ? `?${s}` : ''
}

// ─── 部门选项 ───

/** 部门下拉（2026-12-23 起双口径）：data = 页面筛选用的可见部门（培训管理员全部可见），
 *  managed = 新建板块 / 岗位、上传目录文件可选的授权部门——写操作按它收口，下拉不给点了必报错的选项。
 *  纯培训角色没有组织架构查看权限，组织架构那一路会 403——不能整段失败，拿得到就并上。 */
export async function fetchSopDirectoryDepartmentOptions(): Promise<{
  data: string[]
  managed: string[]
}> {
  const [orgRes, dirRes] = await Promise.allSettled([
    apiGet<{ name?: string }[]>('/api/v1/hr/departments?page=1&page_size=200'),
    apiGet<SopDirectoryDepartments>('/api/v1/hr/sop-catalog/directory/departments'),
  ])
  if (dirRes.status === 'rejected' && orgRes.status === 'rejected') throw dirRes.reason
  const names = new Set<string>()
  if (orgRes.status === 'fulfilled') {
    for (const item of orgRes.value ?? []) if (item?.name) names.add(item.name)
  }
  if (dirRes.status === 'fulfilled') {
    for (const name of dirRes.value?.departments ?? []) if (name) names.add(name)
  }
  return {
    data: sortTrainingDepartments(names),
    managed: dirRes.status === 'fulfilled' ? (dirRes.value?.managed ?? []) : [],
  }
}

// ─── 文件板块 ───

export async function fetchSopSections(params: {
  department?: string
  keyword?: string
}): Promise<{ data: SopSection[] }> {
  return { data: await apiGet<SopSection[]>(`${API_BASE}/hr/sop-catalog/sections${qs(params)}`) }
}

export async function fetchSopSectionDetail(id: string): Promise<{ data: SopSectionDetail }> {
  return {
    data: await apiGet<SopSectionDetail>(`${API_BASE}/hr/sop-catalog/sections/${encodeURIComponent(id)}`),
  }
}

// ─── 岗位目录 ───

export async function fetchSopPositions(params: {
  department?: string
  keyword?: string
}): Promise<{ data: SopPosition[]; canImportOrg?: boolean }> {
  // meta 里带着「从人事岗位导入」的能力位（数据范围受限的管理员页面上不显示入口）
  const res = await apiGetWithMeta<SopPosition[]>(
    `${API_BASE}/hr/sop-catalog/directory${qs(params)}`,
  )
  return {
    data: res.data ?? [],
    canImportOrg: res.meta?.can_import_org === true,
  }
}

export async function fetchSopPositionDetail(id: string): Promise<{ data: SopPositionDetail }> {
  return {
    data: await apiGet<SopPositionDetail>(
      `${API_BASE}/hr/sop-catalog/directory/${encodeURIComponent(id)}`,
    ),
  }
}

/** 岗位目录清单：保存过用保存的明细，没保存过给所挂板块文件并集的草稿 */
export async function fetchSopPositionCatalog(id: string): Promise<{ data: SopPositionCatalog }> {
  return {
    data: await apiGet<SopPositionCatalog>(
      `${API_BASE}/hr/sop-catalog/directory/${encodeURIComponent(id)}/catalog-list`,
    ),
  }
}

/** 岗位当前的板块文件并集（「重新从板块带出」用），保存状态和培训类别照实带回 */
export async function fetchSopPositionCatalogDraft(id: string): Promise<{ data: SopPositionCatalog }> {
  return {
    data: await apiGet<SopPositionCatalog>(
      `${API_BASE}/hr/sop-catalog/directory/${encodeURIComponent(id)}/catalog-list/draft`,
    ),
  }
}

/** 培训类别联想词：已保存的清单上用过的值 */
export async function fetchSopCatalogTrainingCategories(): Promise<string[]> {
  return apiGet<string[]>(`${API_BASE}/hr/sop-catalog/directory/catalog-list/training-categories`)
}

/** 导出一个岗位的「员工培训目录清单」（Word，浏览器直连下载）：保存过用保存的明细，
 *  没保存过按板块并集现算；文件名在客户端拼 */
export async function exportSopPositionCatalog(position: {
  id: string; department: string; name: string
}): Promise<{ blob: Blob; filename: string }> {
  const blob = await fetchHrBlob(
    `/hr/sop-catalog/directory/${encodeURIComponent(position.id)}/catalog-list/export`,
    '导出失败',
  )
  return {
    blob,
    filename: `员工培训目录清单_${position.department}_${position.name}.docx`
      .replace(/[\\/:*?"<>|\r\n\t]/g, '_'),
  }
}

/** 批量导出：按岗位列表的筛选口径每个岗位一份目录清单，打包 zip（浏览器直连下载）；
 *  没有明细的岗位不进压缩包 */
export async function exportSopPositionCatalogBatch(params: {
  department?: string; keyword?: string; state?: 'all' | 'linked' | 'unlinked'
}): Promise<{ blob: Blob; filename: string }> {
  const search = new URLSearchParams()
  if (params.department) search.append('department', params.department)
  if (params.keyword) search.append('keyword', params.keyword)
  if (params.state && params.state !== 'all') search.append('state', params.state)
  const query = search.toString()
  const blob = await fetchHrBlob(
    `/hr/sop-catalog/directory/catalog-list/batch-export${query ? `?${query}` : ''}`,
    '导出失败',
  )
  const scope = (params.department || '全部岗位').replace(/[\\/:*?"<>|\r\n\t]/g, '_')
  return { blob, filename: `员工培训目录清单_${scope}_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}.zip` }
}

// ─── SOP 目录（主数据） / 过时文件库 ───

export async function fetchSopDocuments(
  params: SopDocumentListParams,
): Promise<PagedEnvelope<SopDocument>> {
  const page = await apiFetchPaginated<SopDocument>(
    `${API_BASE}/hr/sop-catalog/documents${qs({
      department: params.department,
      section_id: params.section_id,
      file_type: params.file_type,
      linked: params.linked,
      keyword: params.keyword,
      page: params.page,
      page_size: params.page_size,
    })}`,
  )
  return { data: page.items, meta: { total: page.total, page: page.page, page_size: page.page_size } }
}

export async function fetchSopObsolete(
  params: SopObsoleteListParams,
): Promise<PagedEnvelope<SopObsoleteDocument>> {
  const page = await apiFetchPaginated<SopObsoleteDocument>(
    `${API_BASE}/hr/sop-catalog/obsolete${qs({
      department: params.department,
      source: params.source,
      keyword: params.keyword,
      page: params.page,
      page_size: params.page_size,
    })}`,
  )
  return { data: page.items, meta: { total: page.total, page: page.page, page_size: page.page_size } }
}

// ─── 分类标签拉人（厂级培训分场次弹窗用；与 SOP 二级表同一套口径） ───

/** 当前用户的分类选项（清单+打过的标签）与人数；只认本人创建的、跨部门联动 */
export async function fetchFactoryClassificationOptions(): Promise<
  { tag_name: string; count: number }[]
> {
  return apiGet<{ tag_name: string; count: number }[]>(
    `${API_BASE}/hr/factory-training/classification-options`,
  )
}

/** 按分类拉人（可传多个取并集）：排除离职/待审批与非在岗，数据范围同培训名单 */
export async function fetchFactoryClassificationPersonnel(
  classification: string[],
): Promise<SopPersonnelOption[]> {
  const params = new URLSearchParams()
  for (const c of classification) params.append('classification', c)
  return apiGet<SopPersonnelOption[]>(
    `${API_BASE}/hr/factory-training/classification-personnel?${params.toString()}`,
  )
}

// ─── 文件导入（直传） ───

import { fetchHrUpload } from './_http'

/** SOP 目录文件导入（review 7）：浏览器直连后端上传——文件不走 Server Action 通道，
 *  否则 next.config.ts 的 bodySizeLimit 200mb 会把大批文件请求 413（前端 AGENTS.md
 *  明文禁止文件上传走 Server Action）。返回与 actions 层 write() 同口径的结构化结果。 */
export async function importSopDirectoryDirect(input: {
  department: string
  files: File[]
  markSuperseded: boolean
}): Promise<{ ok: true; data: SopImportResult; message: string } | { ok: false; error: string }> {
  const fd = new FormData()
  fd.append('department', input.department)
  fd.append('mark_superseded', String(input.markSuperseded))
  for (const file of input.files) fd.append('files', file, file.name)
  try {
    const res = await fetchHrUpload<{ code: number; message: string; data?: SopImportResult }>(
      '/hr/sop-catalog/import', fd, '导入失败',
    )
    return { ok: true, data: res.data as SopImportResult, message: res.message }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '导入失败' }
  }
}
