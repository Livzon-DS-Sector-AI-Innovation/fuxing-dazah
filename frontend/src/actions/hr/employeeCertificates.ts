'use server'

import { fetchHrApi, fetchHrDownload } from './_helpers'
import type {
  CertificateAccessLog,
  CertificateCategory,
  CertificateImportCommitResult,
  CertificateImportCommitRow,
  CertificateImportEmployeeOption,
  CertificateImportFile,
  CertificateImportRecognizeResult,
  CertificateImportStageResult,
  CertificateRequirement,
  CertificateUploadInput,
  EmployeeCertificate,
  EmployeeCertificatesView,
  MissingCertificateItem,
} from '@/types/hr'

/** 证件台账（当前版本；按部门/类别/姓名检索） */
export async function fetchCertificatesLedger(params: {
  department?: string
  category?: string
  keyword?: string
  current_only?: boolean
  page?: number
  page_size?: number
}): Promise<{ data: EmployeeCertificate[]; meta: { total: number; page: number; page_size: number } }> {
  const qs = new URLSearchParams()
  if (params.department) qs.set('department', params.department)
  if (params.category) qs.set('category', params.category)
  if (params.keyword) qs.set('keyword', params.keyword)
  if (params.current_only === false) qs.set('current_only', 'false')
  qs.set('page', String(params.page ?? 1))
  qs.set('page_size', String(params.page_size ?? 20))
  return fetchHrApi(`/hr/certificates?${qs.toString()}`, { errorMessage: '获取证件台账失败' })
}

/** 缺件清单（应交未交，HR 催收视图） */
export async function fetchMissingCertificates(department?: string): Promise<{ data: MissingCertificateItem[] }> {
  const qs = department ? `?department=${encodeURIComponent(department)}` : ''
  return fetchHrApi(`/hr/certificates/missing${qs}`, { errorMessage: '获取缺件清单失败' })
}

/** 导出缺件清单（Excel，按员工汇总为一行；与缺件清单接口同口径） */
export async function exportMissingCertificates(department?: string): Promise<{ base64: string; filename: string | null }> {
  const qs = department ? `?department=${encodeURIComponent(department)}` : ''
  return fetchHrDownload(`/hr/certificates/missing/export${qs}`, { errorMessage: '导出缺件清单失败' })
}

/** 员工证件视图（六类分组+待补交标注） */
export async function fetchEmployeeCertificates(employeeId: string): Promise<{ data: EmployeeCertificatesView }> {
  return fetchHrApi(`/hr/employees/${employeeId}/certificates`, { errorMessage: '获取员工证件失败' })
}

/** 证件扫描件要素识别（视觉模型预填，人工核对后保存） */
export async function parseCertificateFile(file: File): Promise<{
  data: {
    certificate_no: string | null
    holder_name: string | null
    issue_date: string | null
    expiry_date: string | null
    is_permanent: boolean
    certificate_name: string | null
  }
}> {
  const fd = new FormData()
  fd.append('file', file)
  return fetchHrApi('/hr/certificates/parse', {
    method: 'POST',
    body: fd,
    errorMessage: '证件识别失败',
  })
}

/** 上传/换证（同类别自动升版本，旧版保留可查） */
export async function uploadEmployeeCertificate(
  employeeId: string,
  input: CertificateUploadInput,
  file: File,
): Promise<{ code: number; message: string; data: EmployeeCertificate }> {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('category', input.category)
  if (input.certificate_name) fd.append('certificate_name', input.certificate_name)
  if (input.certificate_no) fd.append('certificate_no', input.certificate_no)
  if (input.issue_date) fd.append('issue_date', input.issue_date)
  if (input.expiry_date) fd.append('expiry_date', input.expiry_date)
  fd.append('is_permanent', String(input.is_permanent ?? false))
  if (input.remark) fd.append('remark', input.remark)
  return fetchHrApi(`/hr/employees/${employeeId}/certificates`, {
    method: 'POST',
    body: fd,
    errorMessage: '上传证件失败',
  })
}

/** 证件原件下载（base64，调阅留审计） */
export async function downloadCertificateFile(certificateId: string): Promise<{ base64: string; filename: string | null }> {
  return fetchHrDownload(`/hr/certificates/${certificateId}/file?download=true`, { errorMessage: '下载证件失败' })
}

/** 证件原件预览（base64，调阅留审计） */
export async function previewCertificateFile(certificateId: string): Promise<{ base64: string; filename: string | null }> {
  return fetchHrDownload(`/hr/certificates/${certificateId}/file`, { errorMessage: '获取证件原件失败' })
}

/** 更正证件登记要素 */
export async function updateEmployeeCertificate(
  certificateId: string,
  changes: Partial<CertificateUploadInput>,
): Promise<{ code: number; message: string }> {
  return fetchHrApi(`/hr/certificates/${certificateId}`, {
    method: 'PUT',
    body: JSON.stringify(changes),
    errorMessage: '更正失败',
  })
}

