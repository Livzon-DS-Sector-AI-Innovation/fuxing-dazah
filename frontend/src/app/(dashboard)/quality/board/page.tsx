import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import TaskBoard from '@/components/quality/task/TaskBoard'

// 页头是服务端组件渲染的（含当前日期等），保持按请求渲染
export const dynamic = 'force-dynamic'

export default function BoardPage() {
  return (
    <>
      <PageHeading
        title="任务看板"
        subtitle="今天及以后的请检任务排班看板：逐 SOP 选择负责人员，建任务后分工自动带到检验任务。"
        actions={<PageGuideButton />}
      />
      <TaskBoard />
    </>
  )
}
