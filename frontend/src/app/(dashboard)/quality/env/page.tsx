import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import EnvMonitor from '@/components/quality/env/EnvMonitor'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function EnvPage() {
  return (
    <>
      <PageHeading
        title="环境监测"
        subtitle="洁净区环境监测台账：按点位登记并按警戒限 / 行动限自动判定，超行动限立即预警。"
        actions={<PageGuideButton />}
      />
      <EnvMonitor />
    </>
  )
}
