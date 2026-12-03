import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import SummaryView from '@/components/quality/summary/SummaryView'
import SopSummary from '@/components/quality/summary/SopSummary'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function SummaryPage() {
  return (
    <>
      <PageHeading
        title="汇总统计"
        subtitle="QC 汇总表：每行一个批次，检验项目横向列出数值结果与判定；下方按 SOP 索引查看跨批次明细。"
        actions={<PageGuideButton />}
      />
    <div className="space-y-4">
      <SummaryView />
      <SopSummary />
    </div>
    </>
  )
}
