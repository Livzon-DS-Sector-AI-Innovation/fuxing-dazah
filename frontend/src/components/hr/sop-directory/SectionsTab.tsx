'use client'

// 文件板块：按部门列出 QA 文件目录的板块（管理制度、物料检验…），点开一个板块看它下面的文件
// （按适用对象分组）。培训管理员可以增删板块、给板块添加 / 移除文件；文件只能从 SOP 目录里引用，
// 不能在这里新建。上传目录文件时按文件名自动建板块。

import { useEffect, useState } from 'react'
import { App, Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { deleteSopSection } from '@/actions/hr'
import { fetchSopSections } from '@/lib/api/hr/sopDirectory'
import type { SopSection } from '@/types/hr/sopDirectory'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import SectionDetailDrawer, { type SectionTarget } from './SectionDetailDrawer'
import SectionFormModal from './SectionFormModal'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

interface Props {
  /** 页签是否在前台：只在被看到时取数 */
  active: boolean
  canManage: boolean
  departments: string[]
  /** 上传导入完成后定位到这个部门 */
  defaultDepartment?: string
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
  /** 本页签里发生了写操作 */
  onChanged: () => void
  /** 空状态里的「上传目录文件」 */
  onUpload: () => void
}

const departmentColumn: ColumnsType<SopSection> = [
  { title: '部门', dataIndex: 'department', key: 'department', width: 200 },
]

const countColumns: ColumnsType<SopSection> = [
  {
    title: '适用对象',
    key: 'groups',
    width: 100,
    align: 'right',
    render: (_, r) => <span className={styles.cellNum}>{r.group_count}</span>,
  },
  {
    title: '文件',
    key: 'items',
    width: 100,
    align: 'right',
    render: (_, r) => <span className={styles.cellNum}>{r.item_count}</span>,
  },
]

export default function SectionsTab({
  active, canManage, departments, defaultDepartment, refreshSeq, onChanged, onUpload,
}: Props) {
  const { message, modal } = App.useApp()
  const [department, setDepartment] = useState<string | undefined>(defaultDepartment || undefined)
  const [keyword, setKeyword] = useState('')
  const [sections, setSections] = useState<SopSection[]>([])
  // 屏上这批数据对应的查询条件；null = 还没加载过
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  // 加载失败不能显示成「还没有板块」：单独记下来
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  const [deletingIds, setDeletingIds] = useState<string[]>([])

  const [drawerTarget, setDrawerTarget] = useState<SectionTarget | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)

  // 表单弹窗每打开一次换一个 key：表单从初始值重新来，不靠 effect 同步
  const [formOpen, setFormOpen] = useState(false)
  const [formKey, setFormKey] = useState(0)
  const [formMode, setFormMode] = useState<'create' | 'rename'>('create')
  const [formSection, setFormSection] = useState<SopSection | null>(null)

  // 正在加载 = 页签在前台、且屏上数据对应的条件已不是当前条件
  const queryKey = JSON.stringify([department, keyword, refreshSeq, refreshTick])
  const loading = active && loadedKey !== queryKey

  useEffect(() => {
    if (!active) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopSections({ department, keyword: keyword || undefined })
        if (cancelled) return
        setSections(r.data || [])
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [active, department, keyword, refreshSeq, refreshTick, queryKey])

  const openSection = (section: SectionTarget) => {
    setDrawerTarget(section)
    setDrawerOpen(true)
  }

  const openCreate = () => {
    setFormMode('create')
    setFormSection(null)
    setFormKey((k) => k + 1)
    setFormOpen(true)
  }

  const openRename = (section: SopSection) => {
    setFormMode('rename')
    setFormSection(section)
    setFormKey((k) => k + 1)
    setFormOpen(true)
  }

  const handleSaved = (saved: SopSection) => {
    setFormOpen(false)
    onChanged()
    // 抽屉正开着的就是它：标题跟着改
    setDrawerTarget((prev) => (prev?.id === saved.id ? { ...prev, name: saved.name } : prev))
    // 新建的板块是空的，直接打开它接着添加文件
    if (formMode === 'create') openSection(saved)
  }

  const handleDelete = (section: SopSection) => {
    modal.confirm({
      title: `删除板块「${section.name}」？`,
      content: `会连同它下面的 ${section.item_count} 份文件关联一起删除。SOP 目录里的文件本身不受影响；勾了这个板块的岗位，文件清单会跟着变短。`,
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setDeletingIds((ids) => [...ids, section.id])
        const res = await deleteSopSection(section.id)
        setDeletingIds((ids) => ids.filter((id) => id !== section.id))
        if (!res.ok) {
          message.error(res.error)
          return
        }
        message.success(res.message || '已删除板块')
        onChanged()
      },
    })
  }

  const actionColumn: ColumnsType<SopSection> = [
    {
      title: '操作',
      key: 'actions',
      width: 170,
      render: (_, r) => (
        <div className={styles.cellLine}>
          <Button
            type="link"
            size="small"
            className={styles.rowAction}
            icon={<EditOutlined />}
            onClick={(e) => { e.stopPropagation(); openRename(r) }}
          >
            改名
          </Button>
          <Button
            type="link"
            size="small"
            danger
            className={styles.rowAction}
            icon={<DeleteOutlined />}
            loading={deletingIds.includes(r.id)}
            onClick={(e) => { e.stopPropagation(); handleDelete(r) }}
          >
            删除
          </Button>
        </div>
      ),
    },
  ]

  const nameColumn: ColumnsType<SopSection> = [
    {
      title: '板块',
      key: 'name',
      render: (_, r) => (
        <button
          type="button"
          className={styles.nameButton}
          // 整行点了也打开；这里拦住冒泡，免得同一次点击开两遍
          onClick={(e) => { e.stopPropagation(); openSection(r) }}
        >
          {r.name}
        </button>
      ),
    },
  ]

  const columns: ColumnsType<SopSection> = [
    ...nameColumn,
    ...(department ? [] : departmentColumn),
    ...countColumns,
    ...(canManage ? actionColumn : []),
  ]

  const filtered = Boolean(department || keyword)
  const emptyDescription = failed
    ? '板块列表没有加载出来。'
    : filtered
      ? '没有符合条件的板块。'
      : '还没有板块。上传 QA 下发的 GMP 文件目录，会按文件里的板块自动建立；也可以先手动新增一个空板块。'

  return (
    <div className="flex flex-col gap-4">
      <div className={styles.toolbar}>
        <Select
          style={{ width: 200 }}
          aria-label="部门"
          placeholder="全部部门"
          allowClear
          showSearch
          optionFilterProp="label"
          value={department}
          onChange={(value: string | undefined) => setDepartment(value || undefined)}
          options={departments.map((name) => ({ value: name, label: name }))}
        />
        <Input.Search
          allowClear
          aria-label="搜索板块"
          placeholder="搜索板块名称"
          style={{ width: 240 }}
          onSearch={setKeyword}
        />
        <div className={styles.toolbarActions}>
          <Tooltip title="刷新">
            <Button
              aria-label="刷新板块列表"
              icon={<ReloadOutlined />}
              onClick={() => setRefreshTick((n) => n + 1)}
            />
          </Tooltip>
          {canManage && (
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              新增板块
            </Button>
          )}
        </div>
      </div>

      <div className={styles.table}>
        <Table<SopSection>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          // 失败时不拿上一次的数据冒充最新结果
          dataSource={failed ? [] : sections}
          scroll={{ x: 760 }}
          onRow={(r) => ({ onClick: () => openSection(r), style: { cursor: 'pointer' } })}
          locale={{
            emptyText: loading ? null : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyDescription}>
                {failed && (
                  <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
                )}
                {!failed && !filtered && canManage && (
                  <div className={styles.cellLine}>
                    <Button type="primary" icon={<UploadOutlined />} onClick={onUpload}>
                      上传目录文件
                    </Button>
                    <Button icon={<PlusOutlined />} onClick={openCreate}>
                      新增板块
                    </Button>
                  </div>
                )}
              </Empty>
            ),
          }}
          pagination={{
            defaultPageSize: PAGE_SIZE,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 个板块`,
          }}
        />
      </div>

      <SectionDetailDrawer
        target={drawerTarget}
        open={drawerOpen}
        canManage={canManage}
        refreshSeq={refreshSeq}
        onClose={() => setDrawerOpen(false)}
        onChanged={onChanged}
        onRename={openRename}
      />

      <SectionFormModal
        key={formKey}
        open={formOpen}
        mode={formMode}
        section={formSection}
        defaultDepartment={department}
        departments={departments}
        onClose={() => setFormOpen(false)}
        onSaved={handleSaved}
      />
    </div>
  )
}
