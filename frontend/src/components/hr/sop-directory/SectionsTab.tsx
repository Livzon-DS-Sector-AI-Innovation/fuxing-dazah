'use client'

// 文件板块：按部门列出 QA 文件目录的板块（管理制度、物料检验…），点开一个板块看它下面的文件
// （按适用对象分组）。培训管理员可以增删板块、给板块添加 / 移除文件；文件只能从 SOP 目录里引用，
// 不能在这里新建。上传目录文件时按文件名自动建板块。

import { useEffect, useMemo, useState } from 'react'
import { App, Button, Empty, Input, Segmented, Select, Space, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined, ReloadOutlined, SearchOutlined, UploadOutlined } from '@ant-design/icons'
import { deleteSopSection } from '@/actions/hr'
import { fetchSopSections } from '@/lib/api/hr/sopDirectory'
import { useDebounce } from '@/hooks/hr'
import type { SopSection } from '@/types/hr/sopDirectory'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import SectionDetailDrawer, { type SectionTarget } from './SectionDetailDrawer'
import SectionFormModal from './SectionFormModal'
import { TabNote, withCount } from './SopCells'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

/** 状态筛选：空板块 = 手工新建后还没添加文件 */
type StateFilter = 'all' | 'filled' | 'empty'

const isEmpty = (s: SopSection) => s.item_count === 0

interface Props {
  /** 页签是否在前台：只在被看到时取数 */
  active: boolean
  canManage: boolean
  /** 部门筛选下拉的选项：可见部门（培训管理员看得到全部部门的板块） */
  departments: string[]
  /** 新建板块可选的部门：恒为授权部门——写操作按它收口 */
  managedDepartments: string[]
  /** 上传导入完成后定位到这个部门 */
  defaultDepartment?: string
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
  /** 本页签里发生了写操作 */
  onChanged: () => void
  /** 空状态里的「上传目录文件」 */
  onUpload: () => void
}

export default function SectionsTab({
  active, canManage, departments, managedDepartments, defaultDepartment, refreshSeq, onChanged, onUpload,
}: Props) {
  const { message, modal } = App.useApp()
  const [department, setDepartment] = useState<string | undefined>(defaultDepartment || undefined)
  const [search, setSearch] = useState('')
  // 输入停一下再去搜：边敲边筛，不每敲一个字发一次请求
  const keyword = useDebounce(search.trim(), 300)
  const [state, setState] = useState<StateFilter>('all')
  const [page, setPage] = useState(1)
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

  // 状态筛选只分「有没有文件」，在前端筛；计数按当前部门 / 关键词筛出来的这一批算
  const emptyCount = useMemo(() => sections.filter(isEmpty).length, [sections])
  const visible = useMemo(() => {
    if (state === 'all') return sections
    return sections.filter((s) => (state === 'empty' ? isEmpty(s) : !isEmpty(s)))
  }, [sections, state])

  // 2026-12-23 起培训管理员看得到全部部门的板块，写操作仍限授权部门：
  // 行上的「改名 / 删除」按接口下发的 can_manage 显隐（r.can_manage=undefined 时
  // 视为可管——兼容没有它的旧响应）
  const actionColumn: ColumnsType<SopSection> = [
    {
      title: '操作',
      key: 'actions',
      width: 132,
      render: (_, r) =>
        r.can_manage === false ? null : (
          <Space size={4}>
            <Button
              type="text"
              size="small"
              onClick={(e) => { e.stopPropagation(); openRename(r) }}
            >
              改名
            </Button>
            <Button
              type="text"
              size="small"
              danger
              loading={deletingIds.includes(r.id)}
              onClick={(e) => { e.stopPropagation(); handleDelete(r) }}
            >
              删除
            </Button>
          </Space>
        ),
    },
  ]

  const columns: ColumnsType<SopSection> = [
    {
      title: '板块',
      key: 'name',
      render: (_, r) => (
        <div className={styles.cellStack}>
          <button
            type="button"
            className={styles.nameButton}
            // 整行点了也打开；这里拦住冒泡，免得同一次点击开两遍
            onClick={(e) => { e.stopPropagation(); openSection(r) }}
          >
            {r.name}
          </button>
          {/* 按部门筛过以后每行都是同一个部门，次行就不重复了 */}
          {!department && <span className={styles.cellSecondary}>{r.department}</span>}
        </div>
      ),
    },
    {
      title: '适用对象',
      key: 'groups',
      width: 104,
      align: 'right',
      render: (_, r) => (isEmpty(r)
        ? <span className={styles.cellMuted}>—</span>
        : <span className={styles.cellNum}>{r.group_count}</span>),
    },
    {
      title: '文件',
      key: 'items',
      width: 104,
      align: 'right',
      // 「没有」的状态用灰字（与登记表的「时间未填」同一写法），胶囊留给真实状态
      render: (_, r) => (isEmpty(r)
        ? <span className={styles.cellMuted}>空板块</span>
        : <span className={styles.cellNum}>{r.item_count}</span>),
    },
    ...(canManage ? actionColumn : []),
  ]

  const filtered = Boolean(department || keyword || state !== 'all')
  const emptyDescription = failed
    ? '板块列表没有加载出来。'
    : filtered
      ? '没有符合条件的板块。'
      : '还没有板块。上传 QA 下发的 GMP 文件目录，会按文件里的板块自动建立；也可以先手动新增一个空板块。'

  return (
    <div className="flex flex-col gap-3">
      <TabNote>
        板块是 QA 文件目录的收纳单位（管理制度、物料检验…）。点板块打开它下面的文件，按适用对象分组；
        上传目录文件时按文件名自动建板块。
      </TabNote>

      <div className={styles.toolbar}>
        <Select
          style={{ width: 200 }}
          aria-label="部门"
          placeholder="全部部门"
          allowClear
          showSearch
          optionFilterProp="label"
          value={department}
          onChange={(value: string | undefined) => { setDepartment(value || undefined); setPage(1) }}
          options={departments.map((name) => ({ value: name, label: name }))}
        />
        <Input
          allowClear
          aria-label="搜索板块"
          placeholder="搜索板块名称"
          style={{ width: 240 }}
          prefix={<SearchOutlined className="text-[var(--color-stone)]" />}
          value={search}
          onChange={(e) => { setSearch(e.target.value); setPage(1) }}
        />
        <Segmented
          value={state}
          onChange={(v) => { setState(v as StateFilter); setPage(1) }}
          options={[
            { value: 'all', label: withCount('全部', sections.length) },
            { value: 'filled', label: withCount('有文件', sections.length - emptyCount) },
            { value: 'empty', label: withCount('空板块', emptyCount) },
          ]}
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
          dataSource={failed ? [] : visible}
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
            current: page,
            pageSize: PAGE_SIZE,
            total: visible.length,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 个板块`,
            onChange: setPage,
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
        // 默认部门只带授权部门里的（筛选可能停在别人部门的板块上，那不能当新建默认值）
        defaultDepartment={
          department && managedDepartments.includes(department) ? department : undefined
        }
        departments={managedDepartments}
        onClose={() => setFormOpen(false)}
        onSaved={handleSaved}
      />
    </div>
  )
}
