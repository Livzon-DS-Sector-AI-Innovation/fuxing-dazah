'use client'

import { apiFetchPaginated, apiGet, apiPost, apiPut } from '@/lib/http-client'
import type {
  CoaConclusionChoice,
  CoaMatrix,
  CoaMethodItems,
  CoaMethodValuesInput,
  CoaMethodValuesResult,
  CoaMigrateReportsResult,
  CoaMigrateSources,
  CoaProduct,
  CoaProductField,
  CoaRenderRecord,
  CoaReport,
  CoaReportImportPreview,
  CoaReportInput,
  CoaReportLog,
  CoaScanVerifyResult,
  CoaReportSearchResult,
  CoaRenderCheck,
  CoaSerialStatus,
  CoaSpecDocument,
  CoaSpecMethodProposal,
  CoaSpecMethods,
  CoaSpecMethodsSave,
  CoaStandard,
  CoaStandardImportPreview,
  CoaTemplateAnnotateResult,
  CoaTemplateBindingInput,
  CoaTemplateState,
  CoaVerifyResult,
  QaPage,
} from '@/types/qa'
import { printPath, renderCheckPath, renderDownloadPath } from './coaRenderPaths'

// 浏览器优先走 Next rewrite；服务端调用使用显式后端地址（与 apr 同口径）。
const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const COA_BASE = `${API_BASE}/api/v1/qa/coa`

/** 校验报告单次请求的上限：一批最多 3 份排队识别（每份约 20~40 秒），再留网络余量。 */
export const SCAN_REQUEST_TIMEOUT_MS = 240_000

function qs(
  params: Record<string, string | number | boolean | string[] | undefined | null>
): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return
    if (Array.isArray(value)) {
      value.forEach((v) => search.append(key, v))
      return
    }
    search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

export async function fetchCoaProducts(activeOnly = false): Promise<CoaProduct[]> {
  return apiGet<CoaProduct[]>(`${COA_BASE}/products${qs({ active_only: activeOnly })}`)
}

export async function fetchCoaProductFields(productId: string): Promise<CoaProductField[]> {
  return apiGet<CoaProductField[]>(`${COA_BASE}/products/${productId}/fields`)
}

export async function fetchCoaStandards(
  productId?: string,
  activeOnly = false
): Promise<CoaStandard[]> {
  return apiGet<CoaStandard[]>(
    `${COA_BASE}/standards${qs({ product_id: productId, active_only: activeOnly })}`
  )
}

export async function fetchCoaStandardDetail(standardId: string): Promise<CoaStandard> {
  return apiGet<CoaStandard>(`${COA_BASE}/standards/${standardId}`)
}

/** 更新版本迁入：把新版本接替的旧版本里未出报的登记移过来（旧记录作废）。
 *  字段对应由前端配好传入；对不上的格不迁。 */
export async function migrateCoaReports(
  standardId: string,
  sources: CoaMigrateSources
): Promise<CoaMigrateReportsResult> {
  return apiPost<CoaMigrateReportsResult>(
    `${COA_BASE}/standards/${standardId}/migrate-reports`,
    sources
  )
}

/** 可选的质量标准台账（启用且已设当前版本），供客户标准手工指定。 */
export async function fetchCoaSpecDocuments(): Promise<CoaSpecDocument[]> {
  return apiGet<CoaSpecDocument[]>(`${COA_BASE}/spec-documents`)
}

/** 客户标准各项目已保存的检验方法 SOP 号，以及依据的质量标准现状（读取不调模型）。 */
export async function fetchCoaStandardSpecMethods(standardId: string): Promise<CoaSpecMethods> {
  return apiGet<CoaSpecMethods>(`${COA_BASE}/standards/${standardId}/spec-methods`)
}

/** 对齐要等模型（先按项目名对，对不上的交给模型），后端限时 90 秒，客户端放宽到 2 分钟。 */
const SPEC_ALIGN_TIMEOUT_MS = 120_000

