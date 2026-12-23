'use client'

// 补开离职证明（浏览器直连后端）：核对表单预填 + 签署情况 / 预览 PDF / 生成并创建签署链接 /
// 飞书发送 / 签名图 / 证明文件。
// 状态由后端按签字记录现算，打开抽屉时顺手向签字服务刷新（签字服务没有回调），前端不轮询。

import { fetchHrBlob, fetchHrJson } from './_http'
import type {
  DepartureCertificateDetail,
  DepartureCertificateFields,
  DepartureCertificateState,
} from '@/types/hr'

interface DetailEnvelope {
  data: DepartureCertificateDetail
  message?: string
}

interface StateEnvelope {
  data: DepartureCertificateState
  message?: string
}

const base = (recordId: string) => `/hr/departure-records/${recordId}/certificate`
const JSON_HEADERS = { 'Content-Type': 'application/json' }

/** 打开补开证明抽屉：核对表单的预填值 + 这条台账行的签署情况 */
export async function fetchDepartureCertificate(recordId: string): Promise<DetailEnvelope> {
  return fetchHrJson<DetailEnvelope>(base(recordId), '加载证明信息失败')
}

/** 按核对表单里填好的内容生成证明 PDF（只是预览，不发起签署、不留档） */
export function previewDepartureCertificatePdf(
  recordId: string, fields: DepartureCertificateFields,
): Promise<Blob> {
  return fetchHrBlob(`${base(recordId)}/preview`, '生成证明预览失败', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify(fields),
  })
}

/** 生成证明 PDF 并创建签署链接；返回最新的签署情况（含链接） */
export async function initiateDepartureCertificate(
  recordId: string, fields: DepartureCertificateFields,
): Promise<StateEnvelope> {
  return fetchHrJson<StateEnvelope>(`${base(recordId)}/signatures`, '创建签署链接失败', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify(fields),
  })
}

/** 把某一次发起的签署链接经飞书卡片发给员工本人；返回最新的签署情况 */
export async function sendDepartureCertificateLink(
  recordId: string, token: string,
): Promise<StateEnvelope> {
  return fetchHrJson<StateEnvelope>(
    `${base(recordId)}/signatures/${token}/send`, '发送签署链接失败', { method: 'POST' },
  )
}

/** 员工签收离职证明的签名图（透明背景 PNG） */
export function fetchDepartureCertificateSignature(recordId: string, token: string): Promise<Blob> {
  return fetchHrBlob(
    `${base(recordId)}/signatures/${token}/signature.png`, '加载签名图失败',
  )
}

/** 某一次签署对应的证明 PDF（发起时生成、存档的那一份） */
export function fetchDepartureCertificatePdf(recordId: string, token: string): Promise<Blob> {
  return fetchHrBlob(`${base(recordId)}/signatures/${token}/pdf`, '加载证明文件失败')
}
