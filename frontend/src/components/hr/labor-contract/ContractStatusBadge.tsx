'use client'

// 合同状态徽标（台账「状态」列与合同详情共用）：只表达状态，不带操作——续签的操作在台账最右的「操作」列。
// 徽标按 DESIGN.md 的 badge-tag：caption-bold、rounded.sm、浅色底配压深一档的字色。

import { Tooltip } from 'antd'
import { renewalProgress } from '@/lib/hr'
import type { ContractStatus, LaborContract } from '@/types/hr'
import styles from './laborContract.module.css'

// 颜色沿用合同页的口径：正常是常态用中性色，续签中是进行中，未续签要人处理，终止是已了结
const STATUS_CLASS: Record<ContractStatus, string> = {
  normal: styles.statusNormal,
  renewing: styles.statusRenewing,
  unrenewed: styles.statusUnrenewed,
  terminated: styles.statusTerminated,
}

type StatusRow = Pick<LaborContract, 'contract_status' | 'contract_status_label' | 'renewal'>

/** 合同状态徽标；后端没下发状态时什么都不显示。
 *  note：在徽标下面补一行流程短注（只有续签中 / 终止有），列表里不悬停也能看到走到哪了 */
export function ContractStatusBadge({ row, note = false }: { row: StatusRow; note?: boolean }) {
  const status = row.contract_status
  if (!status) return null
  const progress = row.renewal ? renewalProgress(row.renewal) : null
  // 悬停说明：续签中 / 终止看流程走到哪，未续签说明缺的是什么；正常不用解释
  const hint = progress && status !== 'normal'
    ? progress.hint
    : status === 'unrenewed'
      ? '合同已到期，还没录入续签后的新合同'
      : undefined
  const badge = (
    <span className={`${styles.statusBadge} ${STATUS_CLASS[status]}`}>{row.contract_status_label}</span>
  )
  const sub = note && progress ? progress.note : null
  if (!sub) return hint ? <Tooltip title={hint}>{badge}</Tooltip> : badge
  return (
    <div className={styles.cellStack}>
      {hint ? <Tooltip title={hint}>{badge}</Tooltip> : badge}
      <span className={styles.cellSub}>{sub}</span>
    </div>
  )
}
