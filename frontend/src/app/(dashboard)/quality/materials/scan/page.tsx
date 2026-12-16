import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import ScanStation from '@/components/quality/material/ScanStation'
// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
