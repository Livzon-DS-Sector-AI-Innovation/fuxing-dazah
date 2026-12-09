import { Suspense } from 'react'
import { Alert, Skeleton } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PermissionGuard } from '@/components/permission/PermissionGuard'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import ContractWorkspace from '@/components/hr/labor-contract/ContractWorkspace'

export default function LaborContractsPage() {
  return (
    <>
      <PageHeading
        title="劳动合同"
        subtitle="在职员工合同从到期预警、部门审批、续签盖章到领取归档的全流程办理；每份合同该谁办、下一步做什么都标在台账里，扫描件在「电子档案库」归档。"
        actions={<PageGuideButton />}
      />
      {/* 外壳要读网址参数（?todo= 深链），必须包在 Suspense 里；加载期间给骨架屏而不是空白 */}
      <Suspense fallback={<Skeleton active paragraph={{ rows: 8 }} title={false} />}>
        <PermissionGuard
          permission="hr:contract:read"
          fallback={<Alert type="warning" showIcon title="您没有劳动合同台账的查看权限，请联系管理员赋权。" />}
        >
          <ContractWorkspace />
        </PermissionGuard>
      </Suspense>
    </>
  )
}
