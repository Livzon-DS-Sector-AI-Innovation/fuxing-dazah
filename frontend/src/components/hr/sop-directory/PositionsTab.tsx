'use client'

// 岗位目录：按部门列出真岗位（检验员这类），点开一个岗位勾选它要挂的文件板块。
// 培训管理员可以增删岗位；岗位的文件清单 = 所挂板块文件的并集，板块在「文件板块」页签维护。
// 行上「目录清单」是另一份：培训管理员自己维护、可自由增删改排序的清单明细，按模板导出
// 《员工培训目录清单》；工具条的「批量导出目录清单」按当前筛选给每个岗位各出一份、打包 zip。

import { useEffect, useMemo, useState } from 'react'
import { App, Button, Empty, Input, Segmented, Select, Space, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DownloadOutlined, ImportOutlined, PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { deleteSopPosition, importOrgPositions } from '@/actions/hr'
import { exportSopPositionCatalogBatch, fetchSopPositions } from '@/lib/api/hr/sopDirectory'
import { downloadBlob } from '@/lib/hr/download'
import { useDebounce } from '@/hooks/hr'
import type { SopPosition } from '@/types/hr/sopDirectory'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import PositionCatalogDrawer from './PositionCatalogDrawer'
import PositionDetailDrawer, { type PositionTarget } from './PositionDetailDrawer'
import PositionFormModal from './PositionFormModal'
import { TabNote, withCount } from './SopCells'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

/** 状态筛选：没挂板块的岗位带不出培训内容，入职培训里也选不到 */
type StateFilter = 'all' | 'linked' | 'unlinked'

const isUnlinked = (p: SopPosition) => p.section_count === 0

const UNLINKED_HINT = '还没挂文件板块：点开岗位勾选；没挂板块的岗位在新员工入职培训里选不到'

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

export default function PositionsTab({
  active, canManage, departments, refreshSeq, onChanged,
}: Props) {
  const { message, modal } = App.useApp()
  const [department, setDepartment] = useState<string | undefined>(undefined)
  const [search, setSearch] = useState('')
  // 输入停一下再去搜：边敲边筛，不每敲一个字发一次请求
  const keyword = useDebounce(search.trim(), 300)
  const [state, setState] = useState<StateFilter>('all')
  const [page, setPage] = useState(1)
  const [positions, setPositions] = useState<SopPosition[]>([])
  // 屏上这批数据对应的查询条件；null = 还没加载过
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  // 加载失败不能显示成「还没有岗位」：单独记下来
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  const [deletingIds, setDeletingIds] = useState<string[]>([])
  // 「从人事岗位导入」按钮的加载态
  const [importing, setImporting] = useState(false)
  // 后端下发的「从人事岗位导入」能力位：数据范围受限的管理员看不到入口（review 2nd-3）
  const [canImportOrg, setCanImportOrg] = useState(false)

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
        // 能力位（review 2nd-3）：「从人事岗位导入」只放全量数据范围，受限管理员页面上不显示
        setCanImportOrg(r.canImportOrg === true)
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

  // 批量导出：按当前筛选（部门 / 关键词 / 挂板块状态）给每个岗位各出一份目录清单，打包 zip；
  // 口径与提示里说的一致——状态筛了「未挂板块」就不会把已挂板块的岗位打进包里
  const handleBatchExport = () => {
    const scope = [
      department ? `部门「${department}」` : '全部部门',
      keyword ? `岗位名称含「${keyword}」` : '',
      state === 'linked' ? '已挂板块' : state === 'unlinked' ? '未挂板块' : '',
    ].filter(Boolean).join('，')
    // 状态筛选后的岗位数（与 visible 同口径）：这里不能引用下面的 useMemo——react-compiler
    // 保不住它的 memoization（preserve-manual-memoization），本地按同一条件数一遍
    const visibleCount = state === 'all'
      ? positions.length
      : positions.filter((p) => (state === 'unlinked' ? isUnlinked(p) : !isUnlinked(p))).length
    modal.confirm({
      title: '批量导出目录清单？',
      content: `按当前筛选（${scope}，共 ${visibleCount} 个岗位）给每个岗位各生成一份「员工培训目录清单」，打包成一个 zip。保存过清单的用保存的明细，没保存过的按所挂板块的文件并集现算；没有明细的岗位不会出现在压缩包里。`,
      okText: '导出',
      cancelText: '取消',
      onOk: async () => {
        try {
          const r = await exportSopPositionCatalogBatch({
            department, keyword: keyword || undefined, state,
          })
          downloadBlob(r.blob, r.filename)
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

  // 从人事「岗位管理」带存量职位：名单的职位下拉改读岗位目录后，每个环境第一次用要跑一遍；
  // 只补缺的、可重复点，岗位目录里已有的（含删掉的）不动
  const handleImportOrg = () => {
    modal.confirm({
      title: '从人事岗位导入？',
      content: '把人事「岗位管理」里的存量职位复制进岗位目录，岗位目录里已有的（含已删除的）不动，只补缺的。培训名单的职位下拉读的是岗位目录，每个环境第一次用前需要导一遍；之后两边各管各的，不会再同步。',
      okText: '导入',
      cancelText: '取消',
      onOk: async () => {
        setImporting(true)
        const res = await importOrgPositions()
        setImporting(false)
        if (!res.ok) {
          message.error(res.error)
          return
        }
        const { created, skipped, overlength } = res.data
        // 超长跳过是例外情况，单独点出来（名字超过培训名单职位列的 64 字宽度，建出来选不上）
        if (overlength > 0) {
          message.warning(
            `新增 ${created} 个、跳过 ${skipped} 个（其中 ${overlength} 个名字超过 64 字，没有导入）`,
          )
        } else {
          message.success(`新增 ${created} 个、跳过 ${skipped} 个`)
        }
        onChanged()
      },
    })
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

  // 状态筛选只分「有没有挂板块」，在前端筛；计数按当前部门 / 关键词筛出来的这一批算
  const unlinkedCount = useMemo(() => positions.filter(isUnlinked).length, [positions])
  const visible = useMemo(() => {
    if (state === 'all') return positions
    return positions.filter((p) => (state === 'unlinked' ? isUnlinked(p) : !isUnlinked(p)))
  }, [positions, state])

  // 「目录清单」谁都能点开看、导出；改名 / 删除只有培训管理员有
  const columns: ColumnsType<SopPosition> = [
    {
      title: '岗位',
      key: 'name',
      render: (_, r) => (
        <div className={styles.cellStack}>
          <button
            type="button"
            className={styles.nameButton}
            // 整行点了也打开；这里拦住冒泡，免得同一次点击开两遍
            onClick={(e) => { e.stopPropagation(); openPosition(r) }}
          >
            {r.name}
          </button>
          {/* 按部门筛过以后每行都是同一个部门，次行就不重复了 */}
          {!department && <span className={styles.cellSecondary}>{r.department}</span>}
        </div>
      ),
    },
    {
      title: '板块',
      key: 'sections',
      width: 116,
      align: 'right',
      // 「没有」的状态用灰字（与登记表的「时间未填」同一写法），胶囊留给真实状态
      render: (_, r) => (isUnlinked(r)
        ? (
          <Tooltip title={UNLINKED_HINT}>
            <span className={styles.cellMuted}>未挂板块</span>
          </Tooltip>
        )
        : <span className={styles.cellNum}>{r.section_count}</span>),
    },
    {
      title: '文件',
      key: 'files',
      width: 96,
      align: 'right',
      render: (_, r) => (r.file_count > 0
        ? <span className={styles.cellNum}>{r.file_count}</span>
        : <span className={styles.cellMuted}>—</span>),
    },
    {
      title: '操作',
      key: 'actions',
      width: canManage ? 212 : 100,
      render: (_, r) => (
        <Space size={4}>
          <Button
            size="small"
            color="primary"
            variant="outlined"
            onClick={(e) => { e.stopPropagation(); openCatalog(r) }}
          >
            目录清单
          </Button>
          {canManage && (
            <>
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
            </>
          )}
        </Space>
      ),
    },
  ]

  const filtered = Boolean(department || keyword || state !== 'all')
  const emptyDescription = failed
    ? '岗位列表没有加载出来。'
    : filtered
      ? '没有符合条件的岗位。'
      : '还没有岗位。检验员这类真岗位在这里建，建好后勾选文件板块得到培训文件清单。'

  return (
    <div className="flex flex-col gap-3">
      <TabNote>
        岗位是检验员这类真岗位，也是「培训人员名单」里职位的来源。点开岗位勾选文件板块（可跨部门），
        培训文件清单就是所挂板块文件的并集；行上「目录清单」导出《员工培训目录清单》。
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
          aria-label="搜索岗位"
          placeholder="搜索岗位名称"
          style={{ width: 240 }}
          prefix={<SearchOutlined className="text-[var(--color-stone)]" />}
          value={search}
          onChange={(e) => { setSearch(e.target.value); setPage(1) }}
        />
        <Segmented
          value={state}
          onChange={(v) => { setState(v as StateFilter); setPage(1) }}
          options={[
            { value: 'all', label: withCount('全部', positions.length) },
            { value: 'linked', label: withCount('已挂板块', positions.length - unlinkedCount) },
            { value: 'unlinked', label: withCount('未挂板块', unlinkedCount) },
          ]}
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
            <>
              {/* 数据范围受限的管理员看不到入口（导入的是整张职位表，后端能力位下发，review 2nd-3） */}
              {canImportOrg && (
                <Tooltip title="把人事「岗位管理」的存量职位一次性带进岗位目录（只补缺的）">
                  <Button icon={<ImportOutlined />} loading={importing} onClick={handleImportOrg}>
                    从人事岗位导入
                  </Button>
                </Tooltip>
              )}
              <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
                新增岗位
              </Button>
            </>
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
          dataSource={failed ? [] : visible}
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
            current: page,
            pageSize: PAGE_SIZE,
            total: visible.length,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 个岗位`,
            onChange: setPage,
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
