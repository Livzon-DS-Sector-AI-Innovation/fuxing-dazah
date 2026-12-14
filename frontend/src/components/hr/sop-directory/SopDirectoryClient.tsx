'use client'

// SOP 目录（重制）：页签外壳 + 上传导入。三个页签各管各的数据，切走的页签保持挂载。
// - 岗位管理目录：各部门的岗位，以及每个岗位要培训的文件（培训管理员可增删）；
// - SOP 目录：全公司的文件清单，只由上传目录文件写入；
// - 过时文件库：已作废的编号，上传时自动剔除。
// 任何一个页签里发生过写操作（导入、改岗位、登记 / 移出过时），刷新计数 +1，在前台的页签据此重拉——
// 过时库里的一笔登记会同时改变岗位管理目录和 SOP 目录。

import { useCallback, useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Button, Tabs, Tooltip, type TabsProps } from 'antd'
import { HistoryOutlined, UploadOutlined } from '@ant-design/icons'
import { fetchSopDirectoryDepartmentOptions } from '@/actions/hr'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { useHasPermission } from '@/hooks/hr'
import type { SopImportResult } from '@/types/hr/sopDirectory'
import DocumentsTab from './DocumentsTab'
import ImportCatalogModal from './ImportCatalogModal'
import ImportResultModal from './ImportResultModal'
import ObsoleteTab from './ObsoleteTab'
import PositionsTab from './PositionsTab'

type TabKey = 'positions' | 'documents' | 'obsolete'

const LEGACY_PATH = '/hr/training/sop-catalog/legacy'

export default function SopDirectoryClient() {
  // 水合安全的权限判断：写操作按钮按它出现
  const canManage = useHasPermission('hr:training:manage')
  const router = useRouter()

  const [activeTab, setActiveTab] = useState<TabKey>('positions')
  const [departments, setDepartments] = useState<string[]>([])
  // 部门选项拉不到不阻断页面：上传和新增岗位时可以直接输入部门名
  const [departmentsFailed, setDepartmentsFailed] = useState(false)
  const [refreshSeq, setRefreshSeq] = useState(0)

  // 上传导入：弹窗每打开一次换一个 key（已选文件不带到下一次）；导入完成后记下结果和部门
  const [importOpen, setImportOpen] = useState(false)
  const [importKey, setImportKey] = useState(0)
  const [importOutcome, setImportOutcome] = useState<{ department: string; result: SopImportResult } | null>(null)
  const [resultOpen, setResultOpen] = useState(false)
  // 导入完成后岗位管理目录定位到那个部门：换 key 让页签带着新的默认部门重新挂载
  const [focusDepartment, setFocusDepartment] = useState<string | undefined>()
  const [positionsKey, setPositionsKey] = useState(0)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopDirectoryDepartmentOptions()
        if (cancelled) return
        setDepartments(r.data || [])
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
    setPositionsKey((k) => k + 1)
    setRefreshSeq((n) => n + 1)
    setActiveTab('positions')
  }, [])

  const items: TabsProps['items'] = [
    {
      key: 'positions',
      label: '岗位管理目录',
      children: (
        <PositionsTab
          key={positionsKey}
          active={activeTab === 'positions'}
          canManage={canManage}
          departments={departments}
          defaultDepartment={focusDepartment}
          refreshSeq={refreshSeq}
          onChanged={() => setRefreshSeq((n) => n + 1)}
          onUpload={() => { setImportKey((k) => k + 1); setImportOpen(true) }}
        />
      ),
    },
    {
      key: 'documents',
      label: 'SOP目录',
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
      label: '过时文件库',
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
        description="上传 QA 下发的 GMP 文件目录建立全公司的文件清单，再按岗位维护要培训的文件；过时的编号进过时文件库，上传时自动剔除。"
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
            <Tooltip title="旧版 SOP 目录：「新员工入职培训」的培训内容目前仍从那里取">
              <Button icon={<HistoryOutlined />} onClick={() => router.push(LEGACY_PATH)}>
                旧版目录
              </Button>
            </Tooltip>
            <PageGuideButton />
          </>
        }
      />

      {departmentsFailed && (
        <Alert
          type="warning"
          showIcon
          message="部门列表没有加载出来"
          description="上传目录文件、新增岗位时可以直接输入部门名；也可以刷新页面重试。"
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
          departments={departments}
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