/** 按质量标准给各项目找检验方法：只出提案，不落库，人工确认后另存。 */
export async function alignCoaStandardSpecMethods(
  standardId: string,
): Promise<CoaSpecMethodProposal> {
  return apiPost<CoaSpecMethodProposal>(
    `${COA_BASE}/standards/${standardId}/spec-methods/align`,
    undefined,
    { signal: AbortSignal.timeout(SPEC_ALIGN_TIMEOUT_MS) },
  )
}

/** 保存各项目的检验方法 SOP 号（对齐结果经人工确认，或手工填写）。 */
export async function saveCoaStandardSpecMethods(
  standardId: string,
  payload: CoaSpecMethodsSave,
): Promise<CoaSpecMethods> {
  return apiPut<CoaSpecMethods>(`${COA_BASE}/standards/${standardId}/spec-methods`, payload)
}

export async function fetchCoaReportDetail(reportId: string): Promise<CoaReport> {
  return apiGet<CoaReport>(`${COA_BASE}/reports/${reportId}`)
}

export async function fetchCoaMatrix(
  productId: string,
  standardIds?: string[]
): Promise<CoaMatrix> {
  return apiGet<CoaMatrix>(
    `${COA_BASE}/reports/matrix${qs({ product_id: productId, standard_id: standardIds })}`
  )
}

/** 按批号 / 流水号跨产品、跨模板检索出具记录；批号命中该批次全部模板，流水号唯一。 */
export async function searchCoaReports(
  keyword: string,
  limit?: number
): Promise<CoaReportSearchResult> {
  return apiGet<CoaReportSearchResult>(`${COA_BASE}/reports/search${qs({ q: keyword, limit })}`)
}

/** 按批号定位要填的项目（跨模板合并）与结果会写进哪些登记记录；给了检验方法就只认挂它的。 */
export async function fetchCoaMethodItems(
  batchNo: string,
  method?: string
): Promise<CoaMethodItems> {
  return apiGet<CoaMethodItems>(
    `${COA_BASE}/reports/method-items${qs({ q: batchNo, method })}`
  )
}

/** 检验员提交一批结果：写进该批次所有含这些项目的登记记录（给了检验方法就只认挂它的）。 */
export async function submitCoaMethodValues(
  input: CoaMethodValuesInput
): Promise<CoaMethodValuesResult> {
  return apiPost<CoaMethodValuesResult>(`${COA_BASE}/reports/method-values`, input)
}

/** 手工登记一份 COA。移动端直连后端（网关不放行 Server Action）；桌面端仍走 actions/qa。 */
export async function createCoaReport(input: CoaReportInput): Promise<CoaReport> {
  return apiPost<CoaReport>(`${COA_BASE}/reports`, input)
}

/** docx → 客户标准草稿预览（不落库）。客户端直传 FormData（Server Action 有 1MB 限制）。 */
export async function importCoaStandardPreview(file: File): Promise<CoaStandardImportPreview> {
  const formData = new FormData()
  formData.append('file', file)
  const res = await fetch(`${COA_BASE}/standards/import-preview`, {
    method: 'POST',
    body: formData,
    credentials: 'include',
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ message: `解析失败: ${res.status}` }))
    throw new Error(err.message || `解析失败: ${res.status}`)
  }
  const json = await res.json()
  return json.data ?? json
}

// ─────────────────────── 模板标注与回填 ───────────────────────

/** 文件类请求（FormData / 二进制）不走 http-client：取后端 {message, detail}，带上状态码。 */
async function throwResponseError(res: Response, fallback: string): Promise<never> {
  const body = await res.json().catch(() => null)
  const message = body?.message
  const fallbackMessage = typeof message === 'string' && message ? message : `${fallback}: ${res.status}`
  throw Object.assign(new Error(fallbackMessage), { status: res.status, detail: body?.detail ?? null })
}

/** 模板状态 + 网格 + 已确认的标注（没确认过时 binding 为 null；没上传模板时没有 grid）。 */
export async function fetchCoaTemplate(standardId: string): Promise<CoaTemplateState> {
  return apiGet<CoaTemplateState>(`${COA_BASE}/standards/${standardId}/template`)
}

