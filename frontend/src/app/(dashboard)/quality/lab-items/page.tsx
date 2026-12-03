import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import LabItems from '@/components/quality/lab/LabItems'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function LabItemsPage() {
  return (
    <>
      <PageHeading
        title="试剂/仪器台账"
        subtitle="实验室试剂、对照品、滴定液与仪器校验台账，临期 30 天内标黄、过期标红。"
        actions={<PageGuideButton />}
      />
      <LabItems />
    </>
  )
}
