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

/** SOP 专属培训台账：与通用培训台账同功能，只收 SOP 培训（登记表/二级表写台账）的记录 */
export default async function SopTrainingLedgerPage({ searchParams }: PageProps) {
  const params = await searchParams
  const employeeNumber = params.employee_number

  let employeeName: string | null = null
  if (employeeNumber) {
    try {
      const res = await fetchTrainingLedgerPerson(employeeNumber)
      employeeName = res.data?.name || null
    } catch {
      employeeName = null
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title={employeeName ? `${employeeName}SOP培训台账` : 'SOP培训台账'}
        description="SOP 培训登记表与二级表的培训记录 · 按部门与培训内容筛选 · 录入考核成绩 · 自动统计合格率"
        actions={<PageGuideButton />}
      />
      <Suspense
        fallback={
          <div className="flex items-center justify-center py-20">
            <Spin size="large" tip="加载中..." />
          </div>
        }
      >
        <TrainingLedgerClient
          employeeNumber={employeeNumber || ''}
          sourceTypes={['sop_training']}
          ledgerBasePath="/hr/training/sop-ledger"
        />
      </Suspense>
    </div>
  )
}
