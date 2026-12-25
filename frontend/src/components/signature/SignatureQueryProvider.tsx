'use client'

import { useState, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App } from 'antd'

/** 「我发起的签字」挂在 TopNav（任何模块 QueryProvider 与 antd <App> 之外），自带两者。 */
export function SignatureQueryProvider({ children }: { children: ReactNode }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
  }))
  return (
    <App component={false}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </App>
  )
}
