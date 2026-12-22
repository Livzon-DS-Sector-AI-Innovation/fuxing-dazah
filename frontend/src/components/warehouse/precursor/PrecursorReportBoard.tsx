'use client'

import { useQuery } from '@tanstack/react-query'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Alert, App, Button, DatePicker, Dropdown, Segmented, Skeleton } from 'antd'
import type { MenuProps } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import {
  CalendarDays,
  Check,
  ChevronDown,
  Download,
  FileSpreadsheet,
  RefreshCw,
  Settings2,
} from 'lucide-react'
import { exportPrecursorReport, fetchPrecursorConfig, fetchPrecursorReport } from '@/lib/api/warehouse'
import { EmptyGuide, PageHeader } from '@/components/warehouse/ui-kit'
import {
  PRECURSOR_DATE_FORMAT,
  PRECURSOR_EXPORT_LABEL,
  PRECURSOR_SHEETS,
  buildPrecursorSheetPath,
} from '@/types/warehouse-precursor'
import type {
  PrecursorExportSheet,
  PrecursorReport,
  PrecursorSheetKey,
  PrecursorSignReminder,
} from '@/types/warehouse-precursor'
import { PrecursorStockSummary } from './PrecursorStockSummary'
import { BalanceSheet, InboundSheet, OutboundSheet } from './PrecursorSheets'
import {
  saveGeneratedReport,
  touchSavedPeriod,
  useHydrated,
  useRememberedPrecursorPeriod,
  useSavedPrecursorReport,
} from './savedReports'

type Period = [Dayjs, Dayjs]

const SHEET_KEYS: PrecursorSheetKey[] = ['inbound', 'outbound', 'balance']

/** 生成当月平衡表后发出的签字提醒：通知了谁、哪些人发不到 */
function SignReminderNotice({ reminder }: { reminder: PrecursorSignReminder }) {
  const missed = reminder.unreachable
  return (
    <Alert
      type={missed.length > 0 || reminder.dry_run ? 'warning' : 'success'}
      showIcon
      className="mb-3"
        title={
          reminder.dry_run
            ? `已生成 ${reminder.month} 月度平衡表的签字提醒名单（演练模式，未真正发送）`
            : reminder.recipients > 0
              ? `已通知 ${reminder.recipients} 人去飞书月度平衡表在线签字`
              : `${reminder.month} 平衡表有 ${reminder.unsigned} 处待签字，但都通知不到人`
        }
      description={
        <ul className="m-0 list-disc space-y-1 pl-5">
          {reminder.recipients > 0 && (
            <li>
              {reminder.month} 平衡表共 {reminder.unsigned} 处待签（仓管员、领料人、使用人）；
              已在飞书表里签过名的地方不再提醒。
            </li>
          )}
          {reminder.dry_run && (
            <li>当前为演练模式（仓储通知总闸未打开）：提醒只记录日志，没有真正发给任何人。</li>
          )}
          {missed.length > 0 && (
            <li>
              以下 {missed.length} 人在飞书表的人员列里没选成人员、取不到账号，未能通知：
              {missed.join('、')}，请手动转告。
            </li>
          )}
        </ul>
      }
    />
  )
}

/** URL 上的 ?start=&end= → 时间段；缺项或格式不对视为没指定 */
function parsePeriod(start?: string, end?: string): Period | null {
  if (!start || !end) return null
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !/^\d{4}-\d{2}-\d{2}$/.test(end)) return null
  const from = dayjs(start)
  const to = dayjs(end)
  if (!from.isValid() || !to.isValid() || from.isAfter(to)) return null
  return [from, to]
}

/** 上个整月：月度报表最常用的默认时间段 */
function lastWholeMonth(): Period {
  const firstOfThisMonth = dayjs().startOf('month')
  return [firstOfThisMonth.subtract(1, 'month'), firstOfThisMonth.subtract(1, 'day')]
}

/** 报表纸右上角的日期：整月写截止日，非整月写起止 */
function paperDate(report: PrecursorReport): string {
  const end = dayjs(report.end_date).format('YYYY年M月D日')
  if (report.is_whole_month) return end
  return `${dayjs(report.start_date).format('YYYY年M月D日')} — ${end}`
}

