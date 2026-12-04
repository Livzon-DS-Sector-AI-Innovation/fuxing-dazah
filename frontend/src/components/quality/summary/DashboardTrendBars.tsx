'use client'

import { Card, Space, Typography, theme } from 'antd'

interface TrendPoint {
  date: string
  reports: number
  completed_tasks: number
}

/** 近 N 天趋势：每天的出报单数与完成任务数并排成柱，纯 CSS 绘制。 */
export function DashboardTrendBars({ trend }: { trend: TrendPoint[] }) {
  const { token } = theme.useToken()
  if (!trend.length) return null
  const max = Math.max(...trend.map((x) => Math.max(x.reports, x.completed_tasks)), 1)
  return (
    <Card size="small" title="近 7 天趋势（出报单 / 完成任务）">
      <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end', height: 90 }}>
        {trend.map((t) => (
          <div key={t.date} style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2 }}>
            <div style={{ display: 'flex', gap: 2, alignItems: 'flex-end', height: 60 }}>
              <div title={`出报单 ${t.reports}`} style={{ width: 10, height: `${(t.reports / max) * 56 + 2}px`, background: token.colorPrimary, borderRadius: 2 }} />
              <div title={`完成任务 ${t.completed_tasks}`} style={{ width: 10, height: `${(t.completed_tasks / max) * 56 + 2}px`, background: token.colorPrimaryBg, borderRadius: 2 }} />
            </div>
            <Typography.Text type="secondary" style={{ fontSize: 11 }}>{t.date.slice(5)}</Typography.Text>
          </div>
        ))}
      </div>
      <Space size={16} style={{ marginTop: 4 }}>
        <Typography.Text type="secondary" style={{ fontSize: 11 }}><span style={{ color: token.colorPrimary }}>■</span> 出报单</Typography.Text>
        <Typography.Text type="secondary" style={{ fontSize: 11 }}><span style={{ color: token.colorPrimaryBg }}>■</span> 完成任务</Typography.Text>
      </Space>
    </Card>
  )
}
