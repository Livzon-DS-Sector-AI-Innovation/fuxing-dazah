'use client'

// 台账 Excel 导入：文件上传类请求（浏览器直连后端）；模板下载见 actions/hr/ledgerImport.ts。

import { fetchHrUpload } from './_http'
import type { LedgerImportLedger, LedgerImportPrecheck, LedgerImportResult } from '@/types/hr'

/** 上传文件预检：解析 + 查重，返回统计与明细（不写库） */
export async function precheckLedgerImport(
  ledger: LedgerImportLedger,
  file: File
): Promise<{ data: LedgerImportPrecheck }> {
  const form = new FormData()
  form.append('file', file)
  return fetchHrUpload(`/hr/ledger-import/${ledger}/precheck`, form, '文件解析失败')
}

/** 确认后落库：duplicateMode=overwrite 覆盖重复 / skip 跳过重复 */
export async function commitLedgerImport(
  ledger: LedgerImportLedger,
  file: File,
  duplicateMode: 'overwrite' | 'skip'
): Promise<{ data: LedgerImportResult; message: string }> {
  const form = new FormData()
  form.append('file', file)
  form.append('duplicate_mode', duplicateMode)
  return fetchHrUpload(`/hr/ledger-import/${ledger}/commit`, form, '导入失败')
}
