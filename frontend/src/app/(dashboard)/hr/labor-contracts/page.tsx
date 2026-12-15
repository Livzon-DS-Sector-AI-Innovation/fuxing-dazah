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
        subtitle="在职员工的劳动合同档案：历次电子合同、期限和扫描件都在这里；只在员工档案登记了合同期的，按「员工档案合同期」只读并列展示。合同快到期时列表会提示，续签本身在飞书审批里办。"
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
