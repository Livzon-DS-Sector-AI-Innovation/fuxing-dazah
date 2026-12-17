'use client'

import { useState, type ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Alert, App, Button, Space, Typography } from 'antd'
import {
  runSafetyArchiveScan,
  runSafetyCardsDispatch,
  runSafetyFollowup,
} from '@/lib/api/safety'

/** 接口返回的统计（后端 ScanStatsOut／DispatchStatsOut／FollowupRoundStatsOut），只保留可展示的原始值 */
type OperationStats = Record<string, string | number | boolean>

/** 建档扫描统计的中文名（与后端 ScanStatsOut 字段一一对应） */
const SCAN_STAT_LABELS: Record<string, string> = {
  enabled: '自动建档开关',
  skipped_reason: '跳过原因',
  scanned: '扫描新员工',
  built: '新建档案',
  failed: '建档失败',
  duplicates: '工号重复跳过',
  transit_synced: '中转表同步',
  transit_failed: '中转表同步失败',
}

/** 一轮调度统计的中文名（与后端 DispatchStatsOut 字段一一对应） */
const DISPATCH_STAT_LABELS: Record<string, string> = {
  events_retried: '重试回调事件',
  archives_repaired: '补正回填',
  cards_sent: '发出卡片',
  cards_unreachable: '无法触达',
  cards_retrying: '退避重试中',
  cards_failed: '发送失败',
  cards_lost: '结果不明',
  cards_deferred: '暂缓发送',
  welcome_backfilled: '欢迎词回填',
  correction_cards: '排队待补正卡',
  skipped_reason: '跳过原因',
  access_granted: '授权开通',
  access_failed: '授权失败',
  access_exhausted: '授权重试耗尽',
  transit_synced: '中转表同步',
  transit_failed: '中转表同步失败',
  transit_breaker_tripped: '中转表熔断',
}

/** 一轮跟进统计的中文名（与后端 FollowupRoundStatsOut 字段一一对应） */
const FOLLOWUP_STAT_LABELS: Record<string, string> = {
  archives_scanned: '扫描档案',
  cases_found: '发现卡住情形',
  reminders_sent: '发出催办',
  reminders_suppressed: '按间隔压下',
  global_reminders: '通知卡',
  stalled_marked: '标记停滞',
  skipped_reason: '跳过原因',
}

function toStats(value: unknown): OperationStats {
  const out: OperationStats = {}
  if (value && typeof value === 'object') {
    for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
      if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
        out[key] = val
      }
    }
  }
  return out
}

function formatStat(value: string | number | boolean): string {
  if (typeof value === 'boolean') return value ? '是' : '否'
  return value === '' ? '—' : String(value)
}

/** 统计原样展示：标签按 statLabels 里定义的顺序排，接口多出来的字段兜底显示在最后 */
function StatsGrid({ stats, labels }: { stats: OperationStats; labels: Record<string, string> }) {
  const known = Object.keys(labels).filter((key) => key in stats && key !== 'skipped_reason')
  const extra = Object.keys(stats).filter((key) => !known.includes(key) && key !== 'skipped_reason')
  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fill, minmax(170px, 1fr))',
        gap: '4px 20px',
        marginTop: 4,
      }}
    >
      {[...known, ...extra].map((key) => (
        <div
          key={key}
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            gap: 8,
            borderBottom: '1px dashed var(--color-hairline)',
            minWidth: 0,
          }}
        >
          <span style={{ color: 'var(--color-steel)', fontSize: 12, flexShrink: 0 }}>
            {labels[key] ?? key}
          </span>
          <span style={{ fontSize: 12, fontWeight: 600, wordBreak: 'break-all' }}>
            {formatStat(stats[key])}
          </span>
        </div>
      ))}
    </div>
  )
}

interface ManualOperationButtonProps {
  /** 按钮文字，如「立即扫描建档」 */
  label: string
  /** 这一步做什么（按钮旁／下方的说明） */
  description: string
  /** 点之前要注意什么（说明的第二行） */
  caution: string
  /** 二次确认弹窗的标题与正文 */
  confirmTitle: string
  confirmContent: ReactNode
  /** 调用对应接口 */
  run: () => Promise<unknown>
  /** 成功／跳过时结果 Alert 的标题，如「扫描完成」 */
  successTitle: string
  statLabels: Record<string, string>
  /** 成功后的额外动作（如让档案列表刷新） */
  onDone?: () => void
  /** 紧凑模式：说明收进一行，结果 Alert 限宽（档案列表页顶部用） */
  compact?: boolean
}

/** 手动操作按钮（档案列表页与设置页「手动操作」页签共用）：
 * 二次确认 → 调接口 → 结果统计原样展示；失败给出原因并可原按钮重试。 */
