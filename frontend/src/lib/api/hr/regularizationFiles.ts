'use client'

// 转正资料：员工档案「转正资料」页签的全部请求（浏览器直连后端）。
// 转正申请与审批在飞书里办，平台只归档相关文件；上传是 multipart、原件是二进制，
// 都不走 http-client（见 _http.ts）。

import type { RegularizationFilesView } from '@/types/hr'
import { fetchHrBlob, fetchHrJson, fetchHrUpload } from './_http'

const base = (employeeId: string) => `/hr/employees/${employeeId}/regularization-files`

/** 文件列表（新→旧）+ 当前用户能否上传 / 删除 */
export async function fetchRegularizationFiles(employeeId: string): Promise<RegularizationFilesView> {
  const res = await fetchHrJson<{ data: RegularizationFilesView }>(base(employeeId), '加载转正资料失败')
  return res.data
}

/** 上传一份转正资料（图片 / PDF，单个不超过 20MB）；返回上传后的整份视图 */
export async function uploadRegularizationFile(
  employeeId: string, file: File, remark?: string,
): Promise<RegularizationFilesView> {
  const fd = new FormData()
  fd.append('file', file)
  if (remark?.trim()) fd.append('remark', remark.trim())
  const res = await fetchHrUpload<{ data: RegularizationFilesView }>(base(employeeId), fd, '上传转正资料失败')
  return res.data
}

/** 取原件；download=true 时后端按附件模式返回，审计里记的是「下载」而不是「查看」。
 *  后端只对 PDF / 图片按内联返回，其余类型只能下载后查看 */
export function fetchRegularizationFileContent(
  employeeId: string, fileId: string, download = false,
): Promise<Blob> {
  const query = download ? '?download=true' : ''
  return fetchHrBlob(`${base(employeeId)}/${fileId}/content${query}`, '获取转正资料原件失败')
}

/** 删除一份转正资料（软删）；返回删除后的整份视图 */
export async function deleteRegularizationFile(employeeId: string, fileId: string): Promise<RegularizationFilesView> {
  const res = await fetchHrJson<{ data: RegularizationFilesView }>(`${base(employeeId)}/${fileId}`, '删除转正资料失败', {
    method: 'DELETE',
  })
  return res.data
}
