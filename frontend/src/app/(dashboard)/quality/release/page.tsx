import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import BatchReleases from '@/components/quality/release/BatchReleases'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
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
