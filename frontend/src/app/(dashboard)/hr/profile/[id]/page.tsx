import { Suspense } from 'react'
import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission/PermissionGuard'
import EmployeeDetailClient from '@/components/hr/employee/EmployeeDetailClient'

// 员工完整档案页：页头（返回 / 姓名 / 页级操作）由客户端组件在取到员工后渲染。
export default async function EmployeeDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return (
    <div>
      <Suspense fallback={<div className="h-64" />}>
        <PermissionGuard
          permission="hr:profile:read"
          fallback={<Alert type="warning" showIcon title="您没有员工档案的查看权限，请联系管理员赋权。" />}
        >
          <EmployeeDetailClient employeeId={id} />
        </PermissionGuard>
      </Suspense>
    </div>
  )
}
