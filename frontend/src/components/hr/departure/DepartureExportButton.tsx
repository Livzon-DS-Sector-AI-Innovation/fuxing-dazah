'use client'

// 页头的「导出」分体按钮：主体点了导出 Excel，右侧箭头里是「导出记录」
// （谁、什么时候、按什么条件导了多少条；有离职管理权限才看得到）。
// antd 6 的 Dropdown.Button 已弃用，官方替代是 Space.Compact + Dropdown + Button。

import { Button, Dropdown, Space } from 'antd'
import type { MenuProps } from 'antd'
import { DownOutlined, DownloadOutlined, HistoryOutlined } from '@ant-design/icons'
import styles from './departure.module.css'

export default function DepartureExportButton({ primary, showLogs, onExport, onLogs }: {
  /** 页头没有新建类操作时（同步模式），「导出 Excel」就是这一页的主操作，上主色 */
  primary?: boolean
  showLogs: boolean
  onExport: () => void
  onLogs: () => void
}) {
  const type = primary ? 'primary' : 'default'

  if (!showLogs) {
    return (
      <Button type={type} icon={<DownloadOutlined />} onClick={onExport}>
        导出 Excel
      </Button>
    )
  }

  const menu: MenuProps = {
    items: [{ key: 'logs', icon: <HistoryOutlined />, label: '导出记录…' }],
    onClick: ({ key }) => { if (key === 'logs') onLogs() },
  }

  return (
    <Space.Compact>
      <Button type={type} icon={<DownloadOutlined />} onClick={onExport}>
        导出 Excel
      </Button>
      <Dropdown placement="bottomRight" trigger={['click']} menu={menu}>
        <Button type={type} icon={<DownOutlined className={styles.caret} />} aria-label="更多导出选项" />
      </Dropdown>
    </Space.Compact>
  )
}
