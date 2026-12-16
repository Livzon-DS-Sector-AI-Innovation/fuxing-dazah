import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission'
import { SettingsPage } from '@/components/safety/settings/SettingsPage'

export const dynamic = 'force-dynamic'

/** 模块设置（L4-06）：safety 的第一个设置页；read 可看、manage 可改。 */
export default function SafetySettingsPage() {
  return (
    <PermissionGuard
      permission="safety:config:read"
      fallback={<Alert type="warning" showIcon title="您没有模块设置的查看权限，请联系管理员赋权。" />}
    >
      <SettingsPage />
    </PermissionGuard>
  )
}