/** 时间段选择 + 生成。草稿态与 URL 解耦；URL 时间段变化时由父级用 key 重置 */
function PeriodControls({
  initial,
  generating,
  disabled,
  onGenerate,
}: {
  initial: Period | null
  generating: boolean
  disabled: boolean
  onGenerate: (range: Period) => void
}) {
  const [draft, setDraft] = useState<Period | null>(initial)
  return (
    <>
      <DatePicker.RangePicker
        value={draft}
        allowClear={false}
        disabledDate={(current) => current.isAfter(dayjs(), 'day')}
        presets={[
          { label: '本月', value: [dayjs().startOf('month'), dayjs()] },
          { label: '上月', value: lastWholeMonth() },
          { label: '近 30 天', value: [dayjs().subtract(29, 'day'), dayjs()] },
        ]}
        onChange={(value) => setDraft(value?.[0] && value?.[1] ? [value[0], value[1]] : null)}
      />
      <Button
        type="primary"
        icon={<CalendarDays size={14} />}
        disabled={disabled || !draft}
        loading={generating}
        onClick={() => draft && onGenerate(draft)}
      >
        生成
      </Button>
    </>
  )
}

function BoardSkeleton() {
  return (
    <div className="rounded-xl border border-[var(--color-hairline)] bg-white px-6 py-6">
      <Skeleton
        active
        title={{ width: '45%', style: { margin: '0 auto' } }}
        paragraph={{ rows: 12 }}
      />
    </div>
  )
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '请稍后重试'
}

/**
 * 易制毒三表共用看板。
 *
 * 点「生成」= 读飞书：入库表 / 出库表按时间段列出流水，平衡表取飞书「月度平衡表」对应
 * 月份的数据（平台不计算）。结果按时间段保存在本浏览器；之后刷新页面、从菜单重新进入、
 * 在三张表之间切换，都直接显示保存的结果，不再重读飞书（要最新数据点「重新生成」）。
 * URL 上带时间段（?start=&end=）且该时间段还没保存过时，打开即自动生成；没带（从菜单
 * 进入）时跳到最近查看的时间段，入库表 / 出库表 / 平衡表因此保持在同一时段。
 */
