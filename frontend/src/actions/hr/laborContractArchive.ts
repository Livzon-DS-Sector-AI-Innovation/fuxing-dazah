'use server'

import { fetchHrApi, fetchHrDownload } from './_helpers'
import type {
  ContractAccessLog,
  ContractArchiveVersion,
  ContractImportCommitResult,
  ContractImportCommitRow,
  ContractImportFile,
  ContractImportOption,
  ContractImportSequenceInput,
  ContractImportSequenceResult,
  DepartureContractFilterOptions,
  DepartureContractListParams,
  DepartureContractProcedureInput,
  DepartureContractView,
  EmployeeContractsView,
  LaborContract,
} from '@/types/hr'

interface PagedEnvelope<T> {
  data: T[]
  meta: { total: number; page: number; page_size: number }
}

interface ArchiveMutation {
  data: { contract: LaborContract; versions: ContractArchiveVersion[] }
  message: string
}

/** 员工历次合同（员工档案「合同」页签） */
export async function fetchEmployeeContracts(employeeNumber: string): Promise<{ data: EmployeeContractsView }> {
  return fetchHrApi(`/hr/labor-contracts/by-employee/${encodeURIComponent(employeeNumber)}`, {
    errorMessage: '获取员工合同失败',
  })
}

// ─── 扫描件归档记录 / 上传 / 原件调阅 ───

export async function fetchContractArchiveVersions(contractId: string): Promise<{ data: ContractArchiveVersion[] }> {
  return fetchHrApi(`/hr/labor-contracts/${contractId}/archive/versions`, {
    errorMessage: '获取扫描件归档记录失败',
  })
}

/** 上传合同扫描件（已有扫描件则替换为当前，原来的留作历史归档）。替换时 reason 必填（后端 422 拦截） */
export async function uploadContractArchive(
  contractId: string,
  file: File,
  remark?: string,
  reason?: string
): Promise<ArchiveMutation> {
  const fd = new FormData()
  fd.append('file', file)
  if (remark?.trim()) fd.append('remark', remark.trim())
  if (reason?.trim()) fd.append('reason', reason.trim())
  return fetchHrApi(`/hr/labor-contracts/${contractId}/archive`, {
    method: 'POST',
    body: fd,
    errorMessage: '上传扫描件失败',
  })
}

/** 删除一次归档（软删；删的是当前这次时，最近一次历史归档顶替） */
export async function deleteContractArchiveVersion(
  contractId: string,
  versionId: string
): Promise<ArchiveMutation> {
  return fetchHrApi(`/hr/labor-contracts/${contractId}/archive/${versionId}`, {
    method: 'DELETE',
    errorMessage: '删除扫描件归档记录失败',
  })
}

/** 合同扫描件原件下载（base64，调阅留痕） */
export async function downloadContractArchiveFile(
  contractId: string,
  versionId: string
): Promise<{ base64: string; filename: string | null }> {
  return fetchHrDownload(
    `/hr/labor-contracts/${contractId}/archive/${versionId}/file?download=true`,
    { errorMessage: '下载扫描件失败' }
  )
}

/** 合同扫描件原件预览（base64，调阅留痕） */
export async function previewContractArchiveFile(
  contractId: string,
  versionId: string
): Promise<{ base64: string; filename: string | null }> {
  return fetchHrDownload(`/hr/labor-contracts/${contractId}/archive/${versionId}/file`, {
    errorMessage: '获取扫描件原件失败',
  })
}

/** 合同扫描件调阅/下载记录 */
export async function fetchContractAccessLogs(
  contractId: string,
  params?: { page?: number; page_size?: number }
): Promise<PagedEnvelope<ContractAccessLog>> {
  const qs = new URLSearchParams()
  qs.set('page', String(params?.page ?? 1))
  qs.set('page_size', String(params?.page_size ?? 20))
  return fetchHrApi(`/hr/labor-contracts/${contractId}/access-logs?${qs.toString()}`, {
    errorMessage: '获取调阅记录失败',
  })
}

// ─── 存量合同批量导入（逐份上传 PDF → 识别对人 → 核对 → 推算签订次数 → 导入）───

/** 核对页补选员工（按姓名 / 工号搜在职员工） */
export async function fetchContractImportOptions(keyword: string): Promise<{ data: ContractImportOption[] }> {
  return fetchHrApi(
    `/hr/labor-contracts/batch-import/options?keyword=${encodeURIComponent(keyword)}`,
    { errorMessage: '搜索员工失败' }
  )
}

/** 上传一份合同扫描件（PDF）：服务端校验入暂存，当场识别封面姓名 / 身份证号与合同期限并对人 */
export async function uploadContractScan(file: File): Promise<{ data: ContractImportFile }> {
  const fd = new FormData()
  fd.append('file', file)
  return fetchHrApi('/hr/labor-contracts/batch-import/files', {
    method: 'POST',
    body: fd,
    errorMessage: '上传扫描件失败',
  })
}

