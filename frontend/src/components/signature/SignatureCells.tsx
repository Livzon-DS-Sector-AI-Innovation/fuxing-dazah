'use client'

import {
  SIGNATURE_DEVICE_CHECK_LABELS,
  SIGNATURE_STATUS_LABELS,
  type SignatureStatus,
} from '@/types/signature'
import styles from './signature.module.css'

/** 签署状态：语义色 + 对应 pastel 底；状态本身有文字，不靠颜色单独表意 */
const STATUS_CLASS: Record<SignatureStatus, string> = {
  pending: styles.statusPending,
  signed: styles.statusSigned,
  expired: styles.statusExpired,
  // 已撤销和已过期一样是「没签成就结束了」：同一个中性样式，靠文字区分
  revoked: styles.statusExpired,
}

export function SignatureStatusPill({ status }: { status: SignatureStatus }) {
  return (
    <span className={`${styles.pill} ${STATUS_CLASS[status]}`}>
      {SIGNATURE_STATUS_LABELS[status]}
    </span>
  )
}

/** 哪个业务发起的：DESIGN.md 的 badge-tag（浅紫底、压深一档的字） */
export function SignatureBusinessTag({ label }: { label: string }) {
  return <span className={`${styles.pill} ${styles.businessTag}`}>{label}</span>
}

/** 设备校验结论：陌生设备（unmatched）用风险色，常用设备用完成色 */
const DEVICE_CLASS: Record<string, string> = {
  first_binding: styles.deviceProgress,
  matched: styles.deviceDone,
  unmatched: styles.deviceRisk,
  unknown: styles.deviceNeutral,
}

export function SignatureDeviceTag({ check }: { check: string }) {
  return (
    <span className={`${styles.pill} ${DEVICE_CLASS[check] ?? styles.deviceNeutral}`}>
      {SIGNATURE_DEVICE_CHECK_LABELS[check] ?? check}
    </span>
  )
}
