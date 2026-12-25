'use client'

// 离职台账：飞书「离职人员管理表」同步来的离职人员（筛选、字段勾选导出、保存视图、导出记录见 ./departure/
// 下的组件）。这一页只管查和导出；证明在每行的「补开证明」里开：生成证明 PDF、创建签署链接、
// 发给员工签字确认，签署情况和签名图也在那里看。
// 版面与同页的「离职合同台账」同一套：两行单元格、状态徽标、最右「操作」列；1440 宽度下不横向滚动。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, App as AntdApp, Button, DatePicker, Empty, Form, Input, Modal, Popconfirm, Select, Table, Tooltip, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import dayjs, { type Dayjs } from 'dayjs'
import { CloudSyncOutlined, ImportOutlined, PlusOutlined } from '@ant-design/icons'
import type {
  DepartureExportColumnCatalog, DepartureLedgerFilters, DepartureLedgerRow, DepartureLedgerSort,
  DepartureRecord, DepartureSavedView, Employee,
} from '@/types/hr'
import {
  createDepartureRecord,
  deleteDepartureRecordAction,
  deleteDepartureView,
  exportDepartureLedger,
  fetchDepartureExportColumns,
  fetchDepartureLedgerFilterOptions,
  fetchDepartureSavedViews,
  fetchDepartmentsAction,
  fetchEmployeesAction,
  queryDepartureLedger,
  saveDepartureView,
  triggerEmployeeSync,
  updateDepartureView,
} from '@/actions/hr'
import { downloadBase64File, DEPARTURE_TYPE_OPTIONS } from '@/lib/hr'
import { LedgerImportModal } from '@/components/hr'
import EmployeeAvatar from './employee/EmployeeAvatar'
import { ToneTag } from '@/components/hr/labor-contract/ContractCells'
import shared from '@/components/hr/labor-contract/laborContract.module.css'
import { STICKY_HEADER } from '@/components/hr/labor-contract/stickyHeader'
import { useHasPermission } from '@/hooks/hr'
import tableStyles from './lifecycleTable.module.css'
import styles from './departure/departure.module.css'
import DepartureCertificateDrawer from './departure/DepartureCertificateDrawer'
import DepartureDetailDrawer from './departure/DepartureDetailDrawer'
import DepartureExportButton from './departure/DepartureExportButton'
import DepartureExportLogDrawer from './departure/DepartureExportLogDrawer'
import DepartureExportModal from './departure/DepartureExportModal'
import DepartureFilterBar from './departure/DepartureFilterBar'
import DepartureViewControls from './departure/DepartureViewControls'
import { CERT_STATUS_LABEL, CERT_STATUS_TONE, certActionLabel, certNote } from './departure/certificateMeta'

const { Text } = Typography

/** 离职台账页的同步状态（服务端注入；绑定离职表后页面转只读展示） */
export interface DepartureSyncInfo {
  departure_table_name: string
  last_sync_at: string | null
}

const SORT: Required<DepartureLedgerSort> = { sort_by: 'offboarding_date', sort_order: 'desc' }

function formatSyncTime(iso: string | null): string {
  return iso ? dayjs(iso).format('MM-DD HH:mm') : '从未同步'
}

/** 去掉空值：保存视图、留痕、判断「是否改过」都用这个口径 */
function compact(filters: DepartureLedgerFilters): DepartureLedgerFilters {
  return Object.fromEntries(
    Object.entries(filters).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  )
}

/** 「证明」列标签下的短注用月-日 时:分，全列宽窄一致 */
const fmtShort = (iso: string) => dayjs(iso).format('MM-DD HH:mm')

/** 空值统一显示「—」 */
const text = (value?: string | null) => value || '—'

/** 行内按钮、链接、可复制文本上的点击不触发行点击（它们有自己的作用） */
function isControl(target: EventTarget | null): boolean {
  return target instanceof Element && Boolean(target.closest('button, a, input, textarea'))
}

/** 台账现在支持的筛选键。保存视图里存的是历史 JSON：已停用的键（如办理状态）不再带回查询条件 */
const FILTER_KEYS: (keyof DepartureLedgerFilters)[] = [
  'keyword', 'department', 'position', 'offboarding_type', 'offboarding_reason', 'gender', 'education',
  'employee_category', 'offboarding_date_from', 'offboarding_date_to', 'cert_issued', 'cert_signed',
]

