import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import RetainedSamples from '@/components/quality/retained/RetainedSamples'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function RetainedPage() {
  return (
    <>
      <PageHeading
        title="留样台账"
        subtitle="成品 / 物料批留样登记：记录留样量、贮存位置与销毁到期日，到期提醒、销毁双人确认。"
        actions={<PageGuideButton />}
      />
      <RetainedSamples />
    </>
  )
}
