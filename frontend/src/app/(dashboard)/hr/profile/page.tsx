import { Suspense, cache } from 'react'
import { Skeleton } from 'antd'
import EmployeeProfileClient from '@/components/hr/EmployeeProfileClient'
import {
  fetchDepartmentsAction,
  fetchEmployeeFilterOptionsAction,
  fetchEmployeeSyncConfig,
  fetchEmployeesAction,
} from '@/actions/hr'
import { formatDateTime } from '@/lib/hr'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { SyncSettingsLink } from '@/components/hr/employee/SyncSettingsLink'
import { PageHeading } from '@/components/shared/PageHeading'

// 同步状态服务端直取：决定页头副标题和名册是否只读；
// 读取失败（无权限 / 后端异常）按未启用处理。同步配置本身在「系统配置」页。
const stripEmojiPrefix = (name: string) => name.replace(/^[\p{Extended_Pictographic}\u200d\ufe0f\s]+/u, '')

interface SyncInfo {
  app_token: string
  source_table_id: string
  last_sync_at: string | null
  source_table_name: string
}

// 页头副标题与页身都要同步配置：cache() 保证同一次渲染里只打一次后端
const getSyncInfo = cache(async (): Promise<SyncInfo | undefined> => {
  const res = await fetchEmployeeSyncConfig().catch(() => null)
  const config = res?.data ?? null
  if (!config?.enabled || !config.app_token) return undefined
  return {
    app_token: config.app_token,
    source_table_id: config.source_table_id,
    last_sync_at: config.last_sync_at,
    source_table_name: config.source_table_name ? stripEmojiPrefix(config.source_table_name) : '',
  }
})

// 副标题单独流式：等同步配置的几百毫秒不该挡住标题本身
async function SyncSubtitle() {
  const syncInfo = await getSyncInfo()
  if (!syncInfo) return <>档案在系统内维护，可编辑并登记异动。</>

  const lastSync = syncInfo.last_sync_at ? `上次同步 ${formatDateTime(syncInfo.last_sync_at)}` : '尚未同步'
  return (
    <>
      档案来自飞书多维表格{syncInfo.source_table_name ? `「${syncInfo.source_table_name}」` : ''}，
      每天 16:00 自动同步，{lastSync}。
      <SyncSettingsLink />
    </>
  )
}

// 首屏要用的数据在服务端一次取齐（一次 RTT，并行）：
// 员工第一页 / 部门 / 筛选选项随 HTML 下发，浏览器不再在挂载后逐个发 server action。
// 取不到（无权限 / 后端异常）就传 undefined，交给客户端 hook 自己重试。
async function ProfileContent() {
  const [syncInfo, employeesRes, departmentsRes, filterOptions] = await Promise.all([
    getSyncInfo(),
    fetchEmployeesAction({ page: 1, page_size: 20 }).catch(() => null),
    fetchDepartmentsAction({ page_size: 100 }).catch(() => null),
    fetchEmployeeFilterOptionsAction().catch(() => null),
  ])

  // 页签上的名册人数 = 不带筛选的全员人数，与首屏列表同一次请求顺带取回
  const rosterTotal = employeesRes?.meta?.total ?? null

  return (
    <EmployeeProfileClient
      syncInfo={syncInfo}
      rosterTotal={rosterTotal}
      initialEmployees={employeesRes?.data}
      initialTotal={rosterTotal ?? undefined}
      initialDepartments={departmentsRes?.data}
      initialFilterOptions={filterOptions ?? undefined}
    />
  )
}

function ProfileFallback() {
  return (
    <div className="px-1 pt-2">
      <Skeleton active paragraph={{ rows: 10 }} title={false} />
    </div>
  )
}

export default function EmployeeProfilePage() {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeading
        className="shrink-0"
        title="员工档案"
        subtitle={(
          // 占位与最终文案等高，避免副标题晚到时下方内容跳一下
          <Suspense fallback={<span style={{ visibility: 'hidden' }}>档案在系统内维护，可编辑并登记异动。</span>}>
            <SyncSubtitle />
          </Suspense>
        )}
        actions={<PageGuideButton />}
      />
      <Suspense fallback={<ProfileFallback />}>
        <ProfileContent />
      </Suspense>
    </div>
  )
}
