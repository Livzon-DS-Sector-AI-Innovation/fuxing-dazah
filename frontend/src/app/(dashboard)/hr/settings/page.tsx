import { Suspense } from 'react'
import { Skeleton } from 'antd'
import { fetchEmployeeSyncConfig } from '@/actions/hr'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import SettingsWorkspace from '@/components/hr/settings/SettingsWorkspace'
import { PageHeading } from '@/components/shared/PageHeading'

// 系统配置：左侧按数据 / 提醒 / 业务流程 / 邮件分组的导航，右侧是当前分区的配置。
// 多维表格同步的配置放在这里（原先在员工档案页顶部），员工档案页只留数据来源说明和「立即同步」。
export default async function SettingsPage() {
  // 同步配置服务端直取，给「多维表格同步」分区作初始值；读取失败（无权限 / 后端异常）按空处理
  const syncConfig = await fetchEmployeeSyncConfig()
    .then((res) => res.data ?? null)
    .catch(() => null)

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeading
        className="shrink-0"
        title="系统配置"
        subtitle="人事模块的数据来源、提醒、流程与权限设置"
        actions={<PageGuideButton />}
      />
      <Suspense fallback={<Skeleton active paragraph={{ rows: 8 }} title={false} />}>
        <SettingsWorkspace initialSyncConfig={syncConfig} />
      </Suspense>
    </div>
  )
}
