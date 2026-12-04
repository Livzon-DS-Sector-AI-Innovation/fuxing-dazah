import { Suspense } from 'react'
import { Skeleton } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { ReportRegistry } from '@/components/quality/summary/ReportRegistry'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function ReportPage() {
  return (
    <>
      <PageHeading
        title="报告单"
        subtitle="管理已生成的检验报告单（COA）：在线预览、下载，并对报告单做初审。"
        actions={<PageGuideButton />}
      />
      {/* ReportRegistry 用 useSearchParams 读 ?audit_status=，须挂 Suspense 边界 */}
      <Suspense fallback={<Skeleton active paragraph={{ rows: 6 }} />}>
        <ReportRegistry />
      </Suspense>
    </>
  )
}