/** 暂存扫描件某一页的整页图（base64 JPEG，核对页预览用） */
export async function fetchContractScanPage(
  storageKey: string,
  page: number,
  dpi = 110
): Promise<{ base64: string }> {
  const qs = new URLSearchParams({ storage_key: storageKey, page: String(page), dpi: String(dpi) })
  return fetchHrDownload(`/hr/labor-contracts/batch-import/page?${qs.toString()}`, {
    errorMessage: '获取扫描件预览失败',
  })
}

/** 暂存扫描件某一块区域的放大图（识别时读的是哪一块就放大哪一块；base64 JPEG） */
export async function fetchContractScanCrop(
  storageKey: string,
  page: number,
  rect: [number, number, number, number]
): Promise<{ base64: string }> {
  const qs = new URLSearchParams({ storage_key: storageKey, page: String(page), rect: rect.join(',') })
  return fetchHrDownload(`/hr/labor-contracts/batch-import/crop?${qs.toString()}`, {
    errorMessage: '获取扫描件放大图失败',
  })
}

/** 识别没做成的文件重新识别 */
export async function recognizeContractScans(
  rows: { key: string; storage_key: string; filename: string }[]
): Promise<{ data: ContractImportFile[] }> {
  return fetchHrApi('/hr/labor-contracts/batch-import/recognize', {
    method: 'POST',
    body: JSON.stringify({ rows }),
    errorMessage: '重新识别失败',
  })
}

/** 核对页里移除的文件：从暂存区删掉 */
export async function discardContractScans(storageKeys: string[]): Promise<{ data: { removed: number } }> {
  return fetchHrApi('/hr/labor-contracts/batch-import/files/discard', {
    method: 'POST',
    body: JSON.stringify({ storage_keys: storageKeys }),
    errorMessage: '移除暂存文件失败',
  })
}

/** 推算签订次数（这位员工已有的合同 + 这一批排成时间线） */
export async function sequenceContractImport(
  rows: ContractImportSequenceInput[]
): Promise<{ data: ContractImportSequenceResult[] }> {
  return fetchHrApi('/hr/labor-contracts/batch-import/sequence', {
    method: 'POST',
    body: JSON.stringify({ rows }),
    errorMessage: '推算签订次数失败',
  })
}

/** 批量导入提交（按核对页确认的行建合同并挂扫描件） */
export async function commitContractImport(
  rows: ContractImportCommitRow[]
): Promise<{ data: ContractImportCommitResult }> {
  return fetchHrApi('/hr/labor-contracts/batch-import/commit', {
    method: 'POST',
    body: JSON.stringify({ rows }),
    errorMessage: '导入失败',
  })
}

// ─── 离职合同台账 ───

export async function fetchDepartureContracts(
  params: DepartureContractListParams
): Promise<PagedEnvelope<DepartureContractView>> {
  const qs = new URLSearchParams()
  if (params.department) qs.set('department', params.department)
  if (params.date_from) qs.set('date_from', params.date_from)
  if (params.date_to) qs.set('date_to', params.date_to)
  if (params.termination_type) qs.set('termination_type', params.termination_type)
  if (params.keyword) qs.set('keyword', params.keyword)
  qs.set('page', String(params.page ?? 1))
  qs.set('page_size', String(params.page_size ?? 20))
  return fetchHrApi(`/hr/departure-contracts?${qs.toString()}`, { errorMessage: '获取离职合同台账失败' })
}

export async function fetchDepartureContractFilterOptions(): Promise<{ data: DepartureContractFilterOptions }> {
  return fetchHrApi('/hr/departure-contracts/filter-options', { errorMessage: '获取筛选项失败' })
}

/** 导出离职人员合同情况说明（与列表同筛选口径） */
export async function exportDepartureContracts(
  params: DepartureContractListParams
): Promise<{ base64: string; filename: string | null }> {
  const qs = new URLSearchParams()
  if (params.department) qs.set('department', params.department)
  if (params.date_from) qs.set('date_from', params.date_from)
  if (params.date_to) qs.set('date_to', params.date_to)
  if (params.termination_type) qs.set('termination_type', params.termination_type)
  if (params.keyword) qs.set('keyword', params.keyword)
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return fetchHrDownload(`/hr/departure-contracts/export${suffix}`, { errorMessage: '导出情况说明失败' })
}

/** 维护离职合同台账人工项（终止方式更正 / 审批依据 / 流程单号 / 原件回收状态） */
export async function updateDepartureContractProcedure(
  recordId: string,
  input: DepartureContractProcedureInput
): Promise<{ message: string }> {
  return fetchHrApi(`/hr/departure-records/${recordId}/contract-procedure`, {
    method: 'PUT',
    body: JSON.stringify(input),
    errorMessage: '保存失败',
  })
}

/** 离职人员合同扫描件归档（无合同行时按离职记录合同信息建档） */
export async function archiveDepartureContract(
  recordId: string,
  file: File,
  remark?: string
): Promise<ArchiveMutation> {
  const fd = new FormData()
  fd.append('file', file)
  if (remark?.trim()) fd.append('remark', remark.trim())
  return fetchHrApi(`/hr/departure-records/${recordId}/contract-archive`, {
    method: 'POST',
    body: fd,
    errorMessage: '归档失败',
  })
}