export function PrecursorReportBoard({
  sheet,
  startDate,
  endDate,
}: {
  sheet: PrecursorSheetKey
  startDate?: string
  endDate?: string
}) {
  const router = useRouter()
  const { message } = App.useApp()
  const meta = PRECURSOR_SHEETS[sheet]
  const hydrated = useHydrated()

  // URL 明确指定的时间段（分享的链接 / 刚点过「生成」）
  const urlPeriod = parsePeriod(startDate, endDate)
  const urlStart = urlPeriod ? urlPeriod[0].format(PRECURSOR_DATE_FORMAT) : undefined
  const urlEnd = urlPeriod ? urlPeriod[1].format(PRECURSOR_DATE_FORMAT) : undefined
  // 点过「生成」的结果按时间段存在本浏览器；URL 没指定时就显示最近查看的
  const saved = useSavedPrecursorReport(urlStart, urlEnd)
  const remembered = useRememberedPrecursorPeriod()
  const shownPeriod = urlPeriod ?? parsePeriod(saved?.report.start_date, saved?.report.end_date)
  const shownStart = shownPeriod ? shownPeriod[0].format(PRECURSOR_DATE_FORMAT) : undefined
  const shownEnd = shownPeriod ? shownPeriod[1].format(PRECURSOR_DATE_FORMAT) : undefined

  // 三张表保持在同一时段：正在看的时间段记为「最近查看」，从菜单进入另外两张表时默认显示它
  useEffect(() => {
    if (shownStart && shownEnd) touchSavedPeriod(shownStart, shownEnd)
  }, [shownStart, shownEnd])

  // URL 没带时间段（从菜单进入）：把最近查看的时间段补到 URL 上。已保存的直接显示；
  // 没保存的（当时没存上 / 已被清理）按 URL 自动生成——三张表因此都跳到同一时段
  const hasUrlPeriod = urlPeriod !== null
  useEffect(() => {
    if (hydrated && !hasUrlPeriod && remembered) {
      router.replace(buildPrecursorSheetPath(sheet, remembered[0], remembered[1]))
    }
  }, [hydrated, hasUrlPeriod, remembered, sheet, router])

  const configQuery = useQuery({
    queryKey: ['warehouse', 'precursor', 'config'],
    queryFn: fetchPrecursorConfig,
  })
  // 明确未配置时不生成；配置状态本身没查到（接口失败）时放行，由报表接口回报具体错误
  const configured = configQuery.data?.configured !== false
  const configSettled = configQuery.data !== undefined || configQuery.isError

  const reportQuery = useQuery({
    queryKey: ['warehouse', 'precursor', 'report', shownStart, shownEnd],
    queryFn: async () => {
      const data = await fetchPrecursorReport(shownStart ?? '', shownEnd ?? '')
      if (!saveGeneratedReport(data)) {
        message.warning('报表没能保存到本浏览器（存储空间不足或被禁用），刷新后需要重新生成')
      }
      return data
    },
    // 已保存的直接用；只有 URL 明确要一个还没保存过的时间段、且坐标确认已配置时才自动读飞书生成
    enabled: hydrated && urlPeriod !== null && !saved && configSettled && configured,
    initialData: saved?.report,
    initialDataUpdatedAt: saved?.savedAt,
    // 保存的结果不自动重取：要最新数据点「重新生成」
    staleTime: Infinity,
    gcTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const report = reportQuery.data
  const generating = configured && reportQuery.isFetching
  // 当前显示的这份就是本地保存的那份（生成时间一致）
  const persisted = !!saved && !!report && saved.report.generated_at === report.generated_at
  const [exporting, setExporting] = useState<PrecursorExportSheet | null>(null)

  const regenerate = () => {
    if (configured && shownPeriod) void reportQuery.refetch()
  }

  const generate = (range: Period) => {
    const start = range[0].format(PRECURSOR_DATE_FORMAT)
    const end = range[1].format(PRECURSOR_DATE_FORMAT)
    // 时间段没变 → 重新读飞书；变了 → 写进 URL，页面带着新时间段重新进入
    if (start === shownStart && end === shownEnd) {
      regenerate()
      return
    }
    router.push(buildPrecursorSheetPath(sheet, start, end))
  }

  const switchSheet = (next: PrecursorSheetKey) => {
    router.replace(buildPrecursorSheetPath(next, shownStart, shownEnd))
  }

  const exportSheet = async (target: PrecursorExportSheet) => {
    if (!report) return
    // 跨域请求读不到响应头里的文件名，备用名按后端 export_filename 的规则拼（整月 YYYY-MM，否则起止日期）
    const fallbackName = `易制毒${PRECURSOR_EXPORT_LABEL[target]}-${report.period_label}.xlsx`
    setExporting(target)
    try {
      const name = await exportPrecursorReport(report, target, fallbackName)
      message.success(`已导出 ${name}`)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '导出失败')
    } finally {
      setExporting(null)
    }
  }

  const exportMenu: MenuProps = {
    items: [
      {
        key: sheet,
        icon: <FileSpreadsheet size={14} />,
        label: `导出当前表（${meta.label}）`,
      },
      {
        key: 'all',
        icon: <Download size={14} />,
        label: '导出三表（入库表 + 出库表 + 平衡表 + 现存量）',
      },
    ],
    onClick: ({ key }) => void exportSheet(key as PrecursorExportSheet),
  }

  let body: ReactNode
  if (!hydrated) {
    // 首帧与服务端渲染保持一致（此时还不知道本地有没有保存的结果），挂载后立刻切过去
    body = <BoardSkeleton />
  } else if (!shownPeriod) {
    body = configured ? (
      <div className="rounded-xl border border-[var(--color-hairline)] bg-white">
        <EmptyGuide
          icon={<FileSpreadsheet size={22} />}
            title="选择时间段后点击「生成」"
            description="系统会读取飞书的易制毒入库表、出库表和月度平衡表，按时间段生成；生成结果保存在本浏览器，刷新或切换页面不会丢失。"
        />
      </div>
    ) : null
  } else if (!report) {
    // 坐标未配置时只留上方的配置提示，不再叠加一条生成失败
    body = !configured ? null : reportQuery.error ? (
      <Alert
        type="error"
        showIcon
        title="生成失败"
        description={errorText(reportQuery.error)}
        action={
          <Button size="small" onClick={regenerate}>
            重试
          </Button>
        }
      />
    ) : (
      <BoardSkeleton />
    )
  } else {
    const dateText = paperDate(report)
    body = (
      <>
        {reportQuery.error && (
          <Alert
            type="error"
            showIcon
            className="mb-3"
            title="重新生成失败，当前显示的仍是上次生成的结果"
            description={errorText(reportQuery.error)}
            action={
              <Button size="small" onClick={regenerate}>
                重试
              </Button>
            }
          />
        )}
        {report.sign_reminder && <SignReminderNotice reminder={report.sign_reminder} />}
        {report.warnings.length > 0 && (
          <Alert
            type="warning"
            showIcon
            className="mb-3"
            title={`数据提示（${report.warnings.length} 项，请核对飞书原始记录）`}
            description={
              <ul className="m-0 list-disc space-y-1 pl-5">
                {report.warnings.map((warning) => (
                  <li key={warning.code}>
                    {warning.message} × {warning.count}
                    {warning.samples.length > 0 && (
                      <span className="text-[var(--color-steel)]">：{warning.samples.join('；')}</span>
                    )}
                  </li>
                ))}
              </ul>
            }
          />
        )}
        {sheet === 'inbound' && <InboundSheet report={report} dateText={dateText} />}
        {sheet === 'outbound' && <OutboundSheet report={report} dateText={dateText} />}
        {sheet === 'balance' && (
          <div className="space-y-4">
            {!report.is_whole_month && (
              <Alert
                type="info"
                showIcon
                title={`平衡表按整月读取飞书月度平衡表：${report.balance_months.join('、')}`}
                description="入库表 / 出库表 / 现存量仍按所选时间段列出。"
              />
            )}
            <BalanceSheet report={report} dateText={dateText} />
            <PrecursorStockSummary report={report} />
          </div>
        )}
      </>
    )
  }

  return (
    <div>
      <PageHeader
        breadcrumb={['仓储管理', '易制毒', meta.label]}
        title={meta.label}
        description="读取飞书入库表 / 出库表按时间段列出；平衡表直接读飞书月度平衡表（按整月），平台不计算。结果保存在本浏览器，刷新不丢失；证号前带 * 表示当月购买当月使用"
        actions={
          <>
            <PeriodControls
              key={shownStart && shownEnd ? `${shownStart}_${shownEnd}` : 'empty'}
              initial={shownPeriod ?? lastWholeMonth()}
              generating={generating}
              disabled={!configured}
              onGenerate={generate}
            />
            <Button
              icon={<RefreshCw size={14} />}
              disabled={!configured || !shownPeriod || !report}
              loading={generating}
              onClick={regenerate}
            >
              重新生成
            </Button>
            <Dropdown menu={exportMenu} trigger={['click']} disabled={!report}>
              <Button icon={<Download size={14} />} loading={exporting !== null}>
                导出
                <ChevronDown size={12} />
              </Button>
            </Dropdown>
          </>
        }
      />

      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <Segmented
          value={sheet}
          options={SHEET_KEYS.map((key) => ({ value: key, label: PRECURSOR_SHEETS[key].label }))}
          onChange={(value) => switchSheet(value as PrecursorSheetKey)}
        />
        {report && (
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] leading-5 text-[var(--color-steel)]">
            {persisted && (
              <span className="inline-flex items-center gap-1 text-[var(--color-success)]">
                <Check size={13} />
                已保存
              </span>
            )}
            <span>
              {report.period_label} · 入库 {report.inbound_rows.length} 条 · 出库{' '}
              {report.outbound_rows.length} 条 · 批次 {report.balance_groups.length} 个 · 生成于{' '}
              {dayjs(report.generated_at).format('YYYY-MM-DD HH:mm:ss')}
            </span>
          </span>
        )}
      </div>

      {configQuery.data?.configured === false && (
        <Alert
          type="warning"
          showIcon
          className="mb-3"
            title="多维表坐标未配置，暂时无法生成 / 重新生成"
            description={
              <>
                请到「系统配置 → 运行参数 → 易制毒」填写：
                {configQuery.data.missing.length > 0
                  ? configQuery.data.missing.join('、')
                  : '入库表 / 出库表 / 平衡表的多维表坐标'}
                （也可直接粘贴各表的多维表链接）。
              </>
            }
          action={
            <Link href="/warehouse/system">
              <Button size="small" icon={<Settings2 size={14} />}>
                去系统配置
              </Button>
            </Link>
          }
        />
      )}

      {body}
    </div>
  )
}
