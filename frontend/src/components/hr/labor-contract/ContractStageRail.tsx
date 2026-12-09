'use client'

// 续签流程导轨：左边是「需要处理」的总数，右边五个待办环节按办理先后用连线串起来，
// 「到期未续签」是不走续签的异常分支，单独隔在后面。每个节点就是台账的一个筛选口径，
// 数字与后端 stats 一致，点一下列表就筛到那个环节。
// 导轨只表示「环节」这一个维度；状态 / 到期窗口是叠加在它下面的筛选。

import { Fragment } from 'react'
import { ATTENTION_HINT, CONTRACT_EXPIRED_CARD, CONTRACT_STAGE_CARDS } from '@/lib/hr'
import type { ContractTodoKey, LaborContractStats } from '@/types/hr'
import styles from './laborContract.module.css'

interface Props {
  stats: LaborContractStats | null
  /** 当前按哪个环节筛；undefined = 没按环节筛 */
  value: ContractTodoKey | undefined
  /** 筛选条里叠了状态 / 到期窗口（导轨上没有对应节点） */
  narrowed?: boolean
  onChange: (key: ContractTodoKey | undefined) => void
}

const ALL_HINT = '在职人员未完结的合同（不含已终止、已续签取代），按到期日从近到远排列'
const NARROWED_HINT = '在全部合同里按状态 / 到期窗口筛选'
const STACKED_SUFFIX = '；已叠加下方的状态 / 到期筛选'
const ATTENTION: ContractTodoKey = 'attention'

export default function ContractStageRail({ stats, value, narrowed = false, onChange }: Props) {
  // ?todo=pending_renewal 是「待部门审批」的旧口径（公告期且未登记意见），落到同一个节点
  const node: ContractTodoKey | undefined = value === 'pending_renewal' ? 'pending_dept_approval' : value

  const stageHint = CONTRACT_STAGE_CARDS.find((c) => c.key === node)?.hint
  const hint = node === undefined
    ? (narrowed ? NARROWED_HINT : ALL_HINT)
    : `${node === ATTENTION ? ATTENTION_HINT
        : node === CONTRACT_EXPIRED_CARD.key ? CONTRACT_EXPIRED_CARD.hint
        : stageHint ?? ATTENTION_HINT}${narrowed ? STACKED_SUFFIX : ''}`

  const expiredCount = stats?.expired_unrenewed ?? 0

  return (
    <nav className={styles.rail} aria-label="按环节查看合同">
      <button
        type="button"
        className={`${styles.railSummary} ${node === ATTENTION ? styles.railSummaryActive : ''}`}
        aria-pressed={node === ATTENTION}
        title={ATTENTION_HINT}
        onClick={() => onChange(ATTENTION)}
      >
        <span className={styles.railSummaryCount}>
          {stats?.attention_total ?? 0}
          <span className={styles.railSummaryUnit}>份</span>
        </span>
        <span className={styles.railSummaryLabel}>需要处理</span>
      </button>

      <div className={styles.railFlow}>
        <div className={`${styles.railNodes} ${node !== undefined && node !== ATTENTION ? styles.railFocused : ''}`}>
          {CONTRACT_STAGE_CARDS.map((card, index) => {
            const count = stats?.[card.key] ?? 0
            const active = node === card.key
            return (
              <Fragment key={card.key}>
                {index > 0 && <span className={styles.railLink} aria-hidden="true" />}
                <button
                  type="button"
                  className={`${styles.railNode} ${active ? styles.railNodeActive : ''} ${count === 0 ? styles.railNodeZero : ''}`}
                  aria-pressed={active}
                  title={card.hint}
                  onClick={() => onChange(card.key)}
                >
                  {card.title}
                  <span className={styles.railNodeCount}>{count}</span>
                </button>
              </Fragment>
            )
          })}
          <span className={styles.railDivider} aria-hidden="true" />
          <button
            type="button"
            className={`${styles.railNode} ${styles.railNodeRisk} ${node === CONTRACT_EXPIRED_CARD.key ? styles.railNodeActive : ''} ${expiredCount === 0 ? styles.railNodeZero : ''}`}
            aria-pressed={node === CONTRACT_EXPIRED_CARD.key}
            title={CONTRACT_EXPIRED_CARD.hint}
            onClick={() => onChange(CONTRACT_EXPIRED_CARD.key)}
          >
            {CONTRACT_EXPIRED_CARD.title}
            <span className={styles.railNodeCount}>{expiredCount}</span>
          </button>
        </div>
        <p className={styles.railHint}>{hint}</p>
      </div>

      {/* 叠了状态 / 到期筛选时列表已不是「全部」，不高亮，免得看着像没筛 */}
      <button
        type="button"
        className={`${styles.railAll} ${node === undefined && !narrowed ? styles.railAllActive : ''}`}
        aria-pressed={node === undefined && !narrowed}
        onClick={() => onChange(undefined)}
      >
        全部合同
      </button>
    </nav>
  )
}
