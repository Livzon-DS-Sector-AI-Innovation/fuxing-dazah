import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import TemplatesManager from '@/components/quality/templates/TemplatesManager'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function TemplatesPage() {
  return (
    <>
      <PageHeading
        title="报告模板"
        subtitle="上传并管理 COA 报告模板（.docx），生成 COA 时按绑定的模板自动填充。"
        actions={<PageGuideButton />}
      />
      <TemplatesManager />
    </>
  )
}
