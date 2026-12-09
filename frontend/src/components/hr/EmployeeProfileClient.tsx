'use client'

// 员工档案页外壳：三个页签（档案名册 / 转正管理 / 信息收集）+ 名册的查询编排。
// 页面承载三件事——全员名册查询导出、转正事务、新员工信息收集——并列为页签并带上数量，
// 一眼看清这个页面能办什么。转正与信息收集的列表数据也在外壳里取（页签角标与表格共用）。
//
// 名册的列表状态 = 网址的镜像：部门范围 / 状态 / 关键词 / 当前页签都写进网址，
// 从完整档案页返回、编制页下钻、别人发来的带筛选链接都能回到原视图。
// 字段级筛选的值本体也在这里（列表查询与导出共用同一份口径）。

import { useEffect, useMemo, useState, type CSSProperties, type ReactNode } from 'react'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import { App, Button, Space, Tabs } from 'antd'
import { AuditOutlined, DownloadOutlined, FormOutlined, SyncOutlined, TeamOutlined } from '@ant-design/icons'
import type { Department, Employee, EmployeeFieldFilters, EmployeeFilterOptions, EmployeeSyncBanner } from '@/types/hr'
import { exportEmployees, triggerEmployeeSync } from '@/actions/hr'
import { downloadBase64File, fieldFiltersToParams } from '@/lib/hr'
import {
  useDebouncedCallback, useEmployeeList, useHasPermission, useHrDepartments, useHrFilterOptions,
  useInfoCollections, useProbationReviews,
} from '@/hooks/hr'
import EmployeeTable from './EmployeeTable'
import EmployeeForm from './EmployeeForm'
import ProfileToolbar from './employee/ProfileToolbar'
import ColumnSettings, { useProfileColumnSettings } from './employee/ColumnSettings'
import { FilterChips, FilterPopover } from './employee/columnFilters'
import ProbationWorkspace, { countProbationHrActions } from './employee/ProbationWorkspace'
import InfoCollectionWorkspace, { countPendingReviews } from './employee/InfoCollectionWorkspace'
import styles from './employee/employee.module.css'

interface EmployeeProfileClientProps {
  /** 多维表格同步启用时传入：页面转只读展示 */
  syncInfo?: EmployeeSyncBanner
  /** 不带筛选的全员人数（服务端取），显示在「档案名册」页签上 */
  rosterTotal?: number | null
  /** 服务端下发的名册第一页：首屏直接渲染，不再挂载后重查 */
  initialEmployees?: Employee[]
  initialTotal?: number
  /** 服务端下发的部门表 / 筛选选项：省掉挂载后的两次往返 */
  initialDepartments?: Department[]
  initialFilterOptions?: EmployeeFilterOptions
}

/** 合成范围「未归类」在网址里的写法（部门为空或不在部门表中的员工；不是真实部门——部门表里那个叫「未分类」） */
const UNCATALOGED_PARAM = '未归类'

const VIEW_KEYS = ['roster', 'probation', 'collection'] as const
type View = (typeof VIEW_KEYS)[number]

const readView = (raw: string | null): View => (VIEW_KEYS.includes(raw as View) ? (raw as View) : 'roster')

// 三个能力区的识别色（DESIGN.md 过渡色 + 同色系深一档的字色），只用在页签的图标底上
const TINTS: Record<View, { bg: string; text: string }> = {
  roster: { bg: 'var(--color-tint-lavender)', text: '#391c57' },
  probation: { bg: 'var(--color-tint-peach)', text: '#793400' },
  collection: { bg: 'var(--color-tint-sky)', text: '#005bab' },
}

function TabLabel({ view, icon, text, count, alert }: {
  view: View
  icon: ReactNode
  text: string
  count?: number
  /** 计数是待办（需要人事动手）时用提醒色 */
  alert?: boolean
}) {
  return (
    <span className={styles.tabLabel}>
      <span
        className={styles.tabIcon}
        style={{ '--tint': TINTS[view].bg, '--tint-text': TINTS[view].text } as CSSProperties}
        aria-hidden="true"
      >
        {icon}
      </span>
      {text}
      {count != null && count > 0 && (
        <span className={alert ? `${styles.tabCount} ${styles.tabCountAlert}` : styles.tabCount}>{count}</span>
      )}
    </span>
  )
}

