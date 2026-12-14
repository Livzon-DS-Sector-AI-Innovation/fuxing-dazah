'use server'

// SOP 目录（重制）：岗位管理目录 / SOP 目录 / 过时文件库 / 上传导入。
// 读接口拿不到就抛错（页面按「加载失败」处理）；写接口一律结构化返回——
// 'use server' 里 throw 出来的错误在线上构建会被脱敏成英文 digest，后端给的中文原因
// （重名、越权、数据范围）到不了用户眼前。

import { sortTrainingDepartments } from '@/lib/hr'
import type {
  SopDocument,
  SopDocumentListParams,
  SopImportResult,
  SopObsoleteAddResult,
  SopObsoleteDocument,
  SopObsoleteListParams,
  SopObsoleteRemoveResult,
  SopPosition,
  SopPositionDetail,
  SopWriteResult,
} from '@/types/hr/sopDirectory'
import { fetchHrApi } from './_helpers'
import { buildQueryString } from './_utils'

interface PagedEnvelope<T> {
  data: T[]
  meta: { total: number; page: number; page_size: number }
}

interface Envelope<T> {
  message: string
  data: T
}

async function write<T>(fallback: string, run: () => Promise<Envelope<T>>): Promise<SopWriteResult<T>> {
  try {
    const res = await run()
    return { ok: true, data: res.data, message: res.message }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : fallback }
  }
}

// ─── 部门选项 ───

/** 部门下拉：组织架构里的部门 ∪ 目录里出现过的部门，去重后按培训系统的部门顺序排。
 *  纯培训角色没有组织架构查看权限，那一路会 403——不能整段失败，拿得到就并上。 */
export async function fetchSopDirectoryDepartmentOptions(): Promise<{ data: string[] }> {
  const [orgRes, dirRes] = await Promise.allSettled([
    fetchHrApi<{ data: { name?: string }[] }>(
      '/hr/departments?page=1&page_size=200',
      { errorMessage: '获取部门列表失败' },
    ),
    fetchHrApi<{ data: string[] }>('/hr/sop-catalog/directory/departments', {
      errorMessage: '获取部门列表失败',
    }),
  ])
  if (dirRes.status === 'rejected' && orgRes.status === 'rejected') throw dirRes.reason
  const names = new Set<string>()
  if (orgRes.status === 'fulfilled') {
    for (const item of orgRes.value.data ?? []) if (item?.name) names.add(item.name)
  }
  if (dirRes.status === 'fulfilled') {
    for (const name of dirRes.value.data ?? []) if (name) names.add(name)
  }
  return { data: sortTrainingDepartments(names) }
}

// ─── 岗位管理目录 ───

export async function fetchSopPositions(params: {
  department?: string
  keyword?: string
}): Promise<{ data: SopPosition[] }> {
  return fetchHrApi(`/hr/sop-catalog/directory${buildQueryString(params)}`, {
    errorMessage: '获取岗位列表失败',
  })
}

export async function fetchSopPositionDetail(id: string): Promise<{ data: SopPositionDetail }> {
  return fetchHrApi(`/hr/sop-catalog/directory/${encodeURIComponent(id)}`, {
    errorMessage: '获取岗位文件失败',
  })
}

export async function createSopPosition(input: {
  department: string
  name: string
}): Promise<SopWriteResult<SopPosition>> {
  return write('新增岗位失败', () => fetchHrApi<Envelope<SopPosition[]>>('/hr/sop-catalog/directory', {
    method: 'POST',
    body: JSON.stringify(input),
    errorMessage: '新增岗位失败',
  }).then((res) => ({ message: res.message, data: res.data[0] })))
}

export async function renameSopPosition(
  id: string,
  name: string,
): Promise<SopWriteResult<SopPosition>> {
  return write('保存失败', () => fetchHrApi<Envelope<SopPosition>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}`,
    { method: 'PUT', body: JSON.stringify({ name }), errorMessage: '保存失败' },
  ))
}

export async function deleteSopPosition(id: string): Promise<SopWriteResult<null>> {
  return write('删除失败', () => fetchHrApi<Envelope<null>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}`,
    { method: 'DELETE', errorMessage: '删除失败' },
  ))
}

/** 给岗位添加 SOP 目录里已有的文件。subject 留空归入「手工添加」 */
export async function addSopPositionItems(input: {
  positionId: string
  sopDocumentIds: string[]
  subject?: string
}): Promise<SopWriteResult<SopPositionDetail>> {
  const { positionId, ...payload } = input
  return write('添加失败', () => fetchHrApi<Envelope<SopPositionDetail> & { meta?: { added?: number } }>(
    `/hr/sop-catalog/directory/${encodeURIComponent(positionId)}/items`,
    {
      method: 'POST',
      body: JSON.stringify({
        sop_document_ids: payload.sopDocumentIds,
        subject: payload.subject?.trim() || null,
      }),
      errorMessage: '添加失败',
    },
  ))
}

/** 只解除岗位与文件的关联，SOP 主数据不受影响 */
export async function removeSopPositionItem(
  positionId: string,
  itemId: string,
): Promise<SopWriteResult<null>> {
  return write('移除失败', () => fetchHrApi<Envelope<null>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(positionId)}/items/${encodeURIComponent(itemId)}`,
    { method: 'DELETE', errorMessage: '移除失败' },
  ))
}

// ─── SOP 目录（主数据） ───

export async function fetchSopDocuments(
  params: SopDocumentListParams,
): Promise<PagedEnvelope<SopDocument>> {
  return fetchHrApi(`/hr/sop-catalog/documents${buildQueryString(params)}`, {
    errorMessage: '获取 SOP 目录失败',
  })
}

// ─── 上传导入 ───

export async function importSopDirectory(input: {
  department: string
  files: File[]
  markSuperseded: boolean
}): Promise<SopWriteResult<SopImportResult>> {
  const fd = new FormData()
  fd.append('department', input.department)
  fd.append('mark_superseded', String(input.markSuperseded))
  for (const file of input.files) fd.append('files', file, file.name)
  return write('导入失败', () => fetchHrApi<Envelope<SopImportResult>>('/hr/sop-catalog/import', {
    method: 'POST',
    body: fd,
    errorMessage: '导入失败',
  }))
}

// ─── 过时文件库 ───

export async function fetchSopObsolete(
  params: SopObsoleteListParams,
): Promise<PagedEnvelope<SopObsoleteDocument>> {
  return fetchHrApi(`/hr/sop-catalog/obsolete${buildQueryString(params)}`, {
    errorMessage: '获取过时文件库失败',
  })
}

/** 手工登记过时编号：登记的同时从 SOP 目录和所有岗位上剔除 */
export async function addSopObsolete(
  numbers: string[],
  reason?: string,
): Promise<SopWriteResult<SopObsoleteAddResult>> {
  return write('登记失败', () => fetchHrApi<Envelope<SopObsoleteAddResult>>('/hr/sop-catalog/obsolete', {
    method: 'POST',
    body: JSON.stringify({ numbers, reason: reason || null }),
    errorMessage: '登记失败',
  }))
}

/** 移出过时库 = 撤销剔除：主数据和当初因过时剔除的岗位关联原样恢复 */
export async function removeSopObsolete(
  ids: string[],
): Promise<SopWriteResult<SopObsoleteRemoveResult>> {
  return write('移出失败', () => fetchHrApi<Envelope<SopObsoleteRemoveResult>>(
    '/hr/sop-catalog/obsolete/remove',
    { method: 'POST', body: JSON.stringify({ ids }), errorMessage: '移出失败' },
  ))
}
