import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission'
import { RespPage } from '@/components/safety/resp/RespPage'

export const dynamic = 'force-dynamic'

/** 责任书在线签发（R1）：read 看台账/统计/归档件，manage 管模板/任务（组件内按权限收起操作）。 */
export default function RespRoutePage() {
  return (
    <PermissionGuard
      permission="safety:resp:read"
      fallback={<Alert type="warning" showIcon title="您没有责任书台账的查看权限，请联系管理员赋权。" />}
    >
      <RespPage />
    </PermissionGuard>
  )
}
