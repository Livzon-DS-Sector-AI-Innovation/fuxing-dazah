import { AgentAssistant } from '@/components/warehouse/AgentAssistant'
import { WarehouseQueryProvider } from '@/components/warehouse/WarehouseQueryProvider'
import type { ReactNode } from 'react'

/** 仓储模块布局：挂载 React Query Provider + AI 悬浮助手（仅 /warehouse 路由组）。 */
export default function WarehouseLayout({ children }: { children: ReactNode }) {
  return (
    <WarehouseQueryProvider>
      {children}
      <AgentAssistant />
    </WarehouseQueryProvider>
  )
}