/** AI 标注：返回给人工核对的提案（不落库）。模型调用通常要半分钟到一分钟。 */
export async function annotateCoaTemplate(standardId: string): Promise<CoaTemplateAnnotateResult> {
  return apiPost<CoaTemplateAnnotateResult>(
    `${COA_BASE}/standards/${standardId}/template/annotate`
  )
}

/** 上传/替换模板 docx；换了文件原标注作废。客户端直传 FormData（Server Action 有 1MB 限制）。 */
export async function uploadCoaTemplate(standardId: string, file: File): Promise<CoaTemplateState> {
  const formData = new FormData()
  formData.append('file', file)
  const res = await fetch(`${COA_BASE}/standards/${standardId}/template`, {
    method: 'PUT',
    body: formData,
    credentials: 'include',
  })
  if (!res.ok) await throwResponseError(res, '模板上传失败')
  const json = await res.json()
  return json.data ?? json
}

/** 保存人工确认后的标注（后端会对着模板重新校验一遍）。 */
export async function saveCoaTemplateBinding(
  standardId: string,
  payload: CoaTemplateBindingInput
): Promise<CoaTemplateState> {
  return apiPut<CoaTemplateState>(`${COA_BASE}/standards/${standardId}/template/binding`, payload)
}

/** 下载模板原件（上传时的那份 docx）。 */
export async function downloadCoaTemplateFile(standardId: string): Promise<Blob> {
  const res = await fetch(`${COA_BASE}/standards/${standardId}/template/file`, {
    method: 'GET',
    credentials: 'include',
  })
  if (!res.ok) await throwResponseError(res, '下载模板原件失败')
  return res.blob()
}

/** 当前流水号：全产品共用的当日进度（今天已用到的号、下一份将拿到的号）。 */
export async function fetchCoaSerialStatus(): Promise<CoaSerialStatus> {
  return apiGet<CoaSerialStatus>(`${COA_BASE}/serial/current`)
}

/** 手动设置当前流水号：只能设今天的号、且不低于今天已用到的号，由服务端校验。 */
export async function setCoaSerialCurrent(serialNo: string): Promise<CoaSerialStatus> {
  return apiPut<CoaSerialStatus>(`${COA_BASE}/serial/current`, { serial_no: serialNo })
}

/** 生成流水号：系统按「当天日期 + 全产品当日序号」编号并写回记录，是出具前独立的一步。
 *  reissue 是重开：已有流水号也换新号。没有号时原样返回记录上现有的（不重开）。 */
export async function generateCoaSerial(reportId: string, reissue = false): Promise<{ serial_no: string }> {
  return apiPost<{ serial_no: string }>(
    `${COA_BASE}/reports/${reportId}/serial${qs({ reissue: reissue || undefined })}`
  )
}

/** 生成 COA 的预检：缺项、旧值泄漏（拦截）与警告（缺英文、未标注到模板的项目）。
 *  没有流水号的记录在这里就会被拦（serial_no 为空）：先调 generateCoaSerial。 */
export async function checkCoaRender(
  reportId: string,
  conclusion?: CoaConclusionChoice | null
): Promise<CoaRenderCheck> {
  return apiPost<CoaRenderCheck>(`${COA_BASE}${renderCheckPath(reportId, conclusion)}`)
}

/** 生成并取回 COA docx；预检没过时抛 422（error.detail 是预检清单）。用的是记录上现有的流水号。
 *  conclusion 不传时后端按登记结果自动判定结论（判不符合只能出「不符合」）。 */
export async function downloadCoaRender(
  reportId: string,
  conclusion?: CoaConclusionChoice | null
): Promise<Blob> {
  const res = await fetch(`${COA_BASE}${renderDownloadPath(reportId, conclusion)}`, {
    method: 'POST',
    credentials: 'include',
  })
  if (!res.ok) await throwResponseError(res, '生成 COA 失败')
  return res.blob()
}

