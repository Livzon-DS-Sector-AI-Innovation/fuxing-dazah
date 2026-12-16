'use client'

// 离职办理：文件上传类请求（浏览器直连后端）；同域其余接口见 actions/hr/offboarding.ts。

import { fetchHrUpload } from './_http'

/** 离岗体检登记（multipart，可带报告附件）；调用方不读返回值 */
export async function registerOffboardingHealthCheck(id: string, formData: FormData): Promise<unknown> {
  return fetchHrUpload(`/hr/offboarding-cases/${id}/health-check`, formData, '体检登记失败')
}
