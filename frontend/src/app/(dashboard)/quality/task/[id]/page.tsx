import { PageHeading } from '@/components/shared/PageHeading'
import TaskDetail from '@/components/quality/task/TaskDetail'

// 页头保持按请求渲染
export const dynamic = 'force-dynamic'

export default async function TaskDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return (
    <>
      <PageHeading title="检验填报" subtitle="检验任务详情：逐项填报与判定、双人复核、生成报告单。" />
      <TaskDetail id={id} />
    </>
  )
}
