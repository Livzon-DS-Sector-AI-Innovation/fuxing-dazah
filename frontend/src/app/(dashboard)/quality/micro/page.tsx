import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import MicroRecords from '@/components/quality/lab/MicroRecords'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function MicroPage() {
  return (
    <>
      <PageHeading
        title="微生物登记"
        subtitle="微生物限度 / 平板菌落计数登记：人工确认计数、按警戒线与标准限自动判定，平皿照片归档。"
        actions={<PageGuideButton />}
      />
      <MicroRecords />
    </>
  )
}
