import { Suspense } from 'react'
import { Skeleton } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { LcParseWorkbench } from '@/components/quality/lc/LcParseWorkbench'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function QualityPage() {
  return (
    <>
      <PageHeading
        title="液相解析"
        subtitle="上传液相计算表 Excel，自动解析峰面积与计算结果并按质量标准判定；解析记录可归入同批号的检验任务。「峰结果汇总」页签可把 Empower 导出的 PDF 峰表汇成 RRT / % 面积表并导出 Excel。"
        actions={<PageGuideButton />}
      />
      {/* 工作台用 useSearchParams 读 ?tab=，须挂 Suspense 边界 */}
      <Suspense fallback={<Skeleton active paragraph={{ rows: 8 }} />}>
        <LcParseWorkbench />
      </Suspense>
    </>
  )
}
