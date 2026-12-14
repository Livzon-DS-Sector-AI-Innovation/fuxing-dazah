'use server'

// SOP 目录（重制）：文件板块 / 岗位目录 / SOP 目录 / 过时文件库 / 上传导入。
// 读接口拿不到就抛错（页面按「加载失败」处理）；写接口一律结构化返回——
// 'use server' 里 throw 出来的错误在线上构建会被脱敏成英文 digest，后端给的中文原因
// （重名、越权、数据范围）到不了用户眼前。
//
// 两层结构：板块（/sections）= QA 文件目录的收纳单位，上传自动建；岗位（/directory）=
// 检验员这类真岗位，勾选若干板块，文件清单 = 板块并集。

import type {
  SopImportResult,
  SopObsoleteAddResult,
  SopObsoleteRemoveResult,
  SopPosition,
  SopPositionDetail,
  SopSection,
  SopSectionDetail,
  SopWriteResult,
} from '@/types/hr/sopDirectory'
import { fetchHrApi } from './_helpers'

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

export async function createSopSection(input: {
  department: string
  name: string
}): Promise<SopWriteResult<SopSection>> {
  return write('新增板块失败', () => fetchHrApi<Envelope<SopSection[]>>('/hr/sop-catalog/sections', {
    method: 'POST',
    body: JSON.stringify(input),
    errorMessage: '新增板块失败',
  }).then((res) => ({ message: res.message, data: res.data[0] })))
}

export async function renameSopSection(
  id: string,
  name: string,
): Promise<SopWriteResult<SopSection>> {
  return write('保存失败', () => fetchHrApi<Envelope<SopSection>>(
    `/hr/sop-catalog/sections/${encodeURIComponent(id)}`,
    { method: 'PUT', body: JSON.stringify({ name }), errorMessage: '保存失败' },
  ))
}

export async function deleteSopSection(id: string): Promise<SopWriteResult<null>> {
  return write('删除失败', () => fetchHrApi<Envelope<null>>(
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
  return write('添加失败', () => fetchHrApi<Envelope<SopSectionDetail> & { meta?: { added?: number } }>(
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
  return write('移除失败', () => fetchHrApi<Envelope<null>>(
    `/hr/sop-catalog/sections/${encodeURIComponent(sectionId)}/items/${encodeURIComponent(itemId)}`,
    { method: 'DELETE', errorMessage: '移除失败' },
  ))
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

/** 整体保存岗位勾选的板块；岗位的文件清单 = 所挂板块文件的并集 */
export async function setSopPositionSections(
  id: string,
  sectionIds: string[],
): Promise<SopWriteResult<SopPositionDetail>> {
  return write('保存失败', () => fetchHrApi<Envelope<SopPositionDetail>>(
    `/hr/sop-catalog/directory/${encodeURIComponent(id)}/sections`,
    {
      method: 'PUT',
      body: JSON.stringify({ section_ids: sectionIds }),
      errorMessage: '保存失败',
    },
  ))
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

/** 移出过时库 = 撤销剔除：主数据和当初因过时剔除的板块文件关联原样恢复 */
export async function removeSopObsolete(
  ids: string[],
): Promise<SopWriteResult<SopObsoleteRemoveResult>> {
  return write('移出失败', () => fetchHrApi<Envelope<SopObsoleteRemoveResult>>(
    '/hr/sop-catalog/obsolete/remove',
    { method: 'POST', body: JSON.stringify({ ids }), errorMessage: '移出失败' },
  ))
}
