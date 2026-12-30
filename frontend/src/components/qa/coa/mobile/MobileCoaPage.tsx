'use client'

import { Suspense, useEffect, useId, useRef, useState } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'
import { useSearchParams } from 'next/navigation'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, ConfigProvider, Input, Spin } from 'antd'
import type { InputRef } from 'antd'
import {
  CheckCircleFilled,
  ExclamationCircleFilled,
  ExperimentOutlined,
  FileAddOutlined,
  FileTextOutlined,
  WarningFilled,
} from '@ant-design/icons'
import { AntdProvider } from '@/components/AntdProvider'
import { fetchCoaMethodItems, searchCoaReports, submitCoaMethodValues } from '@/lib/api/qa'
import type { CoaMethodRow, CoaMethodValueInput, CoaReportSearchItem } from '@/types/qa'
import type { CoaResultDraft } from '../coaResultDraft'
import { limitCountsText } from '../coaSpecLimit'
import { QaQueryProvider } from '../../QaQueryProvider'
import { RegisterForm } from './RegisterForm'
import { ResultSheet } from './ResultSheet'
import {
  batchCandidates,
  changedValues,
  clearDraft,
  limitCountsOf,
  readDraft,
  resultDraftOf,
  writeDraft,
} from './coaMobileModel'
import type { BatchCandidate } from './coaMobileModel'
import styles from './coaMobile.module.css'

type Tab = 'results' | 'register'

const TABS: { value: Tab; label: string }[] = [
  { value: 'results', label: '检验结果' },
  { value: 'register', label: '登记 COA' },
]

/** 输入批号时停手多久再查候选：继续输入就不查上一次的。 */
const SUGGEST_DEBOUNCE_MS = 300
/** 候选一次最多取多少条登记记录（按批号去重后会更少）。 */
const SUGGEST_LIMIT = 30

/**
 * 移动端 COA 填报页。批号是唯一的锚：检验员（只知道批号和数据）在「检验结果」录结果，
 * 接单员（知道批号和执行标准）在「登记 COA」登记，两人只靠批号对上。
 *
 * 这个页面在 (dashboard) 之外、经移动端网关暴露到外网：根布局不带 Provider，antd 与 React Query
 * 的上下文在这里自己包；读写只走 lib/api 直连（网关不放行 Server Action），接口在网关白名单里逐个放行。
 */
export function MobileCoaPage() {
  return (
    <AntdProvider>
      {/* 手机上输入框不小于 16px：再小 iOS 聚焦时会自动放大整页 */}
      <ConfigProvider theme={{ token: { fontSize: 16 } }}>
        <App>
          <QaQueryProvider>
            <Suspense fallback={null}>
              <MobileCoaContent />
            </Suspense>
          </QaQueryProvider>
        </App>
      </ConfigProvider>
    </AntdProvider>
  )
}

