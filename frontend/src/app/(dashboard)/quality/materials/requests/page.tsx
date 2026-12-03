import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import MaterialRequests from '@/components/quality/material/MaterialRequests'
// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
