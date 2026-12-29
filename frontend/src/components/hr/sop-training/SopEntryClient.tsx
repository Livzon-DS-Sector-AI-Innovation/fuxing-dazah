'use client'

// SOP 培训二级表：总表「转培训」后，任务按涉及部门派发到这里，各部门培训管理员在这里安排场次、生成培训材料。
// 一个部门一张表：部门页签上直接显示待生成数；「安排场次」按场填日期+选人（标签/单独点人/全量），
// 单条生成或勾选多条合并生成一套，生成即完成（带出培训师、状态置已生成）。

import { useEffect, useMemo, useReducer, useState } from 'react'
import type { ReactNode } from 'react'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import { App, Button, DatePicker, Empty, Input, Modal, Popconfirm, Segmented, Select, Space, Table, Tabs, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DeleteOutlined, DownloadOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import {
  deleteSopTrainingEntry,
  exportSopTrainingEntries,
  fetchSopTrainingEntries,
  generateSopTrainingMaterials,
  previewSopBatchMaterials,
  writeSopEntryLedgers,
} from '@/actions/hr'
import { downloadBase64File, ORPHAN_TAG_CHIP_COLOR, classificationChipColors, sortTrainingDepartments } from '@/lib/hr'
import { setSopEntriesFullScores } from '@/lib/api/hr'
import { useHasPermission } from '@/hooks/hr'
import type { SopEvaluationStats, SopMaterialsPreview, SopTrainingEntry } from '@/types/hr'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { ClassificationChip } from '@/components/hr/training-roster/classificationChip'
import FullScoreSetting from '@/components/hr/FullScoreSetting'
import SopEntrySessionsModal from './SopEntrySessionsModal'
import SopEntryAssessmentSection from './SopEntryAssessmentSection'
import SopMaterialsModal from './SopMaterialsModal'
import TrainingPurposeField from './TrainingPurposeField'
import { randomStats } from '@/lib/hr'
import { FileCell, MethodTimeCell, SoftTag, entryStatusTagMeta, splitSopEntryClassifications } from './cells'
import styles from './sop-training.module.css'

const ALL_DEPARTMENTS = '__all__'
const PAGE_SIZE = 20

type StatusFilter = 'all' | '待生成' | '已生成'

const isPending = (e: SopTrainingEntry) => e.status !== '已生成'

const byZh = (a: string, b: string) => a.localeCompare(b, 'zh-CN')

function withCount(text: string, count: number): ReactNode {
  return (
    <span>
      {text}
      <span className={styles.segCount}>{count}</span>
    </span>
  )
}

function TabLabel({ name, pending }: { name: string; pending: number }) {
  return (
    <span className="inline-flex items-center gap-2">
      {name}
      {pending > 0 && <span className={styles.tabCount}>{pending}</span>}
    </span>
  )
}

const SEARCH_BY_LABEL = (input: string, option?: { label?: string }) =>
  (option?.label ?? '').toLowerCase().includes(input.toLowerCase())

export default function SopEntryClient() {
  const { message } = App.useApp()
  const canManage = useHasPermission('hr:training:manage')
  const canGenerateDoc = useHasPermission('hr:training:document')

  const searchParams = useSearchParams()
  const pathname = usePathname()
  const router = useRouter()

  const [entries, setEntries] = useState<SopTrainingEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [reloadSeq, bumpReload] = useReducer((n: number) => n + 1, 0)
  const [dept, setDept] = useState(() => searchParams.get('department') ?? ALL_DEPARTMENTS)
  // 总表进度列带 ?record= 进来：只看这一条登记派发到各部门的记录
  const [recordId, setRecordId] = useState<string | undefined>(() => searchParams.get('record') ?? undefined)
  const [status, setStatus] = useState<StatusFilter>('all')
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [exporting, setExporting] = useState(false)
  const [generating, setGenerating] = useState(false)
  // 行上「生成材料」按钮的 loading（预览统计基数期间）；null=无行级生成在进行
  const [generatingIds, setGeneratingIds] = useState<string[] | null>(null)
  // 本次生成弹窗对应的条目 ids：行上单条生成与勾选批量生成都走它
  const [materialIds, setMaterialIds] = useState<string[]>([])
  // 单条目勾选生成材料时，弹窗里的选题赋分区用它（多条目合并生成时不显示题目区）
  const materialEntry = materialIds.length === 1
    ? (entries.find((e) => e.id === materialIds[0]) ?? null)
    : null
  // 生成材料弹窗：先拉统计基数（应到/病产假）再让用户填或随机生成合格统计
  const [materialsOpen, setMaterialsOpen] = useState(false)
  const [materialsBase, setMaterialsBase] = useState<SopMaterialsPreview | null>(null)
  const [materialsInit, setMaterialsInit] = useState<SopEvaluationStats | null>(null)
  // 每次打开弹窗换 key：统计弹窗整体重新挂载，初值不用靠 effect 复位
  const [materialsSeq, setMaterialsSeq] = useState(0)
  // 「安排场次」弹窗（按登记记录 + 部门铺场次行）：null=关着；条件渲染=每次打开全新挂载。
  // method 传一级（登记记录）的培训方式（2026-12-29 场次自选的「跟随一级」基准；
  // 2026-12-23：T 场次选钟点、按课时自动算结束时间）；登记的课时与一级培训日期随条目带出
  // （2026-12-25：场次日期只能选一级培训之后，对齐厂级二级）
  const [sessionsTarget, setSessionsTarget] = useState<{
    recordId: string; recordLabel: string; department: string
    method: string | null; recordCompleteTime: string | null; recordLevel1Date: string | null
  } | null>(null)
  // 写台账弹窗：选培训日期后按分类人员（或部门名单兜底）写入统一培训台账
  const [ledgerTarget, setLedgerTarget] = useState<SopTrainingEntry | null>(null)
  const [ledgerOpen, setLedgerOpen] = useState(false)
  const [ledgerDate, setLedgerDate] = useState<Dayjs | null>(null)
  const [ledgerWriting, setLedgerWriting] = useState(false)
  const [ledgerSeq, setLedgerSeq] = useState(0)

  // 一次取全（后端已按数据范围过滤），部门页签/状态/文件筛选都在前端做
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopTrainingEntries({})
        if (cancelled) return
        setEntries(r.data || [])
        // 重新取数后，被删掉的记录不能再留在勾选里
        const ids = new Set((r.data || []).map((e) => e.id))
        setSelectedKeys((keys) => keys.filter((k) => ids.has(k)))
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载二级表失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadSeq])

  // 部门页签按培训系统的部门顺序排
  const departments = useMemo(
    () => sortTrainingDepartments(entries.map((e) => e.department)),
    [entries],
  )
  const pendingByDept = useMemo(() => {
    const map: Record<string, number> = {}
    for (const e of entries) {
      if (isPending(e)) map[e.department] = (map[e.department] ?? 0) + 1
    }
    return map
  }, [entries])

  // 网址里的部门在当前数据范围内没有记录时，退回「全部部门」，否则页签没有选中项
  const activeDept = departments.includes(dept) ? dept : ALL_DEPARTMENTS

  const scoped = useMemo(
    () => (activeDept === ALL_DEPARTMENTS ? entries : entries.filter((e) => e.department === activeDept)),
    [entries, activeDept],
  )

  const recordOptions = useMemo(() => {
    const seen = new Map<string, SopTrainingEntry>()
    for (const e of scoped) {
      if (e.record_id && !seen.has(e.record_id)) seen.set(e.record_id, e)
    }
    return [...seen.values()].map((e) => ({
      value: e.record_id as string,
      label: `${e.file_name ?? '（登记记录已删除）'}${e.file_no ? `（${e.file_no}）` : ''}`,
    }))
  }, [scoped])

  const kw = keyword.trim().toLowerCase()
  // 部门页签 + 登记文件筛选之后的集合：状态筛选上的计数按它算（关键词不参与计数）
  const base = useMemo(
    () => (recordId ? scoped.filter((e) => e.record_id === recordId) : scoped),
    [scoped, recordId],
  )
  const basePending = useMemo(() => base.filter(isPending).length, [base])
  const visible = useMemo(
    () =>
      base
        .filter((e) => {
          if (status !== 'all' && e.status !== status) return false
          if (kw && !`${e.file_name ?? ''}\n${e.file_no ?? ''}`.toLowerCase().includes(kw)) return false
          return true
        })
        // 待生成的排在前面（要处理的先看到），同状态内保持后端的「新收录在前」
        .sort((a, b) => Number(isPending(b)) - Number(isPending(a))),
    [base, status, kw],
  )

  const selectedRows = useMemo(
    () => visible.filter((e) => selectedKeys.includes(e.id)),
    [visible, selectedKeys],
  )

  const chipColors = useMemo(
    () =>
      classificationChipColors(
        [...new Set(entries.flatMap((e) => splitSopEntryClassifications(e.classification)))].sort(byZh),
      ),
    [entries],
  )

  const refresh = () => {
    setLoading(true)
    bumpReload()
  }

  // 筛选条件镜像到网址（replace，不新增历史）：默认值不带参数，保持链接干净
  const syncUrl = (params: { department?: string; record?: string }) => {
    const next = new URLSearchParams(searchParams)
    for (const [key, value] of Object.entries(params)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    const qs = next.toString()
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false })
  }

  const changeDept = (key: string) => {
    setDept(key)
    setSelectedKeys([])
    setPage(1)
    syncUrl({ department: key === ALL_DEPARTMENTS ? undefined : key })
  }

  const changeRecord = (id: string | undefined) => {
    setRecordId(id)
    setPage(1)
    syncUrl({ record: id })
  }

  const clearFilters = () => {
    setRecordId(undefined)
    setStatus('all')
    setKeyword('')
    setPage(1)
    syncUrl({ record: undefined })
  }

  // 「安排场次」：行按钮打开该登记该部门的场次行弹窗（每行=日期+标签/单独点人/全量选人）。
  // 打开前先重拉一次二级表：弹窗乐观锁基线取自条目 updated_at，撞 400「分场次
  // 安排已在他处变更」后按提示关掉重开，要真换到新基线才能保存成功
  const openSessions = async (e: SopTrainingEntry) => {
    if (!e.record_id) {
      message.error('该条目没有关联的登记记录，不能安排场次')
      return
    }
    try {
      const r = await fetchSopTrainingEntries({})
      setEntries(r.data || [])
    } catch {
      // 重拉失败不拦着打开：只是基线没刷新，保存时的乐观锁照常兜底报错
    }
    setSessionsTarget({
      recordId: e.record_id,
      recordLabel: e.file_name ?? '（登记记录已删除）',
      department: e.department,
      // 一级（登记记录）的培训方式：「跟随一级」的基准——e.method 是条目生效值（可能已自选覆盖）
      method: e.record_method ?? e.method ?? null,
      recordCompleteTime: e.record_complete_time ?? null,
      recordLevel1Date: e.record_level1_date ?? null,
    })
  }

  // 写台账弹窗：日期默认条目上安排的转训日期（没安排按今天）；没配分类人员的条目按该部门培训名单在册参训人员写入
  const openLedger = (e: SopTrainingEntry) => {
    setLedgerTarget(e)
    setLedgerDate(e.training_date ? dayjs(e.training_date) : dayjs())
    setLedgerSeq((s) => s + 1)
    setLedgerOpen(true)
  }

  // ─── 同部门多场（分批次培训）───

  const handleDeleteSession = async (e: SopTrainingEntry) => {
    try {
      const res = await deleteSopTrainingEntry(e.id)
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(`已删除场次「${e.session_name}」`)
      refresh()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  const handleWriteLedger = async () => {
    if (!ledgerTarget || !ledgerDate) return
    setLedgerWriting(true)
    try {
      const res = await writeSopEntryLedgers(ledgerTarget.id, ledgerDate.format('YYYY-MM-DD'))
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(res.message)
      setLedgerOpen(false)
      refresh()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '写入培训台账失败')
    } finally {
      setLedgerWriting(false)
    }
  }

  // 点「生成材料」（行上单条或头部勾选批量）先拉统计基数（按钮转圈），到手后带着随机初值开弹窗；
  // 基数拉不到也开（可手填/无统计导出）。生成即完成：后端会带出培训师、关联分类标签并置「已生成」。
  const handleGenerateMaterials = async (ids: string[]) => {
    if (!ids.length) return
    setGenerating(true)
    setGeneratingIds(ids)
    setMaterialIds(ids)
    let p: SopMaterialsPreview | null = null
    try {
      p = await previewSopBatchMaterials(ids)
    } catch {
      // 基数拉不到不阻塞弹窗：统计手动填，或清空后按无统计导出
    }
    setMaterialsBase(p)
    setMaterialsInit(p && p.expected_count > 0 ? randomStats(p) : null)
    setMaterialsOpen(true)
    setMaterialsSeq((s) => s + 1)
    setGenerating(false)
    setGeneratingIds(null)
  }

  const handleMaterialsExport = async (stats: SopEvaluationStats | null) => {
    setGenerating(true)
    try {
      const { base64, filename } = await generateSopTrainingMaterials(materialIds, stats)
      downloadBase64File(base64, filename)
      message.success('已生成一套培训材料（按分类人员）')
      setMaterialsOpen(false)
      refresh()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '生成失败')
    } finally {
      setGenerating(false)
    }
  }

  const handleExport = async () => {
    setExporting(true)
    try {
      const { base64, filename } = await exportSopTrainingEntries({
        record_id: recordId,
        department: activeDept === ALL_DEPARTMENTS ? undefined : activeDept,
        status: status === 'all' ? undefined : status,
      })
      downloadBase64File(base64, filename)
      message.success('培训清单已导出')
    } catch (e) {
      message.error(e instanceof Error ? e.message : '导出失败')
    } finally {
      setExporting(false)
    }
  }

  const columns: ColumnsType<SopTrainingEntry> = [
    // 只看单个部门时每个值都一样，这列就不占位了
    ...(activeDept === ALL_DEPARTMENTS
      ? [{ title: '部门', dataIndex: 'department', width: 148, ellipsis: true }]
      : []),
    {
      title: '场次',
      dataIndex: 'session_name',
      width: 92,
      // 同部门多场（分批次培训）时的标识；默认条目显示 —
      render: (v: string | null) =>
        v || <span className={styles.placeholder}>默认</span>,
    },
    {
      title: '培训文件',
      key: 'file',
      render: (_, e) => (
        <FileCell
          name={e.file_name ?? '（登记记录已删除）'}
          title={e.file_name ?? undefined}
          meta={<span className={styles.num}>{e.file_no || '无编号'}</span>}
        />
      ),
    },
    {
      title: '培训完成 / 培训师',
      key: 'complete',
      width: 190,
      render: (_, e) => (
        <MethodTimeCell
          method={e.method}
          completeTime={e.complete_time}
          withYear
          footnote={
            isPending(e) ? (
              <>培训师 <span className={styles.placeholder}>生成材料时带出</span></>
            ) : e.trainer ? (
              <>培训师 {e.trainer}</>
            ) : (
              <>
                培训师 <span className={styles.placeholder}>本部门未配置</span>
              </>
            )
          }
        />
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 88,
      render: (s: string) => (
        <SoftTag meta={entryStatusTagMeta(s)} dot>
          {s}
        </SoftTag>
      ),
    },
    {
      title: '转训日期',
      dataIndex: 'training_date',
      width: 100,
      // 2026-12-23 培训时间规则：T（面授）场次排了钟点的连时段一起显示（2026.01.05 16:00-18:00）
      render: (v: string | null, e: SopTrainingEntry) => {
        if (!v) return <span className={styles.placeholder}>—</span>
        return e.time_start && e.time_end ? `${v} ${e.time_start}-${e.time_end}` : v
      },
    },
    {
      title: '参训人员',
      key: 'personnel',
      render: (_, e) => {
        const classifications = splitSopEntryClassifications(e.classification)
        const manual = e.manual_personnel || []
        const names = e.personnel.map((p) => p.name)
        if (!classifications.length) {
          // 没选标签：单独点选过人 = 指定人员（不是全量）；都没有且有人 = 全量人员
          if (manual.length) {
            return (
              <div className="min-w-0">
                <div className={`${styles.cellSecondary}`} title={names.join('、')}>
                  指定人员 {names.slice(0, 3).join('、')}{names.length > 3 ? ` 等 ${names.length} 人` : ''}
                </div>
              </div>
            )
          }
          return names.length > 0 ? (
            <div className="min-w-0">
              <div className={`${styles.cellSecondary}`} title={names.join('、')}>
                全量人员 {names.slice(0, 3).join('、')}{names.length > 3 ? ` 等 ${names.length} 人` : ''}
              </div>
            </div>
          ) : (
            <span className={styles.placeholder}>还没安排人员</span>
          )
        }
        return (
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1">
              {classifications.map((c) => (
                <ClassificationChip
                  key={c}
                  name={c}
                  color={chipColors[c] ?? ORPHAN_TAG_CHIP_COLOR}
                  orphan={!chipColors[c]}
                />
              ))}
              {manual.length > 0 && (
                <span className={`${styles.cellSecondary}`}>指定人员</span>
              )}
            </div>
            <div className={`${styles.cellSecondary} mt-1`} title={names.join('、')}>
              {names.length > 0
                ? `${names.slice(0, 3).join('、')}${names.length > 3 ? ` 等 ${names.length} 人` : ''}`
                : '未选择人员'}
            </div>
          </div>
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 236,
      render: (_, e) =>
        canManage || canGenerateDoc ? (
          <Space size={4}>
            {canManage && (
              <Button type="text" size="small" onClick={() => openSessions(e)}>
                安排场次
              </Button>
            )}
            {canGenerateDoc && (
              <Button
                size="small"
                color="primary"
                variant="outlined"
                loading={!!generatingIds && generatingIds.length === 1 && generatingIds[0] === e.id}
                onClick={() => { void handleGenerateMaterials([e.id]) }}
              >
                生成材料
              </Button>
            )}
            {canManage && (
              <Tooltip title={e.ledgers_written_at ? `最近一次写入：${e.ledgers_written_at.slice(0, 16).replace('T', ' ')}` : undefined}>
                <Button size="small" onClick={() => openLedger(e)}>
                  {e.ledgers_written_at ? '重写台账' : '写台账'}
                </Button>
              </Tooltip>
            )}
            {canManage && e.session_name && (
              <Popconfirm
                title={`删除场次「${e.session_name}」？`}
                description="只影响这一场，登记记录与其他场次不受影响；已写台账的会连带清掉本场写的台账行"
                onConfirm={() => { void handleDeleteSession(e) }}
              >
                <Button size="small" type="text" danger icon={<DeleteOutlined />} aria-label="删除场次" />
              </Popconfirm>
            )}
          </Space>
        ) : (
          <span className={styles.placeholder}>—</span>
        ),
    },
  ]

  const emptyText =
    entries.length === 0
      ? '还没有收录到二级表的培训文件'
      : scoped.length === 0
        ? '该部门暂无培训记录'
        : '没有符合当前筛选条件的记录'

  return (
    <div className="space-y-4">
      <PageHeader
        title="SOP培训二级表"
        description="总表「转培训」后任务按部门派发到这里；行内「安排场次」填日期、选参训人员（标签与单独点人可混合，都空 = 全量），日期不同即不同场次；生成材料即完成，自动带出一级培训师；勾选多条可合并生成一套材料"
        actions={
          <Space>
            <Button icon={<DownloadOutlined />} loading={exporting} onClick={() => { void handleExport() }}>
              导出培训清单
            </Button>
            {canGenerateDoc && (
              <Tooltip title={selectedRows.length ? undefined : '先勾选记录，可多选合并成一套'}>
                <span>
                  <Button
                    type="primary"
                    disabled={!selectedRows.length}
                    loading={generating}
                    onClick={() => { void handleGenerateMaterials(selectedRows.map((e) => e.id)) }}
                  >
                    生成一套材料
                  </Button>
                </span>
              </Tooltip>
            )}
            <PageGuideButton />
          </Space>
        }
      />

      {departments.length > 0 && (
        <Tabs
          activeKey={activeDept}
          onChange={changeDept}
          tabBarStyle={{ marginBottom: 0 }}
          items={[
            { key: ALL_DEPARTMENTS, label: <TabLabel name="全部部门" pending={entries.filter(isPending).length} /> },
            ...departments.map((d) => ({
              key: d,
              label: <TabLabel name={d} pending={pendingByDept[d] ?? 0} />,
            })),
          ]}
        />
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder="按登记文件筛选"
          style={{ width: 300 }}
          options={recordOptions}
          value={recordId}
          filterOption={SEARCH_BY_LABEL}
          onChange={changeRecord}
        />
        <Segmented
          value={status}
          onChange={(v) => {
            setStatus(v as StatusFilter)
            setPage(1)
          }}
          options={[
            { value: 'all', label: withCount('全部', base.length) },
            { value: '待生成', label: withCount('待生成', basePending) },
            { value: '已生成', label: withCount('已生成', base.length - basePending) },
          ]}
        />
        <Input
          className="ml-auto"
          style={{ width: 220 }}
          allowClear
          prefix={<SearchOutlined className="text-[var(--color-stone)]" />}
          placeholder="搜索文件名称 / 编号"
          value={keyword}
          onChange={(e) => {
            setKeyword(e.target.value)
            setPage(1)
          }}
        />
        <Tooltip title="刷新">
          <Button aria-label="刷新" icon={<ReloadOutlined />} onClick={refresh} />
        </Tooltip>
      </div>

      <Table<SopTrainingEntry>
        rowKey="id"
        size="middle"
        loading={loading}
        columns={columns}
        dataSource={visible}
        scroll={{ x: 1000 }}
        rowSelection={{
          selectedRowKeys: selectedKeys,
          // rowKey 是字符串 id，统一成 string 再存，后面按 id 比对
          onChange: (keys) => setSelectedKeys(keys.map(String)),
          columnWidth: 44,
        }}
        pagination={{
          current: page,
          pageSize: PAGE_SIZE,
          total: visible.length,
          showSizeChanger: false,
          showTotal: (t) =>
            `共 ${t} 条${selectedRows.length > 0 ? `，已选 ${selectedRows.length} 条` : ''}`,
          onChange: setPage,
        }}
        locale={{
          emptyText: (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText}>
              {entries.length > 0 && scoped.length > 0 ? (
                <Button type="link" style={{ padding: 0 }} onClick={clearFilters}>
                  清空筛选条件
                </Button>
              ) : (
                entries.length === 0 && (
                  <span className="text-[13px] text-[var(--color-steel)]">
                    登记表「转培训」后，涉及部门的记录会自动出现在这里
                  </span>
                )
              )}
            </Empty>
          ),
        }}
      />

      {/* 安排场次弹窗（日期+标签/单独点人/全量选人）：条件渲染=每次打开全新挂载，按当前条目铺行 */}
      {sessionsTarget && (
        <SopEntrySessionsModal
          open
          recordId={sessionsTarget.recordId}
          recordLabel={sessionsTarget.recordLabel}
          department={sessionsTarget.department}
          method={sessionsTarget.method}
          recordCompleteTime={sessionsTarget.recordCompleteTime}
          recordLevel1Date={sessionsTarget.recordLevel1Date}
          entries={entries.filter(
            (e) => e.record_id === sessionsTarget.recordId && e.department === sessionsTarget.department,
          )}
          onClose={() => setSessionsTarget(null)}
          onSaved={refresh}
        />
      )}

      <SopMaterialsModal
        key={`materials-${materialsSeq}`}
        open={materialsOpen}
        base={materialsBase}
        initialStats={materialsInit}
        onClose={() => setMaterialsOpen(false)}
        onExport={(stats) => { void handleMaterialsExport(stats) }}
        loading={generating}
        // 考核方式是问答才出问答实操记录表：弹窗顶部放「满分设置」，从这套材料的受训人员（勾选条目的人员并集）里选人
        header={materialIds.length > 0 ? (
          <div className="space-y-4">
            {/* 培训目的：二级不输入，只读复用登记表（一级）填的 */}
            <TrainingPurposeField
              value={materialsBase?.training_purpose ?? null}
              editable={false}
              followLabel="登记表"
            />
            {/* 12-17 选题赋分：单条目生成时在弹窗里选题并给每道题赋分（多条目合并生成时题目区不显示，
                各条目在单独生成时各自赋分）。问答要赋分出自动成绩；笔试也要——题库自动带出的
                题没有分值，不赋分试卷每题都是 0 分（12-18 review） */}
            {(materialsBase?.assessment_method === '问答'
              || materialsBase?.assessment_method === '笔试') && materialIds.length === 1 && (
              <SopEntryAssessmentSection
                entry={materialEntry!}
                assessmentMethod={materialsBase.assessment_method}
                canManage={canManage}
                onEntryChange={(updated) => {
                  setEntries((prev) => prev.map((e) => (e.id === updated.id ? updated : e)))
                }}
              />
            )}
            {materialsBase?.assessment_method === '问答' && (
            <FullScoreSetting
              canEdit={canManage}
              candidates={materialsBase.trainees ?? []}
              value={materialsBase.full_score_names ?? []}
              onSave={async (names) => {
                // 勾选的每一条都存：选的人按姓名落到各自所在的条目上，弹窗里回显各条目名单的并集
                const applied = await setSopEntriesFullScores(materialIds, names)
                setMaterialsBase({
                  ...materialsBase,
                  full_score_names: [...new Set(Object.values(applied).flat())],
                })
              }}
            />
            )}
          </div>
        ) : undefined}
        width={materialsBase ? 680 : undefined}
      />

      <Modal
        key={`ledger-${ledgerSeq}`}
        open={ledgerOpen}
        title={ledgerTarget ? `「${ledgerTarget.department}」写培训台账` : '写培训台账'}
        okText="写入"
        okButtonProps={{ disabled: !ledgerDate }}
        confirmLoading={ledgerWriting}
        onOk={() => { void handleWriteLedger() }}
        onCancel={() => setLedgerOpen(false)}
        destroyOnHidden
      >
        <div className="space-y-3 text-sm">
          <div>
            <div className="mb-1 text-gray-500">培训日期（写入培训台账的日期）</div>
            <DatePicker value={ledgerDate} onChange={setLedgerDate} style={{ width: 200 }} />
          </div>
          <div className="text-gray-500">
            {ledgerTarget && ledgerTarget.personnel_count > 0
              ? `将按分类人员写入 ${ledgerTarget.personnel_count} 条台账记录（同工号+同日期+同主题已存在的自动跳过）。`
              : ledgerTarget
                ? `该条目未配置分类人员：将按「${ledgerTarget.department}」培训名单的在册参训人员写入台账记录。`
                : null}
          </div>
        </div>
      </Modal>
    </div>
  )
}
