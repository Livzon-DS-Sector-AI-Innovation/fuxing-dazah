'use client'

import { useState, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/**
 * 学习中心的 React Query：与后台 safety 的 QueryClient 分开（工人端不随窗口聚焦重拉，
 * 看视频时切出去再回来不刷任务详情）。antd 主题由后台壳的 AntdProvider 统一给。
 */
export function LearnQueryProvider({ children }: { children: ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
      }),
  )
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}
