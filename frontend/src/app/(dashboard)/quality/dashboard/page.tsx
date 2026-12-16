import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { QualityDashboard } from '@/components/quality/summary/QualityDashboard'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
