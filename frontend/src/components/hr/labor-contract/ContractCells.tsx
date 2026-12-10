'use client'

// 劳动合同界面的语义标签与共用单元格。
// 颜色只表达「要不要关注」：未归档是常态用中性色，临近到期用警示色，已到期用风险色，已归档用完成色。

import type { ReactNode } from 'react'
import { Tag } from 'antd'
import { contractExpiryNote } from '@/lib/hr'
import type { ContractArchiveStatus, LaborContract } from '@/types/hr'
import EmployeeAvatar from '../employee/EmployeeAvatar'
import styles from './laborContract.module.css'

export type Tone = 'neutral' | 'progress' | 'warning' | 'risk' | 'done' | 'history'

const TONE_CLASS: Record<Tone, string> = {
  neutral: styles.tagNeutral,
  progress: styles.tagProgress,
  warning: styles.tagWarning,
  risk: styles.tagRisk,
  done: styles.tagDone,
  history: styles.tagHistory,
}

export function ToneTag({ tone = 'neutral', children, className }: {
  tone?: Tone
  children: ReactNode
  className?: string
}) {
  return (
    <Tag className={[styles.tag, TONE_CLASS[tone], className ?? ''].filter(Boolean).join(' ')}>
      {children}
    </Tag>
  )
}

/** 归档状态标签：已归档用完成色，未归档保持中性（存量扫描件还没导入时未归档是常态） */
export function ArchiveStatusTag({ status }: { status?: ContractArchiveStatus | null }) {
  return status === 'archived'
    ? <ToneTag tone="done">已归档</ToneTag>
    : <ToneTag tone="neutral">未归档</ToneTag>
}

/** 员工格：头像 + 姓名（点开合同详情）+ 工号，第二行部门 / 岗位 */
export function PersonCell({ name, employeeNumber, department, position, avatarUrl, onOpen, badge }: {
  name: string
  employeeNumber?: string | null
  department?: string | null
  position?: string | null
  /** 飞书头像（后端按工号对齐通讯录账号带出）；没有时回落姓名首字 */
  avatarUrl?: string | null
  onOpen?: () => void
  /** 姓名后的附加标记，如「离职」 */
  badge?: ReactNode
}) {
  const org = [department, position].filter(Boolean).join(' / ')
  return (
    <div className={styles.person}>
      <EmployeeAvatar name={name} avatarUrl={avatarUrl} />
      <div className={styles.cellStack} title={org || undefined}>
        <div className={styles.cellLine}>
          {onOpen ? (
            <button type="button" className={styles.nameButton} onClick={onOpen}>
              {name}
            </button>
          ) : (
            <span className={styles.cellMain}>{name}</span>
          )}
          {badge}
          {employeeNumber && <span className={styles.cellCode}>{employeeNumber}</span>}
        </div>
        {org && <span className={styles.cellSub}>{org}</span>}
      </div>
    </div>
  )
}

/** 合同格：签订次数 + 期限，第二行起止日期（这位员工最新的一份临近到期 / 已到期时带一句提示） */
export function ContractCell({ contract, endDateText }: {
  contract: Pick<LaborContract, 'seq_label' | 'term_label' | 'start_date' | 'end_date' | 'is_latest'>
  /** 到期日的写法，如离职台账里的「无固定期限」 */
  endDateText?: (contract: Pick<LaborContract, 'end_date'>) => string
}) {
  const note = contractExpiryNote(contract)
  const end = endDateText ? endDateText(contract) : (contract.end_date || '无固定期限')
  return (
    <div className={styles.cellStack}>
      <div className={styles.cellLine}>
        <span className={styles.cellMain}>{contract.seq_label}</span>
        <span className={styles.cellCode}>{contract.term_label}</span>
      </div>
      <div className={styles.cellLine}>
        <span className={styles.cellNum}>{contract.start_date || '—'} ~ {end}</span>
        {note?.tone === 'warning' && <ToneTag tone="warning">{note.text}</ToneTag>}
        {note?.tone === 'risk' && <span className={styles.cellNote}>{note.text}</span>}
      </div>
    </div>
  )
}
