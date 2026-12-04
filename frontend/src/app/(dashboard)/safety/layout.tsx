import type { ReactNode } from 'react'
import { SafetyQueryProvider } from '@/components/safety'

export default function SafetyLayout({ children }: { children: ReactNode }) {
  return <SafetyQueryProvider>{children}</SafetyQueryProvider>
}