export default function EmployeeProfileClient({
  syncInfo, rosterTotal, initialEmployees, initialTotal, initialDepartments, initialFilterOptions,
}: EmployeeProfileClientProps) {
  const { message } = App.useApp()
  const router = useRouter()
  const pathname = usePathname()
  const searchParams = useSearchParams()
  const urlDept = searchParams.get('department') ?? ''
  const urlStatus = searchParams.get('status') ?? ''
  const urlKeyword = searchParams.get('keyword') ?? ''
  const urlView = readView(searchParams.get('view'))

  const syncMode = Boolean(syncInfo)
  // 「立即同步」后端要求系统配置权限
  const canSync = useHasPermission('hr:settings:manage')

  const [formOpen, setFormOpen] = useState(false)
  const [editingEmployee, setEditingEmployee] = useState<Employee | null>(null)
  // 字段级筛选（筛选浮层的值本体；列表查询与导出共用同一份口径）
  const [filters, setFilters] = useState<EmployeeFieldFilters>({})
  const [syncing, setSyncing] = useState(false)
  // 列设置：默认「常用列」，选择持久化在本地（employee/ColumnSettings）
  const columnSettings = useProfileColumnSettings()

  // ── 列表状态 = 网址的镜像 ──
  // 部门范围存「部门名」而不是 id：这样初始化时不必等部门表加载完成。
  const [activeDept, setActiveDept] = useState<string>(urlDept) // '' = 全公司
  const [status, setStatus] = useState<string>(urlStatus)
  const [keyword, setKeyword] = useState<string>(urlKeyword)
  const [view, setView] = useState<View>(urlView)

  // 防抖搜索：停止输入 300ms 才写入 keyword 触发查询，避免逐键请求乱序
  const { run: debouncedSetKeyword, cancel: cancelKeywordDebounce } = useDebouncedCallback(
    (val: string) => setKeyword(val),
    300,
  )

  const { departments, refresh: refreshDepartments } = useHrDepartments({ initialData: initialDepartments })
  const { filterOptions, refresh: refreshFilterOptions } = useHrFilterOptions({ initialData: initialFilterOptions })
  const probation = useProbationReviews()
  const collection = useInfoCollections()

  // 「未归类」：部门为空或不在部门表中的人员。它不是部门，activeDepartment 为空，
  // 靠 uncategorizedOnly 走后端专用过滤
  const isUncategorized = activeDept === UNCATALOGED_PARAM
  const activeDepartment = isUncategorized ? '' : activeDept

  const {
    employees, total, page, pageSize, loading, onPaginationChange, refresh: refreshList,
  } = useEmployeeList({
    keyword,
    department: activeDepartment,
    status,
    uncategorizedOnly: isUncategorized,
    filters,
  }, initialEmployees ? { employees: initialEmployees, total: initialTotal ?? 0 } : undefined)

  // 网址被外部改变（点侧边栏的裸链接、浏览器前进后退）时以网址为准恢复筛选。
  // 用「渲染期回同步」而不是 effect；页面自己 router.replace 写入的网址与当前状态必然一致，
  // 不回灌（否则打字过程中旧的网址晚到一步，会把关键词弹回旧值造成吃字）。
  const urlSig = `${urlView}\u0000${urlDept}\u0000${urlStatus}\u0000${urlKeyword}`
  const stateSig = `${view}\u0000${activeDept}\u0000${status}\u0000${keyword.trim()}`
  const [prevUrlSig, setPrevUrlSig] = useState(urlSig)
  if (urlSig !== prevUrlSig) {
    setPrevUrlSig(urlSig)
    if (urlSig !== stateSig) {
      setView(urlView)
      setActiveDept(urlDept)
      setStatus(urlStatus)
      setKeyword(urlKeyword)
    }
  }

  // 筛选变化后把 当前页签 / 部门 / 状态 / 关键词 镜像到网址（replace，不新增历史；关键词已防抖）
  useEffect(() => {
    const next = new URLSearchParams()
    if (view !== 'roster') next.set('view', view)
    if (isUncategorized) next.set('department', UNCATALOGED_PARAM)
    else if (activeDepartment) next.set('department', activeDepartment)
    if (status) next.set('status', status)
    const kw = keyword.trim()
    if (kw) next.set('keyword', kw)
    const target = next.toString()
    if (searchParams.toString() !== target) {
      router.replace(target ? `${pathname}?${target}` : pathname, { scroll: false })
    }
  }, [view, activeDepartment, isUncategorized, status, keyword, pathname, searchParams, router])

  const handleRefresh = () => {
    refreshList()
    refreshDepartments()
    refreshFilterOptions()
  }

  const handleExport = async () => {
    try {
      // 与列表查询同口径传参，导出内容 = 当前筛选结果，避免「以为导的是筛选结果」
      const r = await exportEmployees({
        keyword: keyword.trim() || undefined,
        department: activeDepartment || undefined,
        status: status || undefined,
        uncategorized_only: isUncategorized || undefined,
        ...fieldFiltersToParams(filters),
      })
      downloadBase64File(r.base64, r.filename)
      message.success(`已按当前筛选导出 ${total} 条`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出失败')
    }
  }

  const handleSyncNow = async () => {
    setSyncing(true)
    try {
      const d = await triggerEmployeeSync()
      const s = d.data || {}
      message.success(
        `同步完成：新增 ${s.created ?? 0}，更新 ${s.updated ?? 0}，删除 ${s.deleted ?? 0}，共 ${s.total ?? 0} 条`,
        6,
      )
      handleRefresh()
      // 页头的「上次同步时间」和页签上的全员人数是服务端取的，同步后重取一次
      router.refresh()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '同步失败')
    } finally {
      setSyncing(false)
    }
  }

  const handleEdit = (employee: Employee) => {
    setEditingEmployee(employee)
    setFormOpen(true)
  }

  const handleKeywordCommit = (val: string) => {
    cancelKeywordDebounce()
    setKeyword(val.trim())
  }

  // 部门下拉：此前是 39 个部门页签，1366 宽度下只露出 6 个，其余挤在「…」里
  const deptOptions = useMemo(
    () => [
      { value: '', label: '全公司' },
      ...departments.map((d) => ({ value: d.name, label: d.name })),
      { value: UNCATALOGED_PARAM, label: '未归类' },
    ],
    [departments],
  )

  const probationBadge = countProbationHrActions(probation.items)
  const collectionBadge = countPendingReviews(collection.items)

  return (
    <div className={styles.page}>
      <Tabs
        className={styles.tabs}
        activeKey={view}
        onChange={(key) => setView(key as View)}
        tabBarExtraContent={view === 'roster' ? {
          right: (
            <Space>
              {syncMode && canSync && (
                <Button icon={<SyncOutlined />} loading={syncing} onClick={handleSyncNow}>
                  立即同步
                </Button>
              )}
              <Button icon={<DownloadOutlined />} onClick={handleExport}>
                导出 Excel
              </Button>
            </Space>
          ),
        } : undefined}
        items={[
          {
            key: 'roster',
            label: <TabLabel view="roster" icon={<TeamOutlined />} text="档案名册" count={rosterTotal ?? undefined} />,
            children: (
              <EmployeeTable
                loading={loading}
                employees={employees}
                total={total}
                page={page}
                pageSize={pageSize}
                onPageChange={onPaginationChange}
                onEdit={handleEdit}
                syncMode={syncMode}
                hiddenColumns={columnSettings.hiddenSet}
                toolbar={(
                  <ProfileToolbar
                    keyword={keyword}
                    onKeywordInput={debouncedSetKeyword}
                    onKeywordCommit={handleKeywordCommit}
                    status={status}
                    onStatusChange={(value) => setStatus(value || '')}
                    department={activeDept}
                    onDepartmentChange={setActiveDept}
                    departmentOptions={deptOptions}
                    filterControl={(
                      <FilterPopover options={filterOptions} filters={filters} onChange={setFilters} />
                    )}
                    side={(
                      <ColumnSettings
                        hiddenSet={columnSettings.hiddenSet}
                        hiddenCount={columnSettings.hiddenCount}
                        onChange={columnSettings.setHiddenKeys}
                        onShowCommon={columnSettings.showCommon}
                        onShowAll={columnSettings.showAll}
                      />
                    )}
                    onRefresh={handleRefresh}
                  />
                )}
                chips={<FilterChips filters={filters} onChange={setFilters} />}
              />
            ),
          },
          {
            key: 'probation',
            label: (
              <TabLabel
                view="probation"
                icon={<AuditOutlined />}
                text="转正管理"
                count={probationBadge}
                alert
              />
            ),
            children: (
              <ProbationWorkspace items={probation.items} loading={probation.loading} reload={probation.reload} />
            ),
          },
          {
            key: 'collection',
            label: (
              <TabLabel
                view="collection"
                icon={<FormOutlined />}
                text="信息收集"
                count={collectionBadge}
                alert
              />
            ),
            children: (
              <InfoCollectionWorkspace
                items={collection.items}
                loading={collection.loading}
                reload={collection.reload}
              />
            ),
          },
        ]}
      />

      {/* 同步模式下档案在飞书维护，不提供新建 / 编辑 */}
      {!syncMode && (
        <EmployeeForm
          open={formOpen}
          employee={editingEmployee}
          onClose={() => setFormOpen(false)}
          onSuccess={() => refreshList()}
        />
      )}
    </div>
  )
}
