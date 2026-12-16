import { Alert } from 'antd'
import { PermissionGuard } from '@/components/permission'
import { LedgerPage } from '@/components/safety/learn/LedgerPage'

export const dynamic = 'force-dynamic'

/** 学习台账（L4-05）：read 看、manage 处理异常/催办/重置底照（组件内按权限收起操作）。 */
export default function LearnLedgerPage() {
  return (
    <PermissionGuard
      permission="safety:learn:read"
      fallback={<Alert type="warning" showIcon title="您没有学习台账的查看权限，请联系管理员赋权。" />}
    >
      <LedgerPage />
    </PermissionGuard>
  )
}
