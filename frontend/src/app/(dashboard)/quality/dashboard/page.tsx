import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { QualityDashboard } from '@/components/quality/summary/QualityDashboard'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function QualityDashboardPage() {
  return (
    <>
      <PageHeading
        title="质量总览"
        subtitle="今日出报、待复核、在途批次一屏总览；点条目直达任务详情，页面每 30 秒自动刷新。"
        actions={<PageGuideButton />}
      />
      <QualityDashboard />
    </>
  )
}