/** 快速打印的地址：在新标签页里直接打开（导航请求自带登录 cookie），由浏览器 PDF 阅读器显示和打印。 */
export function coaPrintUrl(reportId: string, conclusion?: CoaConclusionChoice | null): string {
  return `${COA_BASE}${printPath(reportId, conclusion)}`
}

/** 一份登记的修改记录（登记/编辑/作废，新的在前）：出具登记页记录「历史」用；出具与重开看生成留档。 */
export async function fetchCoaReportLogs(reportId: string): Promise<CoaReportLog[]> {
  return apiGet<CoaReportLog[]>(`${COA_BASE}/reports/${reportId}/logs`)
}

// ─────────────────────── 生成留档与验证 ───────────────────────

/** 生成留档列表（新的在前）。 */
export async function fetchCoaRenders(params: {
  product_id?: string | null
  report_id?: string | null
  batch_no?: string
  page?: number
  page_size?: number
} = {}): Promise<QaPage<CoaRenderRecord>> {
  // qs() 的返回值自带开头的 ?，这里不能再拼一个（renders??report_id=… 会让第一个筛选参数被后端当成
  // 「?report_id」而忽略，等于没筛）
  const result = await apiFetchPaginated<CoaRenderRecord>(`${COA_BASE}/renders${qs(params)}`)
  return { items: result.items, total: result.total, page: result.page, page_size: result.page_size }
}

/** 下载留档的系统原件。 */
export async function downloadCoaRenderFile(recordId: string): Promise<Blob> {
  const res = await fetch(`${COA_BASE}/renders/${recordId}/file`, {
    method: 'GET',
    credentials: 'include',
  })
  if (!res.ok) await throwResponseError(res, '下载系统原件失败')
  return res.blob()
}

/** COA 验证：上传一份 docx，比对系统留档。指定 reportId 时只跟这份报告的留档比。 */
export async function verifyCoaRender(file: File, reportId?: string | null): Promise<CoaVerifyResult> {
  const formData = new FormData()
  formData.append('file', file)
  if (reportId) formData.append('report_id', reportId)
  const res = await fetch(`${COA_BASE}/renders/verify`, {
    method: 'POST',
    body: formData,
    credentials: 'include',
  })
  if (!res.ok) await throwResponseError(res, '验证失败')
  const json = await res.json()
  return json.data ?? json
}
/** 校验报告：上传盖章签字后的 COA 扫描件 PDF，对照客户标准校验（不落库）。
 *  指定 standardId 时只允许传一份文件。每份要跑 OCR、提取和多模态看图，约 20~40 秒，
 *  调用方按批提交；关掉弹窗时外部 abort，单次请求另有超时上限。 */
export async function verifyCoaScans(
  files: File[],
  standardId?: string | null,
  signal?: AbortSignal | null
): Promise<CoaScanVerifyResult[]> {
  const formData = new FormData()
  for (const file of files) formData.append('files', file)
  if (standardId) formData.append('standard_id', standardId)
  const deadline = AbortSignal.timeout(SCAN_REQUEST_TIMEOUT_MS)
  const res = await fetch(`${COA_BASE}/scans/verify`, {
    method: 'POST',
    body: formData,
    credentials: 'include',
    signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
  })
  if (!res.ok) await throwResponseError(res, '校验失败')
  const json = await res.json()
  return json.data ?? json
}

export async function importCoaReportPreview(
  file: File,
  standardId?: string | null
): Promise<CoaReportImportPreview> {
  const formData = new FormData()
  formData.append('file', file)
  const res = await fetch(
    `${COA_BASE}/reports/import-preview${qs({ standard_id: standardId })}`,
    { method: 'POST', body: formData, credentials: 'include' }
  )
  if (!res.ok) {
    const err = await res.json().catch(() => ({ message: `解析失败: ${res.status}` }))
    throw new Error(err.message || `解析失败: ${res.status}`)
  }
  const json = await res.json()
  return json.data ?? json
}
