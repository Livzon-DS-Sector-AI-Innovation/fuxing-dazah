import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import SummaryView from '@/components/quality/summary/SummaryView'
import SopSummary from '@/components/quality/summary/SopSummary'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
