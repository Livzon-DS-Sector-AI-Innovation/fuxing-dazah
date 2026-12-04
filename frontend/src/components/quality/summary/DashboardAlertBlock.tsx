'use client'

import { Typography, theme } from 'antd'

/** 提醒中心单块：有内容列明细，无内容显示正常标记。 */
export function DashboardAlertBlock({ label, items, danger, empty }: { label: string; items: string[]; danger?: boolean; empty: string }) {
  const { token } = theme.useToken()
  if (!items.length) {
    return (
      <div style={{ paddingBlock: 2 }}>
        <Typography.Text type="secondary">✓ {label}：{empty}</Typography.Text>
      </div>
    )
  }
  return (
    <div style={{ paddingBlock: 2 }}>
      <Typography.Text strong style={{ color: danger ? token.colorError : token.colorWarning }}>{label}（{items.length}）</Typography.Text>
      <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
        {items.map((t, i) => (
          <li key={i}><Typography.Text style={{ fontSize: 13 }}>{t}</Typography.Text></li>
        ))}
      </ul>
    </div>
  )
}
