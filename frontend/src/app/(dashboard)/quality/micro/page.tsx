import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import MicroRecords from '@/components/quality/lab/MicroRecords'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function MicroPage() {
  return (
    <>
      <PageHeading
        title="微生物登记"
        subtitle="微生物限度 / 平板菌落计数登记：人工确认计数、按警戒线与标准限自动判定，平皿照片归档。"
        actions={<PageGuideButton />}
      />
      <MicroRecords />
    </>
  )
}
