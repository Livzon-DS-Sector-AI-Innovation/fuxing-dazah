'use client'

// SOP 目录（重制）：页签外壳 + 上传导入。四个页签各管各的数据，切走的页签保持挂载。
// - 文件板块：QA 文件目录的收纳单位（管理制度、物料检验…），上传目录文件自动建，
//   写操作归 SOP 文件管理员（2026-12-29 起培训管理员只读）；
// - 岗位目录：检验员这类真岗位，勾选文件板块得到培训文件清单（培训管理员可增删岗位）；
// - SOP 目录：全公司的文件清单，只由上传目录文件写入；
// - 过时文件库：已作废的编号，上传时自动剔除。
// 任何一个页签里发生过写操作（导入、改板块 / 岗位、登记 / 移出过时），刷新计数 +1，
// 在前台的页签据此重拉——过时库里的一笔登记会同时影响板块、岗位清单和 SOP 目录。

import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Tabs, type TabsProps } from 'antd'
import { UploadOutlined } from '@ant-design/icons'
import { fetchSopDirectoryDepartmentOptions } from '@/lib/api/hr/sopDirectory'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { useHasPermission } from '@/hooks/hr'
import type { SopImportResult } from '@/types/hr/sopDirectory'
import DocumentsTab from './DocumentsTab'
import ImportCatalogModal from './ImportCatalogModal'
import ImportResultModal from './ImportResultModal'
import ObsoleteTab from './ObsoleteTab'
import PositionsTab from './PositionsTab'
import SectionsTab from './SectionsTab'
import { TabLabel } from './SopCells'
import { useSopDirectoryCounts } from './useSopDirectoryCounts'

type TabKey = 'sections' | 'positions' | 'documents' | 'obsolete'

