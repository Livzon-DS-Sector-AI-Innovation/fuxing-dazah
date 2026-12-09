import { Suspense } from 'react'
import { Spin } from 'antd'
import TrainingLedgerClient from '@/components/hr/TrainingLedgerClient'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { fetchTrainingLedgerPerson } from '@/actions/hr'

interface PageProps {
  searchParams: Promise<{
    employee_number?: string
  }>
}

export default async function TrainingLedgerPage({ searchParams }: PageProps) {
  const params = await searchParams
  const employeeNumber = params.employee_number

  // 页头姓名取培训人员名单（与台账表头、导出同一份数据）
  let employeeName: string | null = null
  if (employeeNumber) {
    try {
      const res = await fetchTrainingLedgerPerson(employeeNumber)
      employeeName = res.data?.name || null
    } catch {
      employeeName = null
    }
  }

  if (!employeeNumber) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="培训台账"
          description="管理员视角 · 按部门与培训内容筛选 · 录入考核成绩 · 自动统计合格率 · 导出效果评估表"
          actions={<PageGuideButton />}
        />
        <Suspense
          fallback={
            <div className="flex items-center justify-center py-20">
              <Spin size="large" tip="加载中..." />
            </div>
          }
        >
          <TrainingLedgerClient employeeNumber="" />
        </Suspense>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title={employeeName ? `${employeeName}培训台账` : '培训台账'}
        description="员工培训教育台账记录管理"
        actions={<PageGuideButton />}
      />

      <Suspense
        fallback={
          <div className="flex items-center justify-center py-20">
            <Spin size="large" tip="加载中..." />
          </div>
        }
      >
        <TrainingLedgerClient employeeNumber={employeeNumber} />
      </Suspense>
    </div>
  )
}