export function ManualOperationButton({
  label,
  description,
  caution,
  confirmTitle,
  confirmContent,
  run,
  successTitle,
  statLabels,
  onDone,
  compact = false,
}: ManualOperationButtonProps) {
  const { modal } = App.useApp()
  const [result, setResult] = useState<OperationStats | null>(null)
  const mutation = useMutation({
    mutationFn: async () => toStats(await run()),
    onSuccess: (stats) => {
      setResult(stats)
      onDone?.()
    },
  })

  const skippedReason = result?.skipped_reason
  const openConfirm = () => {
    modal.confirm({
      title: confirmTitle,
      content: confirmContent,
      okText: '确认执行',
      cancelText: '取消',
      onOk: () => mutation.mutate(),
    })
  }

  const descriptionNode = compact ? (
    <Typography.Text type="secondary" style={{ fontSize: 12, flex: '1 1 220px', minWidth: 0 }}>
      {description}
    </Typography.Text>
  ) : (
    <div style={{ fontSize: 12, color: 'var(--color-steel)', flex: 1, minWidth: 0 }}>
      <div>{description}</div>
      <div>注意：{caution}</div>
    </div>
  )

  return (
    <div>
      <Space align={compact ? 'center' : 'start'} size={12} wrap style={{ rowGap: 8 }}>
        <Button style={{ height: 44, minWidth: 132 }} loading={mutation.isPending} onClick={openConfirm}>
          {label}
        </Button>
        {descriptionNode}
      </Space>
      {mutation.isError ? (
        <Alert
          type="error"
          showIcon
          title={`${label}失败：${(mutation.error as Error).message}`}
          description="上一轮可能还在进行中（同时只允许一轮）；确认原因后可重试。"
          action={
            <Button size="small" onClick={() => mutation.mutate()}>
              重试
            </Button>
          }
          style={{ marginTop: 12, borderRadius: 12, maxWidth: compact ? 560 : undefined }}
        />
      ) : null}
      {result && !mutation.isError ? (
        <Alert
          type={skippedReason ? 'warning' : 'success'}
          showIcon
          title={skippedReason ? `本轮已跳过：${skippedReason}` : successTitle}
          description={<StatsGrid stats={result} labels={statLabels} />}
          closable
          onClose={() => setResult(null)}
          style={{ marginTop: 12, borderRadius: 12, maxWidth: compact ? 560 : undefined }}
        />
      ) : null}
    </div>
  )
}

/** 「立即扫描建档」按钮：档案列表页与设置页共用同一配置、同一确认与结果展示。 */
export function ScanArchivesButton({ onDone, compact = false }: { onDone?: () => void; compact?: boolean }) {
  return (
    <ManualOperationButton
      label="立即扫描建档"
      description="读取人事台账，给灰度部门里还没有三级档案的新员工逐人建档（一轮最多 50 人），并同步中转表。"
      caution="系统定时任务每 15 分钟也会自动扫描；上一轮还没跑完时会提示「稍后再试」。"
      confirmTitle="确认立即扫描建档？"
      confirmContent="将立刻执行一轮建档扫描：给灰度部门里尚无档案的新员工建档（一轮最多 50 人），并同步中转表。定时任务每 15 分钟也会自动扫描，通常无需手动触发。"
      run={runSafetyArchiveScan}
      successTitle="扫描完成"
      statLabels={SCAN_STAT_LABELS}
      onDone={onDone}
      compact={compact}
    />
  )
}

/** 「立即跑一轮调度」按钮（设置页「手动操作」页签用）。 */
export function DispatchNowButton() {
  return (
    <ManualOperationButton
      label="立即跑一轮调度"
      description="按固定顺序推进一轮：补正回填 → 给新档案开通查看权限 → 发到期的卡 → 排待补正卡 → 同步中转表 → 重试失败的回调。"
      caution="会真的发出飞书卡片；调度器每约两分钟也会自动跑一轮，上一轮没跑完时会提示「稍后再试」。"
      confirmTitle="确认立即跑一轮调度？"
      confirmContent="将立刻推进一轮调度，可能真的发出飞书卡片（补正回填、授权、发卡、待补正卡、同步中转表、重试回调）。定时任务每约两分钟也会自动跑一轮。"
      run={runSafetyCardsDispatch}
      successTitle="调度完成"
      statLabels={DISPATCH_STAT_LABELS}
    />
  )
}

/** 「立即跑一轮跟进」按钮（设置页「手动操作」页签用）。 */
export function FollowupNowButton() {
  return (
    <ManualOperationButton
      label="立即跑一轮跟进"
      description="扫描进行中的档案，对卡住的情形（没约课、没确认、没考试、没签字等）发催办卡，并把长期没动静的档案标为「停滞」。"
      caution="员工和培训师会真的收到催办卡；「重复间隔」的闸仍然生效——距上次催办不到设定间隔的不会再催（结果里看「按间隔压下」）。"
      confirmTitle="确认立即跑一轮跟进？"
      confirmContent="将立刻执行一轮跟进：给卡住的情形发催办卡（员工／培训师会真的收到），并刷新停滞状态。重复催办的间隔闸仍然生效，不到间隔的不会重复催。"
      run={runSafetyFollowup}
      successTitle="跟进完成"
      statLabels={FOLLOWUP_STAT_LABELS}
    />
  )
}
