import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission'
import { LearnCourseEditor } from '@/components/safety'

export const dynamic = 'force-dynamic'

export default async function LearnCoursePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return (
    <PermissionGuard
      permission="safety:learn:manage"
      fallback={<Alert type="warning" showIcon title="您没有课程库的维护权限，请联系管理员赋权。" />}
    >
      <LearnCourseEditor courseId={id} />
    </PermissionGuard>
  )
}
