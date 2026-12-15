'use client'

// 劳动合同续签的写请求（浏览器直连后端）：发起续签 / 标记终止 / 撤销。
// 这三个接口会真的发飞书卡片或改续签记录，调用方先弹确认框，结果用 message 反馈。
// 同域的读请求仍在 actions/hr/laborContracts.ts。

import type { ContractRenewal } from '@/types/hr'
import { fetchHrJson } from './_http'

interface RenewalEnvelope {
  data: ContractRenewal
  message?: string
}

const JSON_POST: RequestInit = { method: 'POST', headers: { 'Content-Type': 'application/json' } }

/** 发起续签：后端给部门负责人发飞书确认卡片，成功才落一条待确认的记录 */
export async function startContractRenewal(employeeNumber: string): Promise<RenewalEnvelope> {
  return fetchHrJson<RenewalEnvelope>(
    '/hr/labor-contracts/renewals', '发起续签失败',
    { ...JSON_POST, body: JSON.stringify({ employee_number: employeeNumber }) },
  )
}

/** 标记终止（到期不续签）：进行中的续签会一并撤销，不发任何卡片 */
export async function terminateContract(employeeNumber: string): Promise<RenewalEnvelope> {
  return fetchHrJson<RenewalEnvelope>(
    '/hr/labor-contracts/terminations', '标记终止失败',
    { ...JSON_POST, body: JSON.stringify({ employee_number: employeeNumber }) },
  )
}

/** 撤销一条未结束的续签 / 终止记录 */
export async function cancelContractRenewal(renewalId: string): Promise<RenewalEnvelope> {
  return fetchHrJson<RenewalEnvelope>(
    `/hr/labor-contracts/renewals/${renewalId}/cancel`, '撤销失败', { method: 'POST' },
  )
}
