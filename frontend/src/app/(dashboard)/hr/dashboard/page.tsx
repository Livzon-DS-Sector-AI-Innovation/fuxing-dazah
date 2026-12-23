import { Suspense } from 'react'
import { Skeleton } from 'antd'
import { DashboardClient } from '@/components/hr'

export const dynamic = 'force-dynamic'

export default function DashboardPage() {
  return (
    // 人事看板：可拖拽的卡片布局
    <Suspense fallback={<Skeleton active paragraph={{ rows: 8 }} title={false} />}>
      <DashboardClient />
    </Suspense>
  )
}
