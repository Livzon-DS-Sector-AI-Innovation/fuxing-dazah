'use client'

// 证件：文件上传类请求（浏览器直连后端）；同域其余接口见 actions/hr/employeeCertificates.ts。

import { fetchHrUpload } from './_http'
import type { CertificateImportStageResult, CertificateUploadInput, EmployeeCertificate } from '@/types/hr'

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
  return fetchHrUpload('/hr/certificates/parse', fd, '证件识别失败')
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
  return fetchHrUpload(`/hr/employees/${employeeId}/certificates`, fd, '上传证件失败')
}

/**
 * 证件批量导入：上传一个扫描件（图片 / PDF）入暂存；这里只校验，不识别。
 *
 * 失败不抛错而是结构化返回：这条契约定在走 Server Action 的时期（那时抛出的错误在生产构建里
 * 会被 Next 脱敏，后端的中文提示——权限不足 / 类型不支持 / 超限等——到不了用户眼前）；
 * 调用方按 ok 分支，改直连后保持不变。
 */
export async function stageCertificateImportFile(
  file: File,
): Promise<{ ok: true; data: CertificateImportStageResult } | { ok: false; error: string }> {
  const fd = new FormData()
  fd.append('file', file)
  try {
    const res = await fetchHrUpload<{ data: CertificateImportStageResult }>('/hr/certificates/batch-import/files', fd, '上传失败')
    return { ok: true, data: res.data }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '上传失败' }
  }
}
