'use client'

import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button, Input, Spin, Tooltip } from 'antd'
import {
  ExclamationCircleFilled,
  FileSearchOutlined,
  RightOutlined,
} from '@ant-design/icons'
import { searchCoaReports } from '@/lib/api/qa'
import type {
  CoaProduct,
  CoaReportSearchItem,
  CoaReportSearchMode,
  CoaReportSearchResult,
} from '@/types/qa'
import { CoaMethodEntryModal } from './CoaMethodEntryModal'
import styles from './CoaBatchLookup.module.css'

/**
 * 一条检索结果 = 一个批号。批号是这份数据的身份，模板是它的出具口径：
 * 同一批可能出过多个模板，模板以可点的「模板条」并排列在批号下面，
 * 批级信息（生产日期/有效期）只在批号这一层写一次。
 */
interface BatchGroup {
  key: string
  batchNo: string
  items: CoaReportSearchItem[]
  /** 本组涉及的产品（去重、按出现顺序）；产品被删时为空 */
  products: CoaProduct[]
}

/** 命中方式标签的文案：告诉人「这条结果是按什么查到的」。 */
const MODE_LABEL: Record<Exclude<CoaReportSearchMode, 'none'>, string> = {
  batch: '批号命中',
  serial: '流水号命中',
  fuzzy: '相似匹配',
}

/** 命中方式标签的底色：批号=主色，流水号=绿，相似=橙，一眼分得开。 */
const MODE_CHIP_CLASS: Record<CoaReportSearchMode, string> = {
  batch: styles.modeBatch,
  serial: styles.modeSerial,
  fuzzy: styles.modeFuzzy,
  none: styles.modeNone,
}

/**
 * 命中说明：说的是「这批结果是怎么来的」，数量留给批号卡片的模板条，
 * 免得同一句话里同一个数字出现两遍。
 */
function summaryText(data: CoaReportSearchResult): string {
  if (data.mode === 'batch') return '该批次登记过的全部模板'
  if (data.mode === 'serial') {
    return data.total === 1
      ? `流水号 ${data.query} 唯一命中`
      : `流水号 ${data.query} 命中 ${data.total} 条`
  }
  if (data.mode === 'fuzzy') {
    return `没有精确匹配的批号或流水号，以下是包含「${data.query}」的记录`
  }
  // 没记录时状态由空态说明，这里不重复说一遍
  return ''
}

/**
 * 批级事实（生产日期 / 有效期至）：同批各模板应一致，取第一条非空值展示；
 * 万一对不上，把全部取值挂到 title 上，不让差异被悄悄吞掉。
 */
function batchFact(
  items: CoaReportSearchItem[],
  pick: (item: CoaReportSearchItem) => string | null
): { text: string; title?: string } | null {
  const values = [
    ...new Set(items.map(pick).filter((value): value is string => !!value)),
  ]
  if (values.length === 0) return null
  return values.length === 1
    ? { text: values[0] }
    : { text: values[0], title: values.join(' / ') }
}

/** 模板条的悬浮说明：模板全名与客户——模板条上放不下的细节，以及点它会发生什么。 */
function TemplatePillTip({
  item,
  openable,
}: {
  item: CoaReportSearchItem
  openable: boolean
}) {
  return (
    <div className={styles.tip}>
      {item.standard?.name && (
        <div className={styles.tipName}>{item.standard.name}</div>
      )}
      {item.standard?.customer && (
        <div className={styles.tipRow}>
          <span>客户</span>
          <b>{item.standard.customer}</b>
        </div>
      )}
      <div className={styles.tipHint}>
        {openable ? '点击在台账中打开' : '产品或模板已停用，台账里没有它'}
      </div>
    </div>
  )
}

/**
 * COA 批号检索：输入批号得到该批次登记过的全部模板记录，输入流水号得到唯一一条。
 *
 * 检索轴与下面的「产品/客户标准」正交——它跨产品、跨模板查同一份数据，
 * 所以单独一条检索带，不放进产品/模板的作用域里。
 */