function MobileCoaContent() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const searchParams = useSearchParams()
  const batchInputId = useId()
  const baseId = useId()
  const [batch, setBatch] = useState(() => (searchParams.get('q') ?? '').trim())
  // 输入框里的文字与已查询的批号分开：改输入不触发查询，回车/点查询才查
  const [draft, setDraft] = useState(batch)
  const [tab, setTab] = useState<Tab>('results')
  // 本次改过的格：行的 code → 草稿（没改过的行由已登记的值派生，不镜像进 state）
  const [overrides, setOverrides] = useState<Record<string, CoaResultDraft>>(() => readDraft(batch))
  // 焦点在查询栏里（输入框或候选列表）：候选批号只在此时展开
  const [queryFocused, setQueryFocused] = useState(false)
  const batchInputRef = useRef<InputRef>(null)

  const searchQuery = useQuery({
    queryKey: ['qa', 'coa', 'report-search', batch],
    queryFn: () => searchCoaReports(batch),
    enabled: batch.length > 0,
    staleTime: 10_000,
  })
  // 后端查之前先归一批号（全角转半角、去零宽字符），精确命中时 mode=batch、带回这个批次的全部登记记录。
  // 别拿输入框原文自己去比：粘贴来的批号带着看不见的字符时比不上，会把已登记的批号当成没登记
  const searchData = searchQuery.isSuccess ? searchQuery.data : null
  const reports = searchData?.mode === 'batch' ? searchData.items : []
  const noRegistration = searchQuery.isSuccess && searchData?.mode !== 'batch'
  // 查的批号没有登记、但有相近批号（输了几位就点了查询）：把它们列出来让人直接点
  const nearby =
    noRegistration && searchData ? batchCandidates(searchData.items, searchData.query) : []

  // 输入批号时的候选：复用批号检索的相似匹配，停手后再查；与当前批号相同就不必再列
  const suggestKeyword = draft.trim()
  const suggestQuery = useQuery({
    queryKey: ['qa', 'coa', 'report-search', 'suggest', suggestKeyword],
    queryFn: async ({ signal }) => {
      await pause(SUGGEST_DEBOUNCE_MS, signal)
      return searchCoaReports(suggestKeyword, SUGGEST_LIMIT)
    },
    enabled: queryFocused && suggestKeyword.length > 0 && suggestKeyword !== batch,
    staleTime: 60_000,
  })
  const suggestOpen = queryFocused && suggestKeyword.length > 0 && suggestKeyword !== batch
  const candidates = suggestQuery.isSuccess
    ? batchCandidates(suggestQuery.data.items, suggestQuery.data.query)
    : []

  const itemsQuery = useQuery({
    queryKey: ['qa', 'coa', 'method-items', batch],
    queryFn: () => fetchCoaMethodItems(batch),
    // 先等批号检索出登记记录：没有登记时没有项目可读，不必请求（否则后端对空批号回 404）
    enabled: batch.length > 0 && searchQuery.isSuccess && reports.length > 0,
  })

  // 草稿随改随存：飞书 WebView 被回收后重开，这个批号已填的值还在（保存成功时清掉）
  useEffect(() => {
    if (batch) writeDraft(batch, overrides)
  }, [batch, overrides])

  const rows: CoaMethodRow[] = itemsQuery.isSuccess ? itemsQuery.data.rows : []
  const registeredIds = new Set(reports.map((report) => report.standard_id))
  const sheetReady = itemsQuery.isSuccess && rows.length > 0
  const draftOf = (row: CoaMethodRow) => resultDraftOf(row, overrides)
  const filled = rows.filter((row) => draftOf(row).raw.trim() !== '').length
  const touched = changedValues(rows, overrides).length
  const limitTally = limitCountsOf(rows, overrides)
  const limitWarning = limitCountsText(limitTally)
  const showResultFooter = tab === 'results' && sheetReady

  const productNames = Array.from(
    new Set(
      reports
        .map((report) => report.product?.name)
        .filter((name): name is string => Boolean(name)),
    ),
  )
  const mastheadText = !batch
    ? '检验员录检测结果，接单员登记执行标准。'
    : searchQuery.isPending
      ? '正在查找这个批号的登记记录…'
      : searchQuery.isError
        ? '没能读取登记记录，可以在下方重试。'
        : reports.length === 0
          ? nearby.length > 0
            ? '没有这个批号的登记，下面列出了相近的批号。'
            : '这个批号还没有登记 COA，可以先登记一份执行标准。'
          : `已登记 ${reports.length} 份 COA${
              productNames.length > 0 ? ` · ${productNames.join('、')}` : ''
            }`

  const runSearch = (raw: string) => {
    const next = raw.trim()
    setDraft(next)
    if (next === batch) return
    setBatch(next)
    setOverrides(readDraft(next))
    // 上次查的批号留在地址栏里，重开页面自动恢复；相对地址，带不带入口前缀都对
    window.history.replaceState(
      null,
      '',
      next ? `?q=${encodeURIComponent(next)}` : window.location.pathname,
    )
  }

  // 点候选批号：定批并收起手机键盘（键盘开着时候选列表和输入框争可视区）
  const pickBatch = (candidate: string) => {
    batchInputRef.current?.blur()
    runSearch(candidate)
  }

  const save = useMutation({
    // 批号跟着变量走：保存进行中换了批号，回调仍作用在提交时的那个批号上
    mutationFn: (args: { batch: string; values: CoaMethodValueInput[]; tally: string }) =>
      submitCoaMethodValues({ batch_no: args.batch, values: args.values }),
    onSuccess: async (result, args) => {
      const done = `已写入 ${result.reports} 个模板的 ${args.values.length} 项结果`
      // 越界只提醒不拦：存完了再点名有几项超出标准限度
      if (args.tally) message.warning(`${done}，${args.tally}`)
      else message.success(done)
      // 等列表拿到服务端的新值再清草稿：先清的话，刷新回来之前输入框会先显示旧值
      await Promise.all([
        // 检索缓存整体作废：批号的登记清单和输入时的候选（已登记份数）都要跟着变
        queryClient.invalidateQueries({ queryKey: ['qa', 'coa', 'report-search'] }),
        queryClient.invalidateQueries({ queryKey: ['qa', 'coa', 'method-items', args.batch] }),
      ])
      clearDraft(args.batch)
      // 已经换了批号：现在的草稿是别的批号的，不动
      if (batch === args.batch) setOverrides({})
    },
    onError: (error) =>
      message.error(error instanceof Error ? error.message : '保存失败，请稍后重试'),
  })

  const handleSave = () => {
    const values = changedValues(rows, overrides)
    if (values.length === 0) {
      message.warning('本次没有改动，无需保存')
      return
    }
    save.mutate({ batch, values, tally: limitWarning })
  }

  return (
    <div className={styles.page}>
      <div className={styles.queryDock}>
        <div
          className={styles.searchWrap}
          onFocus={() => setQueryFocused(true)}
          onBlur={(event) => {
            // 焦点还留在查询栏里（输入框 ↔ 候选列表之间）就不收起
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setQueryFocused(false)
            }
          }}
        >
          <search aria-label="按批号查询 COA">
            <form
              className={styles.searchForm}
              onSubmit={(event) => {
                event.preventDefault()
                runSearch(draft)
              }}
            >
              <label className={styles.batchLabel} htmlFor={batchInputId}>
                批号
              </label>
              <div className={styles.searchField}>
                <Input
                  ref={batchInputRef}
                  id={batchInputId}
                  className={styles.batchInput}
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  placeholder="输入批号，支持模糊"
                  enterKeyHint="search"
                  autoComplete="off"
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  maxLength={64}
                  allowClear
                  disabled={save.isPending}
                  role="combobox"
                  aria-autocomplete="list"
                  aria-expanded={suggestOpen}
                  aria-controls={suggestOpen ? `${baseId}-suggest` : undefined}
                  onKeyDown={(event) => {
                    // Esc 收起候选：手机上没有 Esc，走「点别处失焦」
                    if (event.key === 'Escape') batchInputRef.current?.blur()
                  }}
                />
              </div>
              <button
                className={styles.searchButton}
                type="submit"
                disabled={save.isPending}
              >
                查询
              </button>
            </form>
          </search>
          {suggestOpen && (
            <div
              className={styles.suggest}
              id={`${baseId}-suggest`}
              role="listbox"
              aria-label="候选批号"
              // 点候选时不让输入框失焦：失焦会先收起列表，点击就落空了
              onPointerDown={(event) => event.preventDefault()}
            >
              {suggestQuery.isPending && (
                <div className={styles.suggestHint}>正在查找相近的批号…</div>
              )}
              {suggestQuery.isError && (
                <div className={styles.suggestHint}>查找失败，可以继续输入后点「查询」</div>
              )}
              {suggestQuery.isSuccess && candidates.length === 0 && (
                <div className={styles.suggestHint}>没有相近的批号</div>
              )}
              <CandidateList candidates={candidates} onPick={pickBatch} asOptions />
              {candidates.length > 0 && suggestQuery.data?.truncated && (
                <div className={styles.suggestHint}>只列出前面的几个，继续输入可以缩小范围</div>
              )}
            </div>
          )}
        </div>
      </div>

      <header className={styles.masthead}>
        <div className={styles.mastheadTop}>
          <span className={styles.brand}>
            <span className={styles.brandMark} aria-hidden="true" />
            COA 填报
          </span>
          <span className={styles.mastheadDots} aria-hidden="true">
            <span className={`${styles.dot} ${styles.dotMint}`} />
            <span className={`${styles.dot} ${styles.dotPeach}`} />
            <span className={`${styles.dot} ${styles.dotLavender}`} />
          </span>
        </div>
        {batch ? (
          <>
            <p className={styles.mastheadKicker}>当前批号</p>
            <h1 className={styles.mastheadTitle}>{batch}</h1>
          </>
        ) : (
          <h1 className={styles.mastheadTitle}>输入批号开始</h1>
        )}
        <p className={styles.mastheadText}>{mastheadText}</p>
      </header>

      <main className={`${styles.body} ${showResultFooter ? styles.bodyWithBar : ''}`}>
        {!batch && (
          <section className={styles.guide} aria-labelledby={`${baseId}-guide-title`}>
            <h2 className={styles.guideTitle} id={`${baseId}-guide-title`}>
              批号是唯一入口
            </h2>
            <p className={styles.guideText}>
              一个批号可以登记多份 COA。先查批号，再按自己的角色操作。
            </p>
            <ul className={styles.guideList}>
              <li className={styles.guideItem}>
                <span
                  className={`${styles.guideIcon} ${styles.guideIconMint}`}
                  aria-hidden="true"
                >
                  <ExperimentOutlined />
                </span>
                <div className={styles.guideBody}>
                  <div className={styles.guideHead}>
                    <span className={styles.guideName}>填检测结果</span>
                    <span className={`${styles.guideRole} ${styles.guideRoleMint}`}>检验员</span>
                  </div>
                  <p className={styles.guideDesc}>
                    按检验方法 SOP 找到对应项目，同一项目只填一次，各模板同步。
                  </p>
                </div>
              </li>
              <li className={styles.guideItem}>
                <span
                  className={`${styles.guideIcon} ${styles.guideIconPeach}`}
                  aria-hidden="true"
                >
                  <FileAddOutlined />
                </span>
                <div className={styles.guideBody}>
                  <div className={styles.guideHead}>
                    <span className={styles.guideName}>登记 COA</span>
                    <span className={`${styles.guideRole} ${styles.guideRolePeach}`}>接单员</span>
                  </div>
                  <p className={styles.guideDesc}>
                    选择该批次要出的执行标准，填写批次信息即可登记。
                  </p>
                </div>
              </li>
            </ul>
          </section>
        )}

        {batch && searchQuery.isPending && (
          <div className={styles.loadingCard} role="status">
            <Spin size="small" aria-hidden="true" />
            <span>
              正在查找批号 <b>{batch}</b> 的登记…
            </span>
          </div>
        )}
        {batch && searchQuery.isError && (
          <StateCard
            tone="error"
            icon={<ExclamationCircleFilled />}
            title="没能查找这个批号"
            action={
              <Button onClick={() => void searchQuery.refetch()}>重试</Button>
            }
          >
            {errorText(searchQuery.error, '查找失败，请稍后重试')}
          </StateCard>
        )}

        {batch && searchQuery.isSuccess && (
          <>
            {reports.length > 0 && <Registrations reports={reports} />}

            <div className={styles.tabsWrap}>
              <SheetTabs value={tab} onChange={setTab} baseId={baseId} />
            </div>

            <div
              className={styles.tabPanel}
              role="tabpanel"
              id={`${baseId}-panel`}
              aria-labelledby={`${baseId}-tab-${tab}`}
            >
              {tab === 'register' && (
                <RegisterForm
                  key={batch}
                  batchNo={batch}
                  registeredStandardIds={registeredIds}
                  onRegistered={() => setTab('results')}
                />
              )}

              {tab === 'results' && noRegistration && (
                <StateCard
                  icon={<FileAddOutlined />}
                  title={`批号 ${batch} 还没有登记 COA`}
                  extra={
                    nearby.length > 0 && (
                      <>
                        <p className={styles.nearbyLabel}>你要找的可能是：</p>
                        <CandidateList candidates={nearby} onPick={pickBatch} />
                      </>
                    )
                  }
                  action={
                    <Button
                      className={styles.stateButton}
                      type="primary"
                      size="large"
                      onClick={() => setTab('register')}
                    >
                      登记 COA
                    </Button>
                  }
                >
                  {nearby.length > 0
                    ? '没有这个批号的登记记录。'
                    : '接单员先登记这个批号要出的执行标准，检验员才能录结果。'}
                </StateCard>
              )}

              {tab === 'results' && !noRegistration && itemsQuery.isPending && (
                <SheetSkeleton />
              )}
              {tab === 'results' && !noRegistration && itemsQuery.isError && (
                <StateCard
                  tone="error"
                  icon={<ExclamationCircleFilled />}
                  title="没能读取检测项目"
                  action={<Button onClick={() => void itemsQuery.refetch()}>重试</Button>}
                >
                  {errorText(itemsQuery.error, '读取检测项目失败，请稍后重试')}
                </StateCard>
              )}
              {tab === 'results' &&
                !noRegistration &&
                itemsQuery.isSuccess &&
                rows.length === 0 && (
                  <StateCard
                    icon={<FileTextOutlined />}
                    title="模板里还没有检测项目"
                  >
                    先在电脑端的客户标准配置里给这些模板录入检测项目，再来填结果。
                  </StateCard>
                )}
              {tab === 'results' && sheetReady && (
                <ResultSheet
                  rows={rows}
                  templateCount={itemsQuery.data.reports.length}
                  overrides={overrides}
                  onDraftChange={(code, next) =>
                    setOverrides((current) => ({ ...current, [code]: next }))
                  }
                  saving={save.isPending}
                />
              )}
            </div>
          </>
        )}
      </main>

      {showResultFooter && (
        <footer className={styles.actionBar}>
          <div className={styles.footerInfo}>
            <span className={styles.filled}>
              已填 <b>{filled}</b> / {rows.length}
            </span>
            {limitWarning ? (
              <span className={`${styles.footerSub} ${styles.footerSubWarn}`}>
                <WarningFilled aria-hidden="true" />
                {limitWarning}
              </span>
            ) : (
              <span className={styles.footerSub}>
                {touched > 0 ? `本次改动 ${touched} 项，草稿已保留` : '保存时只提交本次改动'}
              </span>
            )}
          </div>
          <Button
            className={styles.footerButton}
            type="primary"
            size="large"
            htmlType="button"
            loading={save.isPending}
            disabled={touched === 0}
            onClick={handleSave}
          >
            保存结果
          </Button>
        </footer>
      )}
    </div>
  )
}

