'use client'

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'

/**
 * 仓储模块 React Query Provider（warehouse 布局层挂载）。
 * 与 energy/equipment/production 等模块同款：模块内组件直接 useQuery，
 * 漏包即运行时报 "No QueryClient set"。
 */
export function WarehouseQueryProvider({ children }: { children: ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            // 5 分钟：后端已有 TTL 缓存 + 定时预热
            staleTime: 5 * 60 * 1000,
            retry: 1,
          },
        },
      }),
  )

  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}
