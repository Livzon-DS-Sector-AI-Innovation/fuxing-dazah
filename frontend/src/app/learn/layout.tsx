'use client'

import { useState, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AntdProvider } from '@/components/AntdProvider'
import '@/lib/dayjs-config'

/** 工人端壳：手机优先、独立布局（不进后台 AppShell）；100dvh＋底部安全区。 */
export default function LearnLayout({ children }: { children: ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
      }),
  )
  return (
    <QueryClientProvider client={queryClient}>
      <AntdProvider>
        <div
          style={{
            minHeight: '100dvh',
            background: '#f6f5f4',
            display: 'flex',
            flexDirection: 'column',
            touchAction: 'manipulation',
          }}
        >
          <main style={{ flex: 1, paddingBottom: 'calc(env(safe-area-inset-bottom) + 12px)' }}>
            {children}
          </main>
        </div>
      </AntdProvider>
    </QueryClientProvider>
  )
}