export function CoaBatchLookupPanel({
  initialQuery = '',
  canIssue,
  onOpenRecord,
  onQueryCommit,
  onSaved,
}: {
  /** URL ?q= 恢复现场；只有首次挂载时生效。 */
  initialQuery?: string
  /** 没有出具权限只能看，不显示录入入口。 */
  canIssue: boolean
  /** 点「模板条」：切到该产品+模板并定位那一行。 */
  onOpenRecord: (item: CoaReportSearchItem) => void
  /** 检索词提交/清空时同步到页面 URL（可分享、可刷新）。 */
  onQueryCommit: (query: string | null) => void
  /** 按检验方法录入结果保存后：检索结果与台账的结果进度都变了，要刷新。 */
  onSaved: () => void
}) {
  const [draft, setDraft] = useState(initialQuery.trim())
  // 提交词与输入框分开：改输入不触发查询，回车/点查询才查
  const [submitted, setSubmitted] = useState(initialQuery.trim())
  // 正在录入检验结果的那个批号（null=弹窗关着）
  const [entry, setEntry] = useState<BatchGroup | null>(null)

  const resultQuery = useQuery({
    queryKey: ['qa', 'coa', 'report-search', submitted],
    queryFn: () => searchCoaReports(submitted),
    enabled: submitted.length > 0,
    // 检索只是台账的另一种看法：短时间内重复查走缓存，不必每次回车都打库
    staleTime: 10_000,
  })
  const data = submitted ? resultQuery.data : undefined

  const groups = useMemo<BatchGroup[]>(() => {
    const byBatch = new Map<string, BatchGroup>()
    for (const item of data?.items ?? []) {
      let group = byBatch.get(item.batch_no)
      if (!group) {
        group = { key: item.batch_no, batchNo: item.batch_no, items: [], products: [] }
        byBatch.set(item.batch_no, group)
      }
      group.items.push(item)
      if (item.product && !group.products.some((p) => p.id === item.product?.id)) {
        group.products.push(item.product)
      }
    }
    for (const group of byBatch.values()) {
      // 跨产品时按产品短码归拢，同一个模板体系的记录挨在一起（稳定排序不动组内原序）
      if (group.products.length > 1) {
        group.items.sort((a, b) =>
          (a.product?.code ?? '').localeCompare(b.product?.code ?? '')
        )
      }
    }
    return [...byBatch.values()]
  }, [data])

  const runSearch = (value: string) => {
    const keyword = value.trim()
    if (!keyword) {
      // 清空输入（含点清除图标）就是退回未检索状态
      setDraft('')
      setSubmitted('')
      onQueryCommit(null)
      return
    }
    setDraft(keyword)
    setSubmitted(keyword)
    onQueryCommit(keyword)
  }

  const clearResults = () => {
    setDraft('')
    setSubmitted('')
    onQueryCommit(null)
  }

  const fetching = resultQuery.isFetching && submitted.length > 0
  const failed = resultQuery.isError && submitted.length > 0
  const mode = data?.mode ?? 'none'
  const hasRecords = !!data && data.items.length > 0

  return (
    <section className={styles.lookup} role="search" aria-label="批号检索">
      <div className={styles.bar}>
        <label className={styles.label} htmlFor="coa-batch-lookup">
          批号检索
        </label>
        <div className={styles.field}>
          <Input.Search
            id="coa-batch-lookup"
            value={draft}
            placeholder="输入批号或流水号，回车查询"
            maxLength={64}
            allowClear
            // 自定义按钮只为关掉 antd 给两个汉字之间自动加的空白（「查 询」）
            enterButton={
              <Button type="primary" autoInsertSpace={false}>
                查询
              </Button>
            }
            loading={fetching}
            onChange={(event) => setDraft(event.target.value)}
            onSearch={runSearch}
            aria-label="批号或流水号"
          />
        </div>
        <p className={styles.hint}>
          跨全部产品与模板：批号查该批次出过的全部模板；流水号按品种各自编号，通常只出一条。
        </p>
      </div>

      {failed && (
        <div className={styles.stateRow} role="alert">
          <ExclamationCircleFilled className={styles.stateErrorIcon} />
          <span className={styles.stateText}>
            {resultQuery.error instanceof Error ? resultQuery.error.message : '检索失败'}
          </span>
          <Button
            size="small"
            onClick={() => {
              void resultQuery.refetch()
            }}
          >
            重试
          </Button>
        </div>
      )}

      {!failed && fetching && !data && (
        <div className={styles.stateRow}>
          <Spin size="small" />
          <span className={styles.stateText}>正在检索「{submitted}」…</span>
        </div>
      )}

      {!failed && data && (
        <div className={styles.results}>
          <div className={styles.resultsHead}>
            <span className={`${styles.modeChip} ${MODE_CHIP_CLASS[mode]}`}>
              {mode === 'none' ? '无记录' : MODE_LABEL[mode]}
            </span>
            {summaryText(data) && (
              <span className={styles.resultSummary} role="status">
                {summaryText(data)}
              </span>
            )}
            {data.truncated && (
              <span className={styles.truncated}>仅显示最近 {data.items.length} 条</span>
            )}
            <Button
              type="text"
              size="small"
              className={styles.clearBtn}
              onClick={clearResults}
            >
              清空结果
            </Button>
          </div>

          {!hasRecords ? (
            <div className={styles.empty}>
              <span className={styles.emptyIcon}>
                <FileSearchOutlined />
              </span>
              <div className={styles.emptyBody}>
                <p className={styles.emptyTitle}>
                  没有找到「{data.query}」的批号或流水号记录
                </p>
                <p className={styles.emptyHint}>
                  批号要和登记时完全一致；只输入批号的一部分也可以做相似匹配。
                </p>
              </div>
            </div>
          ) : (
            <div className={styles.groups}>
              {groups.map((group) => {
                const mfg = batchFact(group.items, (item) => item.mfg_date)
                const exp = batchFact(group.items, (item) => item.exp_date)
                return (
                  <article key={group.key} className={styles.group}>
                    <div className={styles.groupHead}>
                      <div className={styles.batchIdentity}>
                        <h3 className={styles.groupBatch}>{group.batchNo}</h3>
                        <span className={styles.groupProduct}>
                          {group.products.length === 0
                            ? '产品已删除'
                            : group.products.length === 1
                              ? `${group.products[0].code} ${group.products[0].name}`
                              : `${group.products.length} 个产品`}
                        </span>
                      </div>
                      {(mfg || exp) && (
                        <dl className={styles.batchFacts}>
                          {mfg && (
                            <div className={styles.batchFact}>
                              <dt>生产日期</dt>
                              <dd title={mfg.title}>{mfg.text}</dd>
                            </div>
                          )}
                          {exp && (
                            <div className={styles.batchFact}>
                              <dt>有效期至</dt>
                              <dd title={exp.title}>{exp.text}</dd>
                            </div>
                          )}
                        </dl>
                      )}
                      <span className={styles.groupCount}>
                        {group.items.length} 个模板
                      </span>
                      {/* 检验员的入口：只认批号，不必知道模板。
                          外面包一层放间距：antd 组件自身的样式压得过写在它上面的间距类 */}
                      {canIssue && (
                        <span className={styles.entryBtnWrap}>
                          <Button size="small" onClick={() => setEntry(group)}>
                            录入检验结果
                          </Button>
                        </span>
                      )}
                    </div>
                    <div className={styles.templates}>
                      {group.items.map((item) => {
                        const standard = item.standard
                        const openable =
                          !!standard &&
                          !!item.product &&
                          standard.is_active &&
                          item.product.is_active
                        return (
                          <Tooltip
                            key={item.id}
                            mouseEnterDelay={0.2}
                            title={
                              <TemplatePillTip item={item} openable={openable} />
                            }
                          >
                            {/* 禁用按钮不吃鼠标事件，用 span 包一层让提示还能出来 */}
                            <span className={styles.pillWrap}>
                              <button
                                type="button"
                                className={styles.pill}
                                disabled={!openable}
                                aria-label={`在台账中打开模板 ${
                                  standard?.code ?? ''
                                }`}
                                onClick={() => onOpenRecord(item)}
                              >
                                {group.products.length > 1 && (
                                  <span
                                    className={styles.pillProduct}
                                    title={item.product?.name ?? undefined}
                                  >
                                    {item.product?.code ?? '—'}
                                  </span>
                                )}
                                <span className={styles.pillCode}>
                                  {standard?.code ?? '模板已删除'}
                                </span>
                                {standard?.customer && (
                                  <span className={styles.pillCustomer}>
                                    {standard.customer}
                                  </span>
                                )}
                                {item.serial_no && (
                                  <span className={styles.pillFact}>
                                    <span className={styles.pillLabel}>流水号</span>
                                    {/* 按旧号也能查到这条记录（重开换过的号都代表这份 COA）：新旧号一起显示 */}
                                    <span className={styles.pillValue}>
                                      {(item.serial_nos ?? [item.serial_no]).join('、')}
                                    </span>
                                  </span>
                                )}
                                <span className={styles.pillFact}>
                                  <span className={styles.pillLabel}>结果</span>
                                  <span className={`${styles.pillValue} ${styles.pillProgress}`}>
                                    {item.value_count}
                                    <span className={styles.pillProgressTotal}>
                                      /{item.item_count}
                                    </span>
                                  </span>
                                </span>
                                <RightOutlined className={styles.pillChevron} />
                              </button>
                            </span>
                          </Tooltip>
                        )
                      })}
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </div>
      )}

      {entry && (
        <CoaMethodEntryModal
          key={entry.key}
          batchNo={entry.batchNo}
          productLabel={
            entry.products.length === 1
              ? `${entry.products[0].code} ${entry.products[0].name}`
              : undefined
          }
          onClose={() => setEntry(null)}
          onSaved={() => {
            setEntry(null)
            onSaved()
          }}
        />
      )}
    </section>
  )
}