/** 两个页签：pill 样式，支持左右方向键切换（选择跟随焦点）。 */
function SheetTabs({
  value,
  onChange,
  baseId,
}: {
  value: Tab
  onChange: (tab: Tab) => void
  baseId: string
}) {
  const refs = useRef<Array<HTMLButtonElement | null>>([])

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIndex: number | null = null
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (index + 1) % TABS.length
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (index - 1 + TABS.length) % TABS.length
    } else if (event.key === 'Home') {
      nextIndex = 0
    } else if (event.key === 'End') {
      nextIndex = TABS.length - 1
    }
    if (nextIndex === null) return
    event.preventDefault()
    onChange(TABS[nextIndex].value)
    refs.current[nextIndex]?.focus()
  }

  return (
    <div className={styles.tabs} role="tablist" aria-label="填报类型">
      {TABS.map((item, index) => {
        const selected = item.value === value
        return (
          <button
            key={item.value}
            ref={(node) => {
              refs.current[index] = node
            }}
            id={`${baseId}-tab-${item.value}`}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={`${baseId}-panel`}
            tabIndex={selected ? 0 : -1}
            className={selected ? `${styles.tab} ${styles.tabActive}` : styles.tab}
            onClick={() => onChange(item.value)}
            onKeyDown={(event) => handleKeyDown(event, index)}
          >
            {item.label}
          </button>
        )
      })}
    </div>
  )
}

