import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission'
import { LearnCourseListPage } from '@/components/safety'

export const dynamic = 'force-dynamic'

export default function LearnCoursesPage() {
  return (
    <PermissionGuard
      permission="safety:learn:read"
      fallback={<Alert type="warning" showIcon title="您没有课程库的查看权限，请联系管理员赋权。" />}
    >
      <LearnCourseListPage />
    </PermissionGuard>
  )
}
