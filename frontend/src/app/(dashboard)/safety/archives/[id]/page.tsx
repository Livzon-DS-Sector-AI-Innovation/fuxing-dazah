import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission'
import { ArchiveDetailPage } from '@/components/safety'

export const dynamic = 'force-dynamic'

export default async function SafetyArchiveDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return (
    <PermissionGuard
      permission="safety:archive:read"
      fallback={<Alert type="warning" showIcon title="您没有安全培训档案的查看权限，请联系管理员赋权。" />}
    >
      <ArchiveDetailPage id={id} />
    </PermissionGuard>
  )
}