/** 这个批号已登记的 COA：哪份模板、填了多少、是否填齐。 */
function Registrations({ reports }: { reports: CoaReportSearchItem[] }) {
  const productNames = Array.from(
    new Set(
      reports
        .map((report) => report.product?.name)
        .filter((name): name is string => Boolean(name)),
    ),
  )
  const heading =
    productNames.length === 1
      ? productNames[0]
      : productNames.length > 1
        ? '已登记的产品'
        : '已登记的 COA'

  return (
    <section className={styles.registrations} aria-label="已登记的 COA">
      <div className={styles.sectionHead}>
        <h2 className={styles.sectionTitle}>{heading}</h2>
        <span className={styles.sectionMeta}>已登记 {reports.length} 份</span>
      </div>
      <ul className={styles.regList}>
        {reports.map((report) => {
          const done = report.item_count > 0 && report.value_count >= report.item_count
          const noItems = report.item_count === 0
          const pct = noItems
            ? 0
            : Math.min(100, Math.round((report.value_count / report.item_count) * 100))
          const code = report.standard?.code ?? '模板已删除'
          const subtitle = [report.product?.name, report.standard?.name]
            .filter(Boolean)
            .join(' · ') || (report.product ? '' : '产品或模板已删除')

          return (
            <li key={report.id} className={styles.regCard}>
              <div className={styles.regTop}>
                <div className={styles.regMain}>
                  <span className={styles.regCode}>{code}</span>
                  {subtitle && <span className={styles.regName}>{subtitle}</span>}
                </div>
                <span
                  className={`${styles.statusPill} ${
                    done ? styles.statusDone : styles.statusPending
                  }`}
                >
                  {done && <CheckCircleFilled aria-hidden="true" />}
                  {done ? '已填齐' : noItems ? '无检测项目' : '待录入'}
                </span>
              </div>
              {noItems ? (
                <span className={styles.progressText}>模板里还没有检测项目</span>
              ) : (
                <div className={styles.regProgressRow}>
                  <div
                    className={styles.progressTrack}
                    role="progressbar"
                    aria-label={`${code} 结果填写进度`}
                    aria-valuemin={0}
                    aria-valuemax={report.item_count}
                    aria-valuenow={Math.min(report.value_count, report.item_count)}
                  >
                    <span
                      className={`${styles.progressFill} ${
                        done ? styles.progressFillDone : ''
                      }`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  <span className={styles.progressText}>
                    已填 {report.value_count} / {report.item_count}
                  </span>
                </div>
              )}
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function StateCard({
  tone = 'neutral',
  icon,
  title,
  action,
  extra,
  children,
}: {
  tone?: 'neutral' | 'error'
  icon: ReactNode
  title: string
  action?: ReactNode
  /** 说明文字之后的补充内容（如相近批号列表） */
  extra?: ReactNode
  children: ReactNode
}) {
  return (
    <section
      className={`${styles.stateCard} ${tone === 'error' ? styles.stateCardError : ''}`}
      role={tone === 'error' ? 'alert' : undefined}
    >
      <span className={styles.stateIcon} aria-hidden="true">
        {icon}
      </span>
      <h2 className={styles.stateTitle}>{title}</h2>
      <p className={styles.stateText}>{children}</p>
      {extra}
      {action && <div className={styles.stateAction}>{action}</div>}
    </section>
  )
}

/** 候选批号列表：输入框下的下拉（asOptions，配合外层 listbox）和空态里的「相近的批号」共用行样式。 */
function CandidateList({
  candidates,
  onPick,
  asOptions = false,
}: {
  candidates: BatchCandidate[]
  onPick: (batchNo: string) => void
  asOptions?: boolean
}) {
  return (
    <ul
      className={asOptions ? styles.suggestList : styles.nearby}
      role={asOptions ? 'presentation' : undefined}
      aria-label={asOptions ? undefined : '相近的批号'}
    >
      {candidates.map((candidate) => (
        <li
          key={candidate.batchNo}
          className={asOptions ? undefined : styles.nearbyItem}
          role={asOptions ? 'presentation' : undefined}
        >
          <button
            type="button"
            className={styles.suggestRow}
            role={asOptions ? 'option' : undefined}
            aria-selected={asOptions ? false : undefined}
            onClick={() => onPick(candidate.batchNo)}
          >
            <span className={styles.suggestMain}>
              <span className={styles.suggestBatch}>{candidate.batchNo}</span>
              {candidate.productName && (
                <span className={styles.suggestProduct}>{candidate.productName}</span>
              )}
            </span>
            <span className={styles.suggestCount}>已登记 {candidate.reports} 份</span>
          </button>
        </li>
      ))}
    </ul>
  )
}

/** 停手一段时间再查；期间关键词变了（signal 中止）就不再查。 */
function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    const timer = window.setTimeout(resolve, ms)
    signal.addEventListener('abort', () => window.clearTimeout(timer), { once: true })
  })
}

function SheetSkeleton() {
  return (
    <div className={styles.skeletonSheet} role="status">
      <span className={styles.srOnly}>正在读取检测项目…</span>
      <div className={styles.skeletonRow} aria-hidden="true">
        <div className={`${styles.skeletonBlock} ${styles.skeletonTitle}`} />
        <div className={`${styles.skeletonBlock} ${styles.skeletonMeta}`} />
      </div>
      {[0, 1, 2].map((item) => (
        <div key={item} className={styles.skeletonRow} aria-hidden="true">
          <div className={`${styles.skeletonBlock} ${styles.skeletonLabel}`} />
          <div className={`${styles.skeletonBlock} ${styles.skeletonInput}`} />
        </div>
      ))}
    </div>
  )
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}
