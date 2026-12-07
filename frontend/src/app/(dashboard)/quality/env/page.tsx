import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import EnvMonitor from '@/components/quality/env/EnvMonitor'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
