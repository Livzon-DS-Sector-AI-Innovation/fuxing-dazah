import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import TemplatesManager from '@/components/quality/templates/TemplatesManager'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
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
