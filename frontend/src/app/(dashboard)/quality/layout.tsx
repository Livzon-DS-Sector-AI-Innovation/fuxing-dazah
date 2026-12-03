import type { ReactNode } from 'react'
import { QualityQueryProvider } from '@/components/quality/QualityQueryProvider'

export default function QualityLayout({ children }: { children: ReactNode }) {
  return <QualityQueryProvider>{children}</QualityQueryProvider>
}
