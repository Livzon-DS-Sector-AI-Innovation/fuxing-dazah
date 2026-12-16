import { PageHeading } from '@/components/shared/PageHeading'
import TaskDetail from '@/components/quality/task/TaskDetail'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
