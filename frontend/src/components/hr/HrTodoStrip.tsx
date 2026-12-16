'use client'

// 人事看板顶部的「今日待办」栏（固定一条，不进可拖拽的卡片布局）：
// 离职办理各环节的件数，点一下直达对应环节的列表。办事员进人事模块先看这里，不用记菜单。

import Link from 'next/link'
import { useEffect, useState } from 'react'
import { fetchOffboardingCaseStats } from '@/actions/hr'
import { useHasPermission } from '@/hooks/hr'
import type { OffboardingCaseStats, OffboardingCaseStatus } from '@/types/hr'

type DepartureStage = OffboardingCaseStatus | 'overdue'

const DEPARTURE_ITEMS: { stage: DepartureStage; label: string }[] = [
  { stage: 'draft', label: '待提交审批' },
  { stage: 'approving', label: '部门审批中' },
  { stage: 'clearing', label: '清退会签中' },
  { stage: 'cert_issuing', label: '待开具证明' },
  { stage: 'delivering', label: '待员工签收' },
  { stage: 'signed', label: '待办结' },
  { stage: 'overdue', label: '临期 / 超期' },
]

function departureCount(stats: OffboardingCaseStats | null, stage: DepartureStage): number {
  if (!stats) return 0
  return stage === 'overdue' ? stats.overdue : stats.counts[stage] || 0
}

function Row({ title, to, items }: {
  title: string
  to: string
  items: { label: string; count: number; href: string }[]
}) {
  const total = items.reduce((sum, item) => sum + item.count, 0)
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Link href={to} className="shrink-0 text-[13px] font-medium text-[var(--color-ink)] hover:underline">
        {title}
      </Link>
      <span className={`shrink-0 text-[12px] ${total > 0 ? 'text-[var(--color-warning)]' : 'text-[var(--color-steel)]'}`}>
        {total > 0 ? `${total} 件要办` : '没有要办的'}
      </span>
      <div className="flex flex-wrap gap-1.5">
        {items.map((item) =>
          item.count > 0 ? (
            <Link
              key={item.label}
              href={item.href}
              className="rounded-[var(--rounded-sm)] border border-[var(--color-hairline)] bg-[var(--color-canvas)] px-2 py-0.5 text-[12px] text-[var(--color-ink)] transition-colors hover:border-[var(--color-steel)]"
            >
              {item.label} <b className="font-semibold">{item.count}</b>
            </Link>
          ) : (
            <span key={item.label} className="px-1 py-0.5 text-[12px] text-[var(--color-steel)]">
              {item.label} 0
            </span>
          ),
        )}
      </div>
    </div>
  )
}

export default function HrTodoStrip() {
  // 水合安全的权限判断：看板页在 Suspense 边界内
  const canDeparture = useHasPermission('hr:departure:read')
  const [departure, setDeparture] = useState<OffboardingCaseStats | null>(null)

  useEffect(() => {
    let cancelled = false
    // 没有相应权限（或后端 403）就不显示，不报错
    if (canDeparture) {
      fetchOffboardingCaseStats()
        .then((r) => { if (!cancelled) setDeparture(r.data) })
        .catch(() => {})
    }
    return () => { cancelled = true }
  }, [canDeparture])

  if (!canDeparture) return null

  const departureItems = DEPARTURE_ITEMS.map((item) => ({
    label: item.label,
    count: departureCount(departure, item.stage),
    href: `/hr/departure?stage=${item.stage}`,
  }))

  return (
    <section
      aria-label="今日待办"
      className="space-y-2 rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-canvas)] p-4"
    >
      <Row title="离职办理" to="/hr/departure" items={departureItems} />
    </section>
  )
}
