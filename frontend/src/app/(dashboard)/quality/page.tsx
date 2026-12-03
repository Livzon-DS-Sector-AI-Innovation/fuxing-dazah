import { Suspense } from 'react'
import { Skeleton } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { LcParseWorkbench } from '@/components/quality/lc/LcParseWorkbench'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function QualityPage() {
  return (
    <>
      <PageHeading
        title="液相解析"
        subtitle="上传液相计算表 Excel，自动解析峰面积与计算结果并按质量标准判定；解析记录可归入同批号的检验任务。"
        actions={<PageGuideButton />}
      />
      {/* 工作台用 useSearchParams 读 ?tab=，须挂 Suspense 边界 */}
      <Suspense fallback={<Skeleton active paragraph={{ rows: 8 }} />}>
        <LcParseWorkbench />
      </Suspense>
    </>
  )
}
