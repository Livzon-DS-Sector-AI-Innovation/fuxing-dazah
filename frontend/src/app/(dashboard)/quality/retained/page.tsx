import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import RetainedSamples from '@/components/quality/retained/RetainedSamples'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
