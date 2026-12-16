import { Suspense } from 'react'
import { Skeleton } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import TaskAndPlans from '@/components/quality/task/TaskAndPlans'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function TaskListPage() {
  return (
    <>
      <PageHeading
        title="检验填报"
        subtitle="以产品 + 批号为单位建立检验任务，从标准库快照项目行逐项填报；「请检计划」页签维护请检安排。"
        actions={<PageGuideButton />}
      />
      {/* Suspense：TaskFillIn 用 useSearchParams 读 URL 预置筛选，须挂边界避免 SSR 水合问题 */}
      <Suspense fallback={<Skeleton active paragraph={{ rows: 6 }} />}>
        <TaskAndPlans />
      </Suspense>
    </>
  )
}
