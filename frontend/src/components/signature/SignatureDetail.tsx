'use client'

// 一条签字的签名详情（记录展开后的内容）：时间、链接打开情况、设备校验与签名图。
// 设备原始信息收进详情内的折叠区，避免 UA 这类长文本把签字信息挤成一片。

import { Image } from 'antd'
import type { ReactNode } from 'react'
import dayjs from 'dayjs'
import { mySignatureImageUrl } from '@/lib/api/signature'
import type { BusinessSignature } from '@/types/signature'
import { SignatureDeviceTag } from './SignatureCells'
import styles from './signature.module.css'

const DEVICE_FIELD_LABELS: Record<string, string> = {
  os: '系统',
  type: '设备类型',
  model: '型号',
  vendor: '厂商',
  browser: '浏览器',
  userAgent: 'UA',
}

/** 后端返回的是带时区的时间串：按本地时区格式化 */
function fmt(iso?: string | null): string {
  return iso ? dayjs(iso).format('YYYY-MM-DD HH:mm') : '—'
}

/** 设备校验可读摘要：优先签字服务给的 summary，缺了再用型号 / 系统 / 浏览器拼 */
function deviceSummaryOf(row: BusinessSignature): string | null {
  const info = row.device_info
  if (!info) return null
  if (typeof info.summary === 'string' && info.summary.trim()) return info.summary
  const parts = ['model', 'os', 'browser']
    .map((key) => info[key])
    .filter((value): value is string => typeof value === 'string' && value.trim() !== '')
  return parts.length > 0 ? parts.join('，') : null
}

function openedText(row: BusinessSignature): ReactNode {
  if (row.opened_count == null) return '暂无打开记录'
  if (row.opened_count === 0) return '还没打开过'
  return row.last_opened_at
    ? (
        <>
          已打开 {row.opened_count} 次，<span className={styles.nowrap}>最近 {fmt(row.last_opened_at)}</span>
        </>
      )
    : `已打开 ${row.opened_count} 次`
}

const signerText = (row: BusinessSignature): string =>
  `${row.signer_name}${row.signer_id ? `（${row.signer_id}）` : ''}`

/** 设备快照里只列能直接看的文字项（设备 ID 是内部标识，不展示；summary 上面已经展示过） */
function deviceFactsOf(row: BusinessSignature): { key: string; label: string; value: string }[] {
  return Object.entries(row.device_info ?? {})
    .filter(([key, value]) => (
      !key.toLowerCase().endsWith('id')
      && key !== 'summary'
      && (typeof value === 'string' || typeof value === 'number')
    ))
    .map(([key, value]) => ({
      key,
      label: DEVICE_FIELD_LABELS[key] ?? key,
      value: String(value),
    }))
}

export function SignatureDetail({ row }: { row: BusinessSignature }) {
  const deviceCheck = row.device_check
  const deviceSummary = deviceSummaryOf(row)
  const deviceFacts = deviceFactsOf(row)
  const hasDevice = Boolean(deviceCheck || deviceSummary || deviceFacts.length > 0)
  const signedText = row.signed_at
    ? fmt(row.signed_at)
    : row.status === 'signed' ? '—' : '尚未签署'

  return (
    <div className={styles.detailGrid}>
      <dl className={styles.facts}>
        <div className={styles.fact}>
          <dt>发起时间</dt>
          <dd>{fmt(row.created_at)}</dd>
        </div>
        <div className={styles.fact}>
          <dt>签署时间</dt>
          <dd>{signedText}</dd>
        </div>
        <div className={styles.fact}>
          <dt>有效期至</dt>
          <dd>{fmt(row.expires_at)}</dd>
        </div>
        <div className={styles.fact}>
          <dt>链接打开</dt>
          <dd>{openedText(row)}</dd>
        </div>
        {hasDevice && (
          <div className={`${styles.fact} ${styles.factWide}`}>
            <dt>设备校验</dt>
            <dd className={styles.device}>
              {deviceCheck && <SignatureDeviceTag check={deviceCheck} />}
              {deviceSummary && <span className={styles.deviceSummary}>{deviceSummary}</span>}
              {deviceFacts.length > 0 && (
                <details className={styles.deviceRaw}>
                  <summary className={styles.deviceRawToggle}>查看设备原始信息</summary>
                  <dl className={styles.deviceRawList}>
                    {deviceFacts.map((fact) => (
                      <div key={fact.key} className={styles.deviceRawRow}>
                        <dt>{fact.label}</dt>
                        <dd>{fact.value}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
            </dd>
          </div>
        )}
      </dl>

      <div className={styles.signatureColumn}>
        {row.has_signature ? (
          <figure className={styles.signatureSheet}>
            <div className={styles.signatureBox}>
              <Image
                src={mySignatureImageUrl(row.token)}
                alt={`${row.signer_name}的签名`}
                width="100%"
              />
            </div>
            <figcaption className={styles.signatureCaption}>
              <span className={styles.signatureCaptionTitle}>手写签名</span>
              <span>{signerText(row)}</span>
              {row.signed_at && <span>签署于 {fmt(row.signed_at)}</span>}
            </figcaption>
          </figure>
        ) : row.status === 'pending' ? (
          <div className={styles.signatureEmpty}>
            <span className={styles.signatureEmptyTitle}>等待签署</span>
            <span className={styles.signatureEmptyText}>签署完成后，这里会显示手写签名。</span>
          </div>
        ) : row.status === 'expired' ? (
          <div className={styles.signatureEmpty}>
            <span className={styles.signatureEmptyTitle}>签署链接已过期</span>
            <span className={styles.signatureEmptyText}>未收到签名。</span>
          </div>
        ) : (
          <div className={styles.signatureEmpty}>
            <span className={styles.signatureEmptyTitle}>签名图暂未保存</span>
            <span className={styles.signatureEmptyText}>已签署，但签名图未保存。</span>
          </div>
        )}
      </div>
    </div>
  )
}
