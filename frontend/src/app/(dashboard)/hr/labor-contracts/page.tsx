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
        subtitle="在职员工的电子劳动合同档案：历次合同的签订次数、期限和扫描件都在这里。合同快到期时列表里会提示，续签本身在飞书审批里办。"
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
