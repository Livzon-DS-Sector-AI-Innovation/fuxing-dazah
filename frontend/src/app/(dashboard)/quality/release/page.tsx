import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import BatchReleases from '@/components/quality/release/BatchReleases'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function ReleasePage() {
  return (
    <>
      <PageHeading
        title="批放行"
        subtitle="已完成检验任务的批放行记录：发起时快照判定、复核、报告单与留样状态，放行操作留痕。"
        actions={<PageGuideButton />}
      />
      <BatchReleases />
    </>
  )
}
