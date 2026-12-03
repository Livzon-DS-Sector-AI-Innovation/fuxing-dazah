import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import ScanStation from '@/components/quality/material/ScanStation'
// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function MaterialScanPage() {
  return (
    <>
      <PageHeading
        title="扫码操作台"
        subtitle="仓库桌面专用：扫码枪（或手工输号回车）连续处理物料入库登记与领料出库，结果就地展示。"
        actions={<PageGuideButton />}
      />
      <ScanStation />
    </>
  )
}
