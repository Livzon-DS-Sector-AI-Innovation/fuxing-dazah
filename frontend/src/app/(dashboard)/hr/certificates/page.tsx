import { Alert } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PermissionGuard } from '@/components/permission/PermissionGuard'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import CertificatesLedgerClient from '@/components/hr/certificates/CertificatesLedgerClient'

// 证件资料库：页头 + 四个页签（证件台账 / 缺件清单 / 调阅记录 / 应交配置），交互都在客户端组件里。
export default function CertificatesPage() {
  return (
    <>
      <PageHeading
        title="证件资料库"
        subtitle="员工的证件扫描件按人和类别归档在这里：查看、下载原件，查谁还没交证件、去催收。"
        actions={<PageGuideButton />}
      />
      <PermissionGuard
        permission="hr:certificate:read"
        fallback={<Alert type="warning" showIcon title="您没有证件资料库的查看权限，请联系管理员赋权。" />}
      >
        <CertificatesLedgerClient />
      </PermissionGuard>
    </>
  )
}