function pickFilters(filters?: DepartureLedgerFilters): DepartureLedgerFilters {
  return Object.fromEntries(
    Object.entries(filters ?? {}).filter(([key]) => FILTER_KEYS.includes(key as keyof DepartureLedgerFilters)),
  )
}

interface CreateFormValues {
  employee: string
  offboarding_date?: Dayjs
  offboarding_type?: string
  reason?: string
}

interface DeptEmployeeOption {
  value: string
  label: string
  name: string
  position?: string
}

export default function DepartureClient({
  initialRecords,
  initialTotal,
  syncInfo,
}: {
  initialRecords: DepartureRecord[]
  initialTotal: number
  /** 绑定飞书离职人员管理表后传入：隐藏本地新建/删除，展示立即同步入口 */
  syncInfo?: DepartureSyncInfo
}) {
  const { message } = AntdApp.useApp()
  const [rows, setRows] = useState<DepartureLedgerRow[]>(initialRecords)
  const [total, setTotal] = useState(initialTotal)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const loadSeq = useRef(0)

  const [filters, setFilters] = useState<DepartureLedgerFilters>({})
  const [keywordInput, setKeywordInput] = useState('')
  // 服务端排序：分页在服务端，前端 sorter 只会重排当前页
  const [sortOrder, setSortOrder] = useState<'ascend' | 'descend'>('descend')
  const [filterOptions, setFilterOptions] = useState<Awaited<ReturnType<typeof fetchDepartureLedgerFilterOptions>>>({})

  const [views, setViews] = useState<DepartureSavedView[]>([])
  const [viewsLoaded, setViewsLoaded] = useState(false)
  const [activeViewId, setActiveViewId] = useState<string | null>(null)
  const [catalog, setCatalog] = useState<DepartureExportColumnCatalog | null>(null)
  const [exportColumns, setExportColumns] = useState<string[]>([])
  const [exportOpen, setExportOpen] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [logsOpen, setLogsOpen] = useState(false)
  const [viewSaving, setViewSaving] = useState(false)

  const [createOpen, setCreateOpen] = useState(false)
  const [createLoading, setCreateLoading] = useState(false)
  const [createForm] = Form.useForm<CreateFormValues>()
  const [selectedDept, setSelectedDept] = useState('')
  const [deptEmployees, setDeptEmployees] = useState<DeptEmployeeOption[]>([])
  const [departments, setDepartments] = useState<{ value: string; label: string }[]>([])
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailRow, setDetailRow] = useState<DepartureLedgerRow | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [certOpen, setCertOpen] = useState(false)
  const [certRow, setCertRow] = useState<DepartureLedgerRow | null>(null)
  const [syncing, setSyncing] = useState(false)

  // 同步模式：数据源为飞书离职人员管理表，本地新建/删除无意义（下轮同步会覆盖）
  const syncMode = Boolean(syncInfo)
  // 水合安全的权限判断：本页在 Suspense 边界内，直接读权限 store 首帧会与 SSR 输出对不上
  const canManage = useHasPermission('hr:departure:manage')
  // 「立即同步」调用的是员工档案同步接口（hr:settings:manage），不是台账的管理权限
  const canSync = useHasPermission('hr:settings:manage')

  const patchFilters = useCallback((patch: Partial<DepartureLedgerFilters>) => {
    setFilters((prev) => {
      const next = { ...prev }
      for (const [key, value] of Object.entries(patch) as [keyof DepartureLedgerFilters, unknown][]) {
        if (value === undefined || value === null || value === '') delete next[key]
        else Object.assign(next, { [key]: value })
      }
      return next
    })
    setPage(1)
  }, [])

  // 请求序号守卫：慢响应回来时若已有更新的查询，丢弃旧结果
  const load = useCallback(async () => {
    const seq = ++loadSeq.current
    setLoading(true)
    setLoadError(null)
    try {
      const res = await queryDepartureLedger({
        ...filters,
        sort_by: SORT.sort_by,
        sort_order: sortOrder === 'ascend' ? 'asc' : 'desc',
        page,
        page_size: pageSize,
      })
      if (seq !== loadSeq.current) return
      setRows(res.data)
      setTotal(res.meta?.total || 0)
    } catch (err) {
      if (seq === loadSeq.current) setLoadError(err instanceof Error ? err.message : '加载数据失败')
    } finally {
      if (seq === loadSeq.current) setLoading(false)
    }
  }, [filters, sortOrder, page, pageSize])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 加载函数首行同步置 loading 是刻意的即时反馈
    void load()
  }, [load])

  const refreshViews = useCallback(async () => {
    const list = await fetchDepartureSavedViews()
    setViews(list)
    return list
  }, [])

  /** 进页面：拉筛选项、导出字段、我的视图；有默认视图就套用 */
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      // 逐个兜底：任何一项失败都不影响其余（视图拉不到只是没有「我的视图」，不该挡住台账）
      const [optionList, catalogRes, deptRes, viewList] = await Promise.all([
        fetchDepartureLedgerFilterOptions().catch(() => null),
        fetchDepartureExportColumns().catch(() => null),
        fetchDepartmentsAction({ page_size: 200 }).catch(() => null),
        fetchDepartureSavedViews().catch(() => null),
      ])
      if (cancelled) return
      if (optionList) setFilterOptions(optionList)
      if (catalogRes) {
        setCatalog(catalogRes)
        setExportColumns(catalogRes.default_keys)
      }
      if (deptRes) {
        setDepartments((deptRes.data || []).map((d: { name: string }) => ({ value: d.name, label: d.name })))
      }
      if (viewList) {
        setViews(viewList)
        const defaultView = viewList.find((view) => view.is_default)
        if (defaultView) {
          const viewFilters = pickFilters(defaultView.filters)
          setFilters(viewFilters)
          setKeywordInput(viewFilters.keyword ?? '')
          if (defaultView.columns?.length) setExportColumns(defaultView.columns)
          setActiveViewId(defaultView.id)
        }
      }
      setViewsLoaded(true)
    })()
    return () => { cancelled = true }
  }, [])

  const activeView = views.find((view) => view.id === activeViewId) ?? null
  const dirty = activeView !== null && JSON.stringify(compact(filters)) !== JSON.stringify(compact(activeView.filters || {}))
  const filterCount = useMemo(() => Object.keys(compact(filters)).length, [filters])

  const applyView = (view: DepartureSavedView | null) => {
    setActiveViewId(view?.id ?? null)
    if (!view) return
    setFilters(pickFilters(view.filters))
    setKeywordInput(view.filters?.keyword ?? '')
    if (view.columns?.length) setExportColumns(view.columns)
    setPage(1)
  }

  const clearFilters = () => {
    patchFilters({
      keyword: undefined, department: undefined, position: undefined, offboarding_type: undefined,
      offboarding_reason: undefined, gender: undefined, education: undefined, employee_category: undefined,
      offboarding_date_from: undefined, offboarding_date_to: undefined,
      cert_issued: undefined, cert_signed: undefined,
    })
    setKeywordInput('')
  }

  const saveView = async (input: { name: string; isDefault: boolean; overwrite: boolean }) => {
    const payload = { name: input.name, filters: compact(filters), columns: exportColumns, is_default: input.isDefault }
    setViewSaving(true)
    try {
      const res = input.overwrite && activeView
        ? await updateDepartureView(activeView.id, payload)
        : await saveDepartureView(payload)
      setActiveViewId(res.data.id)
      await refreshViews()
      message.success('视图已保存')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存视图失败')
      throw err
    } finally {
      setViewSaving(false)
    }
  }

  const renameView = async (view: DepartureSavedView, name: string) => {
    try {
      await updateDepartureView(view.id, { name, filters: view.filters, columns: view.columns, is_default: view.is_default })
      await refreshViews()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重命名失败')
      throw err
    }
  }

  const deleteView = async (view: DepartureSavedView) => {
    const r = await deleteDepartureView(view.id)
    if (!r.ok) {
      message.error(r.error)
      return
    }
    if (activeViewId === view.id) setActiveViewId(null)
    await refreshViews()
    message.success('视图已删除')
  }

  const setDefaultView = async (view: DepartureSavedView) => {
    try {
      await updateDepartureView(view.id, { name: view.name, filters: view.filters, columns: view.columns, is_default: true })
      await refreshViews()
      message.success(`已将「${view.name}」设为默认视图`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '设置失败')
    }
  }

  const doExport = async () => {
    setExporting(true)
    try {
      const file = await exportDepartureLedger(compact(filters), exportColumns, {
        sort_order: sortOrder === 'ascend' ? 'asc' : 'desc',
      })
      downloadBase64File(file.base64, file.filename)
      message.success(`已导出 ${exportColumns.length} 个字段`)
      setExportOpen(false)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出失败')
    } finally {
      setExporting(false)
    }
  }

  // ─── 本地新建（未绑定飞书离职表时）与同步 ───

  const handleDeptChange = async (dept: string) => {
    setSelectedDept(dept)
    createForm.setFieldValue('employee', undefined)
    if (!dept) {
      setDeptEmployees([])
      return
    }
    try {
      const res = await fetchEmployeesAction({ department: dept, page: 1, page_size: 200 })
      setDeptEmployees((res.data || []).map((e: Employee) => ({
        value: e.id, label: `${e.employee_number} ${e.name} (${e.position || ''})`,
        name: e.name, position: e.position,
      })))
      if (!res.data?.length) message.warning(`${dept} 下暂无员工`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载员工失败')
    }
  }

  const handleCreate = async () => {
    let values: CreateFormValues
    try {
      values = await createForm.validateFields()
    } catch {
      return
    }
    const employee = deptEmployees.find((e) => e.value === values.employee)
    setCreateLoading(true)
    try {
      await createDepartureRecord({
        name: employee?.name || '',
        department: selectedDept,
        position: employee?.position || '',
        offboarding_date: values.offboarding_date?.format('YYYY-MM-DD'),
        offboarding_type: values.offboarding_type || '辞职',
        reason: values.reason || '',
      })
      message.success('离职记录创建成功')
      setCreateOpen(false)
      createForm.resetFields()
      void load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '创建失败')
    } finally {
      setCreateLoading(false)
    }
  }

  const handleSync = async () => {
    setSyncing(true)
    try {
      const res = await triggerEmployeeSync()
      const dep = res.data?.departures
      if (dep?.error) {
        message.warning(`员工档案已同步，但离职台账拉取失败：${dep.error}`, 10)
      } else if (dep) {
        message.success(`同步完成：离职台账 ${dep.total ?? 0} 行（新增 ${dep.created ?? 0} / 更新 ${dep.updated ?? 0}）`)
      } else {
        message.success('同步完成')
      }
      void load()
      // 同步可能带来新的部门 / 离职类型取值，下拉选项一并刷新
      fetchDepartureLedgerFilterOptions().then(setFilterOptions).catch(() => {})
    } catch (err) {
      message.error(err instanceof Error ? err.message : '同步失败')
    } finally {
      setSyncing(false)
    }
  }

  const openDetail = (row: DepartureLedgerRow) => {
    setDetailRow(row)
    setDetailOpen(true)
  }

  const openCertificate = (row: DepartureLedgerRow) => {
    setCertRow(row)
    setCertOpen(true)
  }

  /** 证明状态标签：状态文案后端随行下发，取不到时按状态码兜底 */
  const certTag = (row: Pick<DepartureLedgerRow, 'cert_status' | 'cert_status_label'>) => {
    const status = row.cert_status ?? 'none'
    return <ToneTag tone={CERT_STATUS_TONE[status]}>{row.cert_status_label || CERT_STATUS_LABEL[status]}</ToneTag>
  }

  // 列宽合计 1032：1440 宽度下不横向滚动（「操作」列仍固定在最右，窄窗口下也不被卷走）
  const columns: ColumnsType<DepartureLedgerRow> = [
    {
      title: '离职员工',
      key: 'person',
      width: 224,
      render: (_v: unknown, row) => (
        // 头像 + 姓名 + 工号（可复制）一行，部门在第二行
        <div className={shared.person}>
          <EmployeeAvatar name={row.name} />
          <div className={styles.stack}>
            <div className={shared.cellLine}>
              <span className={shared.cellMain}>{row.name}</span>
              {row.employee_number && (
                <Text copyable={{ text: row.employee_number }} className={shared.cellCode}>
                  {row.employee_number}
                </Text>
              )}
            </div>
            {row.department && (
              <span className={shared.cellSub} title={row.department}>{row.department}</span>
            )}
          </div>
        </div>
      ),
    },
    {
      title: '岗位',
      key: 'position',
      width: 150,
      render: (_v: unknown, row) => (
        <div className={styles.stack}>
          <span className={shared.cellMain}>{text(row.position)}</span>
          {row.duty && <span className={shared.cellSub} title={row.duty}>{row.duty}</span>}
        </div>
      ),
    },
    {
      title: '离职',
      key: 'leave',
      width: 124,
      sortOrder,
      sorter: true,
      render: (_v: unknown, row) => (
        // 日期在上、离职类型在下（类型是常态属性，用次要文字，不上色）
        <div className={styles.stack}>
          <span className={shared.cellNum}>{text(row.offboarding_date)}</span>
          <span className={shared.cellSub} title={row.offboarding_type}>{text(row.offboarding_type)}</span>
        </div>
      ),
    },
    {
      title: '入职',
      key: 'entry',
      width: 150,
      render: (_v: unknown, row) => (
        <div className={styles.stack}>
          <span className={shared.cellNum}>{text(row.livo_entry_date)}</span>
          {row.company_tenure_at_leave && (
            <span className={shared.cellNote}>司龄 {row.company_tenure_at_leave}</span>
          )}
        </div>
      ),
    },
    { title: '学历', dataIndex: 'education', key: 'education', width: 80, render: text },
    {
      title: '证明',
      key: 'cert',
      width: 136,
      // 状态列只放状态徽标（下面一行短注写开具 / 签收时间）；开证明、看签署情况的入口在右侧「操作」列
      render: (_v: unknown, row) => {
        const note = certNote(row, fmtShort)
        return (
          <div className={styles.stack}>
            {certTag(row)}
            {note && <span className={shared.cellNote}>{note}</span>}
          </div>
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 168,
      fixed: 'right',
      render: (_v: unknown, row) => (
        // 「操作」列：button-link，相邻操作之间留 12px（与劳动合同台账同一写法）
        <span className={shared.rowLinks}>
          <Button type="link" size="small" className={shared.rowAction} onClick={() => openCertificate(row)}>
            {certActionLabel(row.cert_status)}
          </Button>
          <Button type="link" size="small" className={shared.rowAction} onClick={() => openDetail(row)}>
            详情
          </Button>
          {!syncMode && (
            <Popconfirm
              title="确认删除？"
              onConfirm={async () => {
                const r = await deleteDepartureRecordAction(row.id)
                if (!r.ok) {
                  message.error(r.error)
                  return
                }
                message.success('已删除')
                void load()
              }}
            >
              <Button type="link" size="small" className={shared.rowAction} danger>
                删除
              </Button>
            </Popconfirm>
          )}
        </span>
      ),
    },
  ]

  /** 空表：区分「还没有记录」和「筛没了」，后者给出清除筛选的出路 */
  const emptyText = filterCount > 0 ? (
    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有符合当前筛选条件的离职记录">
      <Button onClick={clearFilters}>清除筛选</Button>
    </Empty>
  ) : (
    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有离职记录" />
  )

  return (
    <div className="flex flex-col gap-4">
      <DepartureFilterBar
        filters={filters}
        keywordInput={keywordInput}
        onKeywordInput={setKeywordInput}
        options={filterOptions}
        onChange={patchFilters}
        onClear={clearFilters}
        // 工具栏右端的页面动作：视图（下拉按钮）· 导出（分体按钮）· 本地模式下还有导入 / 新建；
        // 同步模式下没有新建类操作，「导出 Excel」就是这一页的主操作，上主色
        actions={
          <>
            {!syncMode && canManage && (
              <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>导入</Button>
            )}
            {viewsLoaded && (
              <DepartureViewControls
                views={views}
                activeViewId={activeViewId}
                dirty={dirty}
                filterCount={filterCount}
                columnCount={exportColumns.length}
                saving={viewSaving}
                onApply={applyView}
                onSave={saveView}
                onRename={renameView}
                onDelete={deleteView}
                onSetDefault={setDefaultView}
              />
            )}
            <DepartureExportButton
              primary={syncMode}
              showLogs={canManage}
              onExport={() => setExportOpen(true)}
              onLogs={() => setLogsOpen(true)}
            />
            {!syncMode && (
              <Button type="primary" icon={<PlusOutlined />} onClick={() => { setCreateOpen(true); setSelectedDept(''); setDeptEmployees([]); createForm.resetFields() }}>
                新建离职
              </Button>
            )}
          </>
        }
      />

      {loadError && <Alert type="error" showIcon title={loadError} />}

      {syncInfo && (
        // 来源索引条：贴在表格上沿，说明数据从哪来、能不能在这里改；「立即同步」归在这里
        <div className={shared.sourceLegend}>
          <span className={shared.sourceLegendText}>
            数据来自飞书「{syncInfo.departure_table_name}」单向同步，每天 16:00 自动对账，上次同步 {formatSyncTime(syncInfo.last_sync_at)}。离职日期、离职类型以飞书表为准。
          </span>
          {canSync && (
            <Tooltip title="数据来自飞书表的单向同步：增删改请在飞书表中操作，这里只读">
              <Button
                size="small"
                className={styles.legendAction}
                icon={<CloudSyncOutlined />}
                loading={syncing}
                onClick={() => void handleSync()}
              >
                立即同步
              </Button>
            </Tooltip>
          )}
        </div>
      )}

      <div className={shared.table}>
        <Table<DepartureLedgerRow>
          className={tableStyles.tableLg}
          size="middle"
          sticky={STICKY_HEADER}
          columns={columns}
          dataSource={rows}
          rowKey="id"
          loading={loading}
          // 整行可点开详情：按钮、链接、可复制的工号上的点击不算
          onRow={(row) => ({
            onClick: (e) => { if (!isControl(e.target)) openDetail(row) },
            style: { cursor: 'pointer' },
          })}
          // 排序循环须为「降序→升序→取消」：antd 默认是升→降→取消，从默认的降序点一下会落到「取消」
          sortDirections={['descend', 'ascend']}
          onChange={(_pagination, _filters, sorter, extra) => {
            // 翻页不能重置页码（antd v6 分页点击先调 pagination.onChange 再调这里，
            // 此前的无条件 setPage(1) 会把 setPage(2) 覆盖掉，翻页彻底失效）
            if (extra.action === 'sort') {
              const order = (Array.isArray(sorter) ? sorter[0] : sorter)?.order
              // 第三击取消排序时 order 为 undefined，映射回默认降序
              setSortOrder(order === 'ascend' ? 'ascend' : 'descend')
              setPage(1)
            } else if (extra.action === 'filter') {
              setPage(1)
            }
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 人`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
          scroll={{ x: 1032 }}
          locale={{ emptyText }}
        />
      </div>

      <DepartureDetailDrawer
        open={detailOpen}
        row={detailRow}
        onClose={() => setDetailOpen(false)}
        onCertificate={(row) => {
          setDetailOpen(false)
          openCertificate(row)
        }}
      />

      <Modal title="新建离职记录" open={createOpen} onOk={() => void handleCreate()} onCancel={() => setCreateOpen(false)}
        okText="创建" confirmLoading={createLoading} destroyOnHidden width={500}>
        <Form form={createForm} layout="vertical">
          <Form.Item label="选择部门" required>
            <Select placeholder="先选部门" options={departments} value={selectedDept || undefined}
              onChange={(v) => void handleDeptChange(v)} allowClear />
          </Form.Item>
          <Form.Item name="employee" label="选择员工" rules={[{ required: true, message: '请选择员工' }]}>
            <Select placeholder="选完部门再选员工" options={deptEmployees} disabled={!selectedDept}
              showSearch optionFilterProp="label" />
          </Form.Item>
          <Form.Item name="offboarding_date" label="离职日期" rules={[{ required: true }]}>
            <DatePicker className="w-full" />
          </Form.Item>
          <Form.Item name="offboarding_type" label="离职类型" initialValue="辞职">
            <Select options={DEPARTURE_TYPE_OPTIONS.map((t) => ({ value: t, label: t }))} />
          </Form.Item>
          <Form.Item name="reason" label="离职原因">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <LedgerImportModal
        open={importOpen}
        ledger="departure"
        label="离职台账"
        onClose={() => setImportOpen(false)}
        onSuccess={() => void load()}
      />

      {catalog && (
        <DepartureExportModal
          open={exportOpen}
          columns={catalog.columns}
          defaultKeys={catalog.default_keys}
          selected={exportColumns}
          onChange={setExportColumns}
          loading={exporting}
          onClose={() => setExportOpen(false)}
          onExport={() => void doExport()}
        />
      )}
      <DepartureExportLogDrawer open={logsOpen} onClose={() => setLogsOpen(false)} />
      <DepartureCertificateDrawer
        open={certOpen}
        row={certRow}
        canManage={canManage}
        onClose={() => setCertOpen(false)}
        onChanged={() => void load()}
      />
    </div>
  )
}
