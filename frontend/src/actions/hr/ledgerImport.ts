'use server'

// 台账 Excel 导入（两步预检式）：模板下载 / 预检 / 落库。
// 注意：本文件只 export 函数，类型一律放 types/hr（turbopack 'use server'
// 文件导出类型会被登记进 ACTIONS_MANIFEST，client 引用即整链静默崩溃）。
// 预检与落库要上传文件，已迁到 lib/api/hr/ledgerImport.ts（浏览器直连）；这里只剩模板下载。

import type { LedgerImportLedger } from '@/types/hr'
import { fetchHrDownload } from './_helpers'

const LEDGER_LABELS: Record<LedgerImportLedger, string> = {
  onboarding: '入职台账',
  departure: '离职台账',
  training: '培训台账',
  incident: '工伤纠纷台账',
}

/** 下载固定列头的导入模板（含一行灰色示例） */
export async function downloadLedgerTemplate(ledger: LedgerImportLedger): Promise<{ base64: string; filename: string }> {
  const { base64, filename } = await fetchHrDownload(`/hr/ledger-import/${ledger}/template`, {
    errorMessage: '下载模板失败',
  })
  return { base64, filename: filename || `${LEDGER_LABELS[ledger]}导入模板.xlsx` }
}
