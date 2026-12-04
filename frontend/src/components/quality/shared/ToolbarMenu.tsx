'use client'

import type { ReactNode } from 'react'
import { Button, Dropdown } from 'antd'
import { DownOutlined } from '@ant-design/icons'

export interface ToolbarMenuItem {
  key: string
  label: ReactNode
  icon?: ReactNode
  danger?: boolean
  disabled?: boolean
  onClick: () => void
}

/**
 * 工具栏里的次级入口：把一组低频功能收进一个下拉，让主操作留在明面上。
 * 按钮文案写清这一组是什么（如「台账与报表」「基础数据」），不要笼统叫「更多」。
 */
export function ToolbarMenu({ label, items }: { label: string; items: ToolbarMenuItem[] }) {
  return (
    <Dropdown
      trigger={['click']}
      menu={{
        items: items.map(({ key, label, icon, danger, disabled }) => ({ key, label, icon, danger, disabled })),
        onClick: ({ key }) => { items.find((i) => i.key === key)?.onClick() },
      }}
    >
      <Button>
        <span style={{ marginRight: 6 }}>{label}</span>
        <DownOutlined style={{ fontSize: 10, color: 'var(--color-steel)' }} />
      </Button>
    </Dropdown>
  )
}
