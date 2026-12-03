import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import MaterialRequests from '@/components/quality/material/MaterialRequests'
// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function MaterialRequestsPage() {
  return (
    <>
      <PageHeading
        title="物料请验"
        subtitle="进厂物料请验、取样、按物料标准建检验任务、放行 / 拒收 / 让步，结论自动联动该批容器状态。"
        actions={<PageGuideButton />}
      />
      <MaterialRequests />
    </>
  )
}
