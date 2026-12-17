'use client'

// 岗位目录：按部门列出真岗位（检验员这类），点开一个岗位勾选它要挂的文件板块。
// 培训管理员可以增删岗位；岗位的文件清单 = 所挂板块文件的并集，板块在「文件板块」页签维护。
// 行上「目录清单」是另一份：培训管理员自己维护、可自由增删改排序的清单明细，按模板导出
// 《员工培训目录清单》；工具条的「批量导出目录清单」按当前筛选给每个岗位各出一份、打包 zip。

import { useEffect, useState } from 'react'
import { App, Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  FileTextOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import { deleteSopPosition, exportSopPositionCatalogBatch } from '@/actions/hr'
import { fetchSopPositions } from '@/lib/api/hr/sopDirectory'
import { downloadBase64File } from '@/lib/hr'
import type { SopPosition } from '@/types/hr/sopDirectory'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import PositionCatalogDrawer from './PositionCatalogDrawer'
import PositionDetailDrawer, { type PositionTarget } from './PositionDetailDrawer'
import PositionFormModal from './PositionFormModal'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

interface Props {
  /** 页签是否在前台：只在被看到时取数 */
  active: boolean
  canManage: boolean
  departments: string[]
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
  /** 本页签里发生了写操作 */
  onChanged: () => void
}

const departmentColumn: ColumnsType<SopPosition> = [
  { title: '部门', dataIndex: 'department', key: 'department', width: 200 },
]

const countColumns: ColumnsType<SopPosition> = [
  {
    title: '板块',
    key: 'sections',
    width: 90,
    align: 'right',
    render: (_, r) => <span className={styles.cellNum}>{r.section_count}</span>,
  },
  {
    title: '文件',
    key: 'files',
    width: 90,
    align: 'right',
    render: (_, r) => <span className={styles.cellNum}>{r.file_count}</span>,
  },
]

export default function PositionsTab({
  active, canManage, departments, refreshSeq, onChanged,
}: Props) {
  const { message, modal } = App.useApp()
  const [department, setDepartment] = useState<string | undefined>(undefined)
  const [keyword, setKeyword] = useState('')
  const [positions, setPositions] = useState<SopPosition[]>([])
  // 屏上这批数据对应的查询条件；null = 还没加载过
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  // 加载失败不能显示成「还没有岗位」：单独记下来
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  const [deletingIds, setDeletingIds] = useState<string[]>([])

  const [drawerTarget, setDrawerTarget] = useState<PositionTarget | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  // 目录清单抽屉：与板块抽屉各开各的
  const [catalogTarget, setCatalogTarget] = useState<PositionTarget | null>(null)
  const [catalogOpen, setCatalogOpen] = useState(false)

  // 表单弹窗每打开一次换一个 key：表单从初始值重新来，不靠 effect 同步
  const [formOpen, setFormOpen] = useState(false)
  const [formKey, setFormKey] = useState(0)
  const [formMode, setFormMode] = useState<'create' | 'rename'>('create')
  const [formPosition, setFormPosition] = useState<SopPosition | null>(null)

  // 正在加载 = 页签在前台、且屏上数据对应的条件已不是当前条件
  const queryKey = JSON.stringify([department, keyword, refreshSeq, refreshTick])
  const loading = active && loadedKey !== queryKey

  useEffect(() => {
    if (!active) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopPositions({ department, keyword: keyword || undefined })
        if (cancelled) return
        setPositions(r.data || [])
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [active, department, keyword, refreshSeq, refreshTick, queryKey])

  const openPosition = (position: PositionTarget) => {
    setDrawerTarget(position)
    setDrawerOpen(true)
  }

  const openCatalog = (position: PositionTarget) => {
    setCatalogTarget(position)
    setCatalogOpen(true)
  }

  // 批量导出：按当前筛选给每个岗位各出一份目录清单，打包 zip；口径与提示里说的一致
  const handleBatchExport = () => {
    const scope = [
      department ? `部门「${department}」` : '全部部门',
      keyword ? `岗位名称含「${keyword}」` : '',
    ].filter(Boolean).join('，')
    modal.confirm({
      title: '批量导出目录清单？',
      content: `按当前筛选（${scope}，共 ${positions.length} 个岗位）给每个岗位各生成一份「员工培训目录清单」，打包成一个 zip。保存过清单的用保存的明细，没保存过的按所挂板块的文件并集现算；没有明细的岗位不会出现在压缩包里。`,
      okText: '导出',
      cancelText: '取消',
      onOk: async () => {
        try {
          const r = await exportSopPositionCatalogBatch({ department, keyword: keyword || undefined })
          downloadBase64File(r.base64, r.filename || '员工培训目录清单.zip')
        } catch (err) {
          message.error(err instanceof Error ? err.message : '导出失败，请重试')
        }
      },
    })
  }

  const openCreate = () => {
    setFormMode('create')
    setFormPosition(null)
    setFormKey((k) => k + 1)
    setFormOpen(true)
  }

  const openRename = (position: SopPosition) => {
    setFormMode('rename')
    setFormPosition(position)
    setFormKey((k) => k + 1)
    setFormOpen(true)
  }

  const handleSaved = (saved: SopPosition) => {
    setFormOpen(false)
    onChanged()
    // 抽屉正开着的就是它：标题跟着改
    setDrawerTarget((prev) => (prev?.id === saved.id ? { ...prev, name: saved.name } : prev))
    // 新建的岗位是空的，直接打开它接着勾板块
    if (formMode === 'create') openPosition(saved)
  }

  const handleDelete = (position: SopPosition) => {
    modal.confirm({
      title: `删除岗位「${position.name}」？`,
      content: `会连同它勾选的 ${position.section_count} 个板块关联一起删除。板块、板块下的文件和别的岗位不受影响；入职培训里也选不到这个岗位了。`,
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        setDeletingIds((ids) => [...ids, position.id])
        const res = await deleteSopPosition(position.id)
        setDeletingIds((ids) => ids.filter((id) => id !== position.id))
        if (!res.ok) {
          message.error(res.error)
          return
        }
        message.success(res.message || '已删除岗位')
        onChanged()
      },
    })
  }

  // 「目录清单」谁都能点开看、导出；改名 / 删除只有培训管理员有
  const actionColumn: ColumnsType<SopPosition> = [
    {
      title: '操作',
      key: 'actions',
      width: canManage ? 250 : 110,
      render: (_, r) => (
        <div className={styles.cellLine}>
          <Button
            type="link"
            size="small"
            className={styles.rowAction}
            icon={<FileTextOutlined />}
            onClick={(e) => { e.stopPropagation(); openCatalog(r) }}
          >
            目录清单
          </Button>
          {canManage && (
            <>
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
            </>
          )}
        </div>
      ),
    },
  ]

  const nameColumn: ColumnsType<SopPosition> = [
    {
      title: '岗位',
      key: 'name',
      render: (_, r) => (
        <button
          type="button"
          className={styles.nameButton}
          // 整行点了也打开；这里拦住冒泡，免得同一次点击开两遍
          onClick={(e) => { e.stopPropagation(); openPosition(r) }}
        >
          {r.name}
        </button>
      ),
    },
  ]

  const columns: ColumnsType<SopPosition> = [
    ...nameColumn,
    ...(department ? [] : departmentColumn),
    ...countColumns,
    ...actionColumn,
  ]

  const filtered = Boolean(department || keyword)
  const emptyDescription = failed
    ? '岗位列表没有加载出来。'
    : filtered
      ? '没有符合条件的岗位。'
      : '还没有岗位。检验员这类真岗位在这里建，建好后勾选文件板块得到培训文件清单。'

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
          aria-label="搜索岗位"
          placeholder="搜索岗位名称"
          style={{ width: 240 }}
          onSearch={setKeyword}
        />
        <div className={styles.toolbarActions}>
          <Tooltip title="刷新">
            <Button
              aria-label="刷新岗位列表"
              icon={<ReloadOutlined />}
              onClick={() => setRefreshTick((n) => n + 1)}
            />
          </Tooltip>
          <Button
            icon={<DownloadOutlined />}
            disabled={loading || failed || positions.length === 0}
            onClick={handleBatchExport}
          >
            批量导出目录清单
          </Button>
          {canManage && (
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              新增岗位
            </Button>
          )}
        </div>
      </div>

      <div className={styles.table}>
        <Table<SopPosition>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          // 失败时不拿上一次的数据冒充最新结果
          dataSource={failed ? [] : positions}
          scroll={{ x: 760 }}
          onRow={(r) => ({ onClick: () => openPosition(r), style: { cursor: 'pointer' } })}
          locale={{
            emptyText: loading ? null : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyDescription}>
                {failed && (
                  <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
                )}
                {!failed && !filtered && canManage && (
                  <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
                    新增岗位
                  </Button>
                )}
              </Empty>
            ),
          }}
          pagination={{
            defaultPageSize: PAGE_SIZE,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 个岗位`,
          }}
        />
      </div>

      <PositionDetailDrawer
        target={drawerTarget}
        open={drawerOpen}
        canManage={canManage}
        refreshSeq={refreshSeq}
        onClose={() => setDrawerOpen(false)}
        onChanged={onChanged}
        onRename={openRename}
        onOpenCatalog={openCatalog}
      />

      <PositionCatalogDrawer
        target={catalogTarget}
        open={catalogOpen}
        canManage={canManage}
        onClose={() => setCatalogOpen(false)}
      />

      <PositionFormModal
        key={formKey}
        open={formOpen}
        mode={formMode}
        position={formPosition}
        defaultDepartment={department}
        departments={departments}
        onClose={() => setFormOpen(false)}
        onSaved={handleSaved}
      />
    </div>
  )
}
