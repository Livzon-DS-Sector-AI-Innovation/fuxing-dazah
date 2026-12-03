import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import MaterialContainers from '@/components/quality/material/MaterialContainers'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function MaterialsPage() {
  return (
    <>
      <PageHeading
        title="物料赋码"
        subtitle="每瓶（桶）物料一个唯一二维码：批量赋码并打印不干胶标签，入库、领料出库全流程扫码留痕。"
        actions={<PageGuideButton />}
      />
      <MaterialContainers />
    </>
  )
}
