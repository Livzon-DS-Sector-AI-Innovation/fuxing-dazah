'use client'

// 劳动合同签收确认（浏览器直连后端）：查签收情况 / 发送 / 取签名图。
// 发送会真的给员工本人发飞书卡片，调用方先弹确认框，结果用 message 反馈。
// 待签署的记录在查询时由后端向签字服务刷新（签字服务没有回调），前端不轮询。

import { fetchHrBlob, fetchHrJson } from './_http'
import type { ContractReceipt } from '@/types/hr'

interface ReceiptEnvelope {
  data: ContractReceipt
  message?: string
}

/** 这份合同的签收情况：状态、能不能发（发不出的原因）、历次发送记录 */
export async function fetchContractReceipt(contractId: string): Promise<ReceiptEnvelope> {
  return fetchHrJson<ReceiptEnvelope>(
    `/hr/labor-contracts/${contractId}/receipt`, '加载签收情况失败',
  )
}

/** 发送签收确认：后端发起签署并给员工本人发飞书卡片 */
export async function sendContractReceipt(contractId: string): Promise<ReceiptEnvelope> {
  return fetchHrJson<ReceiptEnvelope>(
    `/hr/labor-contracts/${contractId}/receipt/send`, '发送签收确认失败', { method: 'POST' },
  )
}

/** 员工签收的签名图（透明背景 PNG） */
export function fetchContractReceiptSignature(contractId: string, token: string): Promise<Blob> {
  return fetchHrBlob(
    `/hr/labor-contracts/${contractId}/receipt/signatures/${token}`, '加载签名图失败',
  )
}
