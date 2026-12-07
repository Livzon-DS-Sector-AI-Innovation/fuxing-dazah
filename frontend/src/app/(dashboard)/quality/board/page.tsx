import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import TaskBoard from '@/components/quality/task/TaskBoard'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