export default function SopDirectoryClient() {
  // 水合安全的权限判断：写操作按钮按它出现（2026-12-29 口径）。
  // 文件侧三块（文件板块增删改名/板块文件增删、上传导入、过时文件库）只归 SOP 文件管理员
  // （hr:training:sop_catalog:manage）——培训管理员整体收回，只有查看；
  // 岗位目录的写操作仍 = 培训管理 或 独立的岗位目录权限（培训管理员只管自己部门）
  const canManage = useHasPermission('hr:training:sop_catalog:manage')
  const canManagePositions = useHasPermission('hr:training:manage', 'hr:training:position:manage')

  const [activeTab, setActiveTab] = useState<TabKey>('sections')
  // 可见部门（筛选下拉）：2026-12-23 起管理员看得到全部部门的板块 / 文件，给全部
  const [departments, setDepartments] = useState<string[]>([])
  // 可管部门（新建板块 / 岗位、上传目录文件的下拉）：恒为授权部门，写操作按它收口
  const [managedDepartments, setManagedDepartments] = useState<string[]>([])
  // 部门选项拉不到不阻断页面：上传和新增板块 / 岗位时可以直接输入部门名
  const [departmentsFailed, setDepartmentsFailed] = useState(false)
  const [refreshSeq, setRefreshSeq] = useState(0)

  // 上传导入：弹窗每打开一次换一个 key（已选文件不带到下一次）；导入完成后记下结果和部门
  const [importOpen, setImportOpen] = useState(false)
  const [importKey, setImportKey] = useState(0)
  const [importOutcome, setImportOutcome] = useState<{ department: string; result: SopImportResult } | null>(null)
  const [resultOpen, setResultOpen] = useState(false)
  // 导入完成后文件板块定位到那个部门：换 key 让页签带着新的默认部门重新挂载
  const [focusDepartment, setFocusDepartment] = useState<string | undefined>()
  const [sectionsKey, setSectionsKey] = useState(0)
  // 页签标签上的数量：跟着 refreshSeq 重取，任何一个页签里的写操作之后都会变
  const counts = useSopDirectoryCounts(refreshSeq)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopDirectoryDepartmentOptions()
        if (cancelled) return
        setDepartments(r.data || [])
        setManagedDepartments(r.managed || [])
        setDepartmentsFailed(false)
      } catch {
        if (!cancelled) setDepartmentsFailed(true)
      }
    })()
    return () => { cancelled = true }
  }, [])

  const handleImported = useCallback((department: string, result: SopImportResult) => {
    setImportOpen(false)
    setImportOutcome({ department, result })
    setResultOpen(true)
    setFocusDepartment(department)
    setSectionsKey((k) => k + 1)
    setRefreshSeq((n) => n + 1)
    setActiveTab('sections')
    // 导入的部门可能是首屏下拉里没有的新部门：刷新部门选项，新增板块/岗位、再导入才选得到
    fetchSopDirectoryDepartmentOptions()
      .then((r) => {
        setDepartments(r.data || [])
        setManagedDepartments(r.managed || [])
      })
      .catch(() => { /* 刷新失败保留现有选项，不阻断导入结果展示 */ })
  }, [])

  const items: TabsProps['items'] = [
    {
      key: 'sections',
      label: <TabLabel name="文件板块" count={counts.sections} />,
      children: (
        <SectionsTab
          key={sectionsKey}
          active={activeTab === 'sections'}
          canManage={canManage}
          departments={departments}
          managedDepartments={managedDepartments}
          defaultDepartment={focusDepartment}
          refreshSeq={refreshSeq}
          onChanged={() => setRefreshSeq((n) => n + 1)}
          onUpload={() => { setImportKey((k) => k + 1); setImportOpen(true) }}
        />
      ),
    },
    {
      key: 'positions',
      label: <TabLabel name="岗位目录" count={counts.positions} />,
      children: (
        <PositionsTab
          active={activeTab === 'positions'}
          canManage={canManagePositions}
          departments={managedDepartments}
          refreshSeq={refreshSeq}
          onChanged={() => setRefreshSeq((n) => n + 1)}
        />
      ),
    },
    {
      key: 'documents',
      label: <TabLabel name="SOP目录" count={counts.documents} />,
      children: (
        <DocumentsTab
          active={activeTab === 'documents'}
          departments={departments}
          refreshSeq={refreshSeq}
        />
      ),
    },
    {
      key: 'obsolete',
      label: <TabLabel name="过时文件库" count={counts.obsolete} />,
      children: (
        <ObsoleteTab
          active={activeTab === 'obsolete'}
          canManage={canManage}
          departments={departments}
          refreshSeq={refreshSeq}
          onChanged={() => setRefreshSeq((n) => n + 1)}
        />
      ),
    },
  ]

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="SOP目录"
        description="上传 QA 的 GMP 文件目录建立全公司文件清单并按板块收纳；岗位勾选板块得到培训文件清单，过时的编号进过时文件库。"
        actions={
          <>
            {canManage && (
              <Button
                type="primary"
                icon={<UploadOutlined />}
                onClick={() => { setImportKey((k) => k + 1); setImportOpen(true) }}
              >
                上传目录文件
              </Button>
            )}
            <PageGuideButton />
          </>
        }
      />

      {departmentsFailed && (
        <Alert
          type="warning"
          showIcon
          title="部门列表没有加载出来"
          description="上传目录文件、新增板块 / 岗位时可以直接输入部门名；也可以刷新页面重试。"
        />
      )}

      <Tabs
        activeKey={activeTab}
        onChange={(key) => setActiveTab(key as TabKey)}
        // 常驻：切回来时筛选条件和滚动位置都还在
        destroyOnHidden={false}
        items={items}
      />

      {canManage && (
        <ImportCatalogModal
          key={importKey}
          open={importOpen}
          departments={managedDepartments}
          defaultDepartment={focusDepartment}
          onClose={() => setImportOpen(false)}
          onImported={handleImported}
        />
      )}
      <ImportResultModal
        open={resultOpen}
        result={importOutcome?.result ?? null}
        department={importOutcome?.department ?? ''}
        onClose={() => setResultOpen(false)}
      />
    </div>
  )
}
