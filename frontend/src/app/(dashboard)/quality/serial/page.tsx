import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { SerialRegistry } from '@/components/quality/summary/SerialRegistry'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
