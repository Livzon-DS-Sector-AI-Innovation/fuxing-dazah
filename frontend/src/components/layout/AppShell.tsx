'use client'

import { useEffect } from 'react'
import { App, Grid } from 'antd'
import { TopNav } from "./TopNav"
import { Sidebar } from "./Sidebar"
import { usePermission } from '@/hooks/usePermission'
import { useSidebarStore } from '@/stores/sidebar'
import styles from './LayoutChrome.module.css'

const { useBreakpoint } = Grid

interface AppShellProps {
  children: React.ReactNode
}

export function AppShell({ children }: AppShellProps) {
  // 在根布局触发权限加载，确保所有子页面渲染时权限数据已就绪。
  // 后续页面中的 usePermission() 调用直接从 store 读取缓存结果。
  usePermission()
  const collapsed = useSidebarStore((s) => s.collapsed)
  const setCollapsed = useSidebarStore((s) => s.setCollapsed)
  const screens = useBreakpoint()
  useEffect(() => {
    if (screens.md === false) setCollapsed(true) // 窄屏自动收起侧栏（桌面行为不变）
  }, [screens.md, setCollapsed])

  return (
    <div className="relative h-screen flex flex-col overflow-hidden">
      {/* 玻璃的衬底：fixed 脱离文档流，不参与下面的 flex 布局 */}
      <div className={styles.backdrop} aria-hidden />
      <TopNav />
      <div className="flex flex-1 overflow-hidden">
        <Sidebar />
        <App className="flex-1 overflow-hidden">
          <main
            className={`${styles.main} ${collapsed ? styles.mainFlush : ""} relative z-10 h-full overflow-y-auto p-4`}
          >
            {children}
          </main>
        </App>
      </div>
    </div>
  )
}