/** 删除证件（软删；当前版本删除后最新历史版本自动顶替） */
export async function deleteEmployeeCertificate(certificateId: string): Promise<{ code: number; message: string }> {
  return fetchHrApi(`/hr/certificates/${certificateId}`, {
    method: 'DELETE',
    errorMessage: '删除失败',
  })
}

/** 应交证件清单配置 */
export async function fetchCertificateRequirements(): Promise<{ data: CertificateRequirement[] }> {
  return fetchHrApi('/hr/certificates/requirements', { errorMessage: '获取应交配置失败' })
}

export async function addCertificateRequirement(category: CertificateCategory, appliesTo: 'all' | 'key_position'): Promise<{ code: number; message: string }> {
  return fetchHrApi('/hr/certificates/requirements', {
    method: 'POST',
    body: JSON.stringify({ category, applies_to: appliesTo }),
    errorMessage: '新增应交配置失败',
  })
}

export async function deleteCertificateRequirement(requirementId: string): Promise<{ code: number; message: string }> {
  return fetchHrApi(`/hr/certificates/requirements/${requirementId}`, {
    method: 'DELETE',
    errorMessage: '删除应交配置失败',
  })
}

/** 证件批量导入：上传一个扫描件（图片 / PDF）入暂存；这里只校验，不识别。
 *
 * 失败不抛错而是结构化返回：Server Action 抛出的错误在生产构建里会被 Next 脱敏成
 * 「An error occurred in the Server Components render…」，后端的中文提示（权限不足/
 * 类型不支持/超限等）到不了用户眼前。
 */
export async function stageCertificateImportFile(
  file: File,
): Promise<{ ok: true; data: CertificateImportStageResult } | { ok: false; error: string }> {
  const fd = new FormData()
  fd.append('file', file)
  try {
    const res = await fetchHrApi<{ data: CertificateImportStageResult }>('/hr/certificates/batch-import/files', {
      method: 'POST',
      body: fd,
      errorMessage: '上传失败',
    })
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '上传失败' }
  }
}

/** 证件批量导入：识别一份暂存文件（逐页读证件并对人）；结构化返回理由同上传 */
export async function recognizeCertificateImportFile(
  file: Pick<CertificateImportFile, 'key' | 'storage_key' | 'filename'>,
): Promise<{ ok: true; data: CertificateImportRecognizeResult } | { ok: false; error: string }> {
  try {
    const res = await fetchHrApi<{ data: CertificateImportRecognizeResult }>(
      '/hr/certificates/batch-import/recognize',
      { method: 'POST', body: JSON.stringify(file), errorMessage: '识别失败' },
    )
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '识别失败' }
  }
}

/** 证件批量导入：确认页里移除的、没导入的暂存文件从服务端删掉 */
export async function discardCertificateImportFiles(storageKeys: string[]): Promise<{ data: { removed: number } }> {
  return fetchHrApi('/hr/certificates/batch-import/files/discard', {
    method: 'POST',
    body: JSON.stringify({ storage_keys: storageKeys }),
    errorMessage: '移除暂存文件失败',
  })
}

/** 批量导入补选员工（姓名/工号模糊搜索，数据范围收敛） */
export async function fetchBatchImportEmployeeOptions(keyword?: string): Promise<{ data: CertificateImportEmployeeOption[] }> {
  const qs = keyword ? `?keyword=${encodeURIComponent(keyword)}` : ''
  return fetchHrApi(`/hr/certificates/batch-import/employee-options${qs}`, {
    errorMessage: '搜索员工失败',
  })
}

/** 批量导入提交（按确认行归档，版本化同单个上传）；结构化返回理由同预检 */
export async function commitCertificateBatchImport(
  rows: CertificateImportCommitRow[],
): Promise<{ ok: true; data: CertificateImportCommitResult } | { ok: false; error: string }> {
  try {
    const res = await fetchHrApi<{ data: CertificateImportCommitResult }>('/hr/certificates/batch-import/commit', {
      method: 'POST',
      body: JSON.stringify({ rows }),
      errorMessage: '批量导入提交失败',
    })
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '批量导入提交失败' }
  }
}

/** 证件调阅/操作记录（审计） */
export async function fetchCertificateAccessLogs(params: {
  employee_id?: string
  page?: number
  page_size?: number
}): Promise<{ data: CertificateAccessLog[]; meta: { total: number; page: number; page_size: number } }> {
  const qs = new URLSearchParams()
  if (params.employee_id) qs.set('employee_id', params.employee_id)
  qs.set('page', String(params.page ?? 1))
  qs.set('page_size', String(params.page_size ?? 20))
  return fetchHrApi(`/hr/certificates/access-logs?${qs.toString()}`, { errorMessage: '获取调阅记录失败' })
}
