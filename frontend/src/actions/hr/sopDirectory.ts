'use server'

// SOP 目录（重制）：文件板块 / 岗位目录 / SOP 目录 / 过时文件库 / 上传导入。
// 读接口拿不到就抛错（页面按「加载失败」处理）；写接口一律结构化返回——
// 'use server' 里 throw 出来的错误在线上构建会被脱敏成英文 digest，后端给的中文原因
// （重名、越权、数据范围）到不了用户眼前。
//
// 两层结构：板块（/sections）= QA 文件目录的收纳单位，上传自动建；岗位（/directory）=
// 检验员这类真岗位，勾选若干板块，文件清单 = 板块并集。

import type {
  SopObsoleteAddResult,
  SopObsoleteRemoveResult,
  SopPosition,
  SopPositionCatalog,
  SopPositionCatalogItem,
  SopPositionDetail,
  SopSection,
  SopSectionDetail,
  SopWriteResult,
} from '@/types/hr/sopDirectory'
import { fetchHrApi, fetchHrDownload, writeOp } from './_helpers'

interface Envelope<T> {
  code: number
  message: string
  data: T
}

export async function createSopSection(input: {
  department: string
  name: string
}): Promise<SopWriteResult<SopSection>> {
  return writeOp('新增板块失败', () => fetchHrApi<Envelope<SopSection[]>>('/hr/sop-catalog/sections', {
    method: 'POST',
    body: JSON.stringify(input),
    errorMessage: '新增板块失败',
  }).then((res) => ({ code: res.code, message: res.message, data: res.data[0] })))
}

export async function renameSopSection(
  id: string,
  name: string,
): Promise<SopWriteResult<SopSection>> {
  return writeOp('保存失败', () => fetchHrApi<Envelope<SopSection>>(
    `/hr/sop-catalog/sections/${encodeURIComponent(id)}`,
    { method: 'PUT', body: JSON.stringify({ name }), errorMessage: '保存失败' },
  ))
}

export async function deleteSopSection(id: string): Promise<SopWriteResult<null>> {
  return writeOp('删除失败', () => fetchHrApi<Envelope<null>>(
    `/hr/sop-catalog/sections/${encodeURIComponent(id)}`,
    { method: 'DELETE', errorMessage: '删除失败' },
  ))
}

/** 给板块添加 SOP 目录里已有的文件。subject 留空归入「手工添加」 */
export async function addSopSectionItems(input: {
  sectionId: string
  sopDocumentIds: string[]
  subject?: string
}): Promise<SopWriteResult<SopSectionDetail>> {
  const { sectionId, ...payload } = input
  return writeOp('添加失败', () => fetchHrApi<Envelope<SopSectionDetail> & { meta?: { added?: number } }>(
    `/hr/sop-catalog/sections/${encodeURIComponent(sectionId)}/items`,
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

/** 只解除板块与文件的关联，SOP 主数据不受影响 */
export async function removeSopSectionItem(
  sectionId: string,
  itemId: string,
): Promise<SopWriteResult<null>> {
  return writeOp('移除失败', () => fetchHrApi<Envelope<null>>(
    `/hr/sop-catalog/sections/${encodeURIComponent(sectionId)}/items/${encodeURIComponent(itemId)}`,
    { method: 'DELETE', errorMessage: '移除失败' },
  ))
}

export async function createSopPosition(input: {
  department: string
  name: string
}): Promise<SopWriteResult<SopPosition>> {
  return writeOp('新增岗位失败', () => fetchHrApi<Envelope<SopPosition[]>>('/hr/sop-catalog/directory', {
    method: 'POST',
    body: JSON.stringify(input),
    errorMessage: '新增岗位失败',
  }).then((res) => ({ code: res.code, message: res.message, data: res.data[0] })))
}

export async function renameSopPosition(
  id: string,
  name: string,
): Promise<SopWriteResult<SopPosition>> {
  return writeOp('保存失败', () => fetchHrApi<Envelope<SopPosition>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}`,
    { method: 'PUT', body: JSON.stringify({ name }), errorMessage: '保存失败' },
  ))
}

export async function deleteSopPosition(id: string): Promise<SopWriteResult<null>> {
  return writeOp('删除失败', () => fetchHrApi<Envelope<null>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}`,
    { method: 'DELETE', errorMessage: '删除失败' },
  ))
}

/** 整体保存岗位勾选的板块；岗位的文件清单 = 所挂板块文件的并集 */
export async function setSopPositionSections(
  id: string,
  sectionIds: string[],
): Promise<SopWriteResult<SopPositionDetail>> {
  return writeOp('保存失败', () => fetchHrApi<Envelope<SopPositionDetail>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}/sections`,
    {
      method: 'PUT',
      body: JSON.stringify({ section_ids: sectionIds }),
      errorMessage: '保存失败',
    },
  ))
}

// ─── 岗位目录清单 ───

/** 整体保存岗位目录清单：培训类别 + 明细（全量替换）。明细的顺序就是传入顺序 */
export async function saveSopPositionCatalog(
  id: string,
  input: {
    training_category: string | null
    items: SopPositionCatalogItem[]
  },
): Promise<SopWriteResult<SopPositionCatalog>> {
  return writeOp('保存失败', () => fetchHrApi<Envelope<SopPositionCatalog>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}/catalog-list`,
    { method: 'PUT', body: JSON.stringify(input), errorMessage: '保存失败' },
  ))
}

/** 导出一个岗位的「员工培训目录清单」（Word）：保存过用保存的明细，没保存过按板块并集现算 */
export async function exportSopPositionCatalog(
  id: string,
): Promise<{ base64: string; filename: string | null }> {
  return fetchHrDownload(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}/catalog-list/export`,
    { errorMessage: '导出失败' },
  )
}

/** 批量导出：按岗位列表的筛选口径每个岗位一份目录清单，打包 zip；没有明细的岗位不进压缩包 */
export async function exportSopPositionCatalogBatch(input: {
  department?: string
  keyword?: string
}): Promise<{ base64: string; filename: string | null }> {
  const search = new URLSearchParams()
  if (input.department) search.append('department', input.department)
  if (input.keyword) search.append('keyword', input.keyword)
  const query = search.toString()
  return fetchHrDownload(
    `/hr/sop-catalog/directory/catalog-list/batch-export${query ? `?${query}` : ''}`,
    { errorMessage: '导出失败' },
  )
}

// ─── 上传导入 ───

export async function addSopObsolete(
  numbers: string[],
  reason?: string,
): Promise<SopWriteResult<SopObsoleteAddResult>> {
  return writeOp('登记失败', () => fetchHrApi<Envelope<SopObsoleteAddResult>>('/hr/sop-catalog/obsolete', {
    method: 'POST',
    body: JSON.stringify({ numbers, reason: reason || null }),
    errorMessage: '登记失败',
  }))
}

/** 移出过时库 = 撤销剔除：主数据和当初因过时剔除的板块文件关联原样恢复 */
export async function removeSopObsolete(
  ids: string[],
): Promise<SopWriteResult<SopObsoleteRemoveResult>> {
  return writeOp('移出失败', () => fetchHrApi<Envelope<SopObsoleteRemoveResult>>(
    '/hr/sop-catalog/obsolete/remove',
    { method: 'POST', body: JSON.stringify({ ids }), errorMessage: '移出失败' },
  ))
}
