'use client'

// 劳动合同：文件上传类请求（浏览器直连后端）；同域其余接口见 actions/hr/laborContractArchive.ts。

import { fetchHrUpload } from './_http'
import type { ArchiveMutation, ContractImportFile } from '@/types/hr'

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
  return fetchHrUpload(`/hr/labor-contracts/${contractId}/archive`, fd, '上传扫描件失败')
}

/** 上传一份合同扫描件（PDF）：服务端校验入暂存，当场识别封面姓名 / 身份证号与合同期限并对人 */
export async function uploadContractScan(file: File): Promise<{ data: ContractImportFile }> {
  const fd = new FormData()
  fd.append('file', file)
  return fetchHrUpload('/hr/labor-contracts/batch-import/files', fd, '上传扫描件失败')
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
  return fetchHrUpload(`/hr/departure-records/${recordId}/contract-archive`, fd, '归档失败')
}
