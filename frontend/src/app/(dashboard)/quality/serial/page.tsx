import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { SerialRegistry } from '@/components/quality/summary/SerialRegistry'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function SerialRegistryPage() {
  return (
    <>
      <PageHeading
        title="报告单流水"
        subtitle="按日或按月查询报告单流水号，支持打印存档与 Excel 导出。"
        actions={<PageGuideButton />}
      />
      <SerialRegistry />
    </>
  )
}
