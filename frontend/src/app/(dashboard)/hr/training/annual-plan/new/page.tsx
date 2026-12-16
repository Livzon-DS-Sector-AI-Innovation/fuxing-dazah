'use client'

import { Suspense } from 'react'
import { Button, Spin } from 'antd'
import { ArrowLeftOutlined } from '@ant-design/icons'
import { useRouter } from 'next/navigation'
import AnnualPlanForm from '@/components/hr/AnnualPlanForm'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'

export default function NewAnnualPlanPage() {
  const router = useRouter()
  return (
    <div className="space-y-6">
      <PageHeader
        title="新建年度培训计划"
        description="选择部门并创建新的年度培训计划（厂级培训选「厂级」，所有部门可见）"
        actions={
          <>
            <Button
              type="text"
              icon={<ArrowLeftOutlined />}
              onClick={() => router.push('/hr/training/annual-plan')}
            >
              返回计划列表
            </Button>
            <PageGuideButton />
          </>
        }
      />

      {/* 表单要读地址栏里的年度和部门（useSearchParams），得包一层 Suspense */}
      <Suspense fallback={<div className="flex justify-center py-20"><Spin size="large" /></div>}>
        <AnnualPlanForm />
      </Suspense>
    </div>
  )
}
