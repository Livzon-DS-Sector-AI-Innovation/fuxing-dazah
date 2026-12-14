import type { SopImportResult } from '@/types/hr/sopDirectory'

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
