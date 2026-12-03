import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import LabItems from '@/components/quality/lab/LabItems'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
