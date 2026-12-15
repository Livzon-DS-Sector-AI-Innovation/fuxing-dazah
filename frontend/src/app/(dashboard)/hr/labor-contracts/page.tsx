import { Alert } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PermissionGuard } from '@/components/permission/PermissionGuard'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import ContractLedgerClient from '@/components/hr/labor-contract/ContractLedgerClient'

export default function LaborContractsPage() {
  return (
    <>
      <PageHeading
        title="劳动合同"
        subtitle="在职员工的劳动合同档案：历次电子合同、期限和扫描件都在这里。合同状态一眼可见，快到期的在这里发起续签，由飞书卡片请部门负责人确认。"
        actions={<PageGuideButton />}
      />
      <PermissionGuard
        permission="hr:contract:read"
        fallback={<Alert type="warning" showIcon title="您没有劳动合同档案的查看权限，请联系管理员赋权。" />}
      >
        <ContractLedgerClient />
      </PermissionGuard>
    </>
  )
}
