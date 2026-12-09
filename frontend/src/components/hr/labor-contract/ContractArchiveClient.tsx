'use client'

// 电子档案库：从「扫描件归没归档」这个角度看同一批合同——还差谁没归档、按部门 / 学历挑人补扫、
// 存量电子档批量挂接。劳动合同页的第二个页签。
// 概览、补扫清单与批量挂接仅 HR 可用（后端按数据范围把关），这里按概览是否可读来控制入口显隐。
// 「导出补扫清单 / 批量挂接」画在外层页签行，通过 handle 调到这里。

import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type Ref } from 'react'
import { App, Button, Empty, Input, Progress, Segmented, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import {
  exportUnarchivedContracts,
  fetchContractArchive,
  fetchContractArchiveDepartments,
  fetchContractArchiveFilterOptions,
  fetchContractArchiveStats,
  fetchContractArchiveVersions,
  uploadContractArchive,
} from '@/actions/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import { usePermission } from '@/hooks/usePermission'
import { downloadBase64File } from '@/lib/hr/download'
import { formatDateTime } from '@/lib/hr/format'
import type {
  ContractArchiveDepartment,
  ContractArchiveRow,
  ContractArchiveStats,
} from '@/types/hr'
import ContractArchiveBatchImportModal from './ContractArchiveBatchImportModal'
import ContractArchiveUploadModal from './ContractArchiveUploadModal'
import ContractDetailDrawer from './ContractDetailDrawer'
import ContractFilePreview, { type PreviewTarget } from './ContractFilePreview'
import { ArchiveStatusTag, ContractCell, ContractStatusTag, PersonCell, ToneTag } from './ContractCells'
import styles from './laborContract.module.css'
import { STICKY_HEADER } from './stickyHeader'

type ArchiveFilter = 'unarchived' | 'archived' | 'all'
type Population = 'in_service' | 'departed' | 'all'

/** 「本科及以上」快捷筛选：按档案里常见的学历取值 */
const BACHELOR_PLUS = ['本科', '硕士', '博士', '研究生', '硕士研究生', '博士研究生', '双学位', 'MBA', 'EMBA']

const PAGE_SIZE = 20

/** 某个人群（在职 / 离职 / 全部）下的未归档、已归档份数 */
function populationCounts(stats: ContractArchiveStats | null, population: Population) {
  if (!stats) return null
  if (population === 'departed') {
    return { unarchived: stats.departed_unarchived, archived: stats.departed_archived }
  }
  if (population === 'all') {
    return {
      unarchived: stats.in_service_unarchived + stats.departed_unarchived,
      archived: stats.in_service_archived + stats.departed_archived,
    }
  }
  return { unarchived: stats.in_service_unarchived, archived: stats.in_service_archived }
}

function percentText(done: number, total: number): string {
  if (total <= 0) return '—'
  const percent = (done / total) * 100
  if (percent === 0) return '0%'
  return percent < 1 ? `${percent.toFixed(1)}%` : `${Math.round(percent)}%`
}

/** 归档进度的一行：人群 + 进度条 + 已归档 / 总数 */
function ProgressRow({ label, done, total }: { label: string; done: number; total: number }) {
  return (
    <div className={styles.progressRow}>
      <span className={styles.progressLabel}>{label}</span>
      <Progress
        percent={total > 0 ? (done / total) * 100 : 0}
        showInfo={false}
        size="small"
        strokeColor="var(--color-primary)"
        railColor="var(--color-hairline)"
        aria-label={`${label}归档进度`}
      />
      <span className={styles.progressValue}>
        {total > 0 ? `${done} / ${total}` : '暂无合同'}
        {total > 0 && <span className={styles.progressPercent}>{percentText(done, total)}</span>}
      </span>
    </div>
  )
}

export interface ContractArchiveHandle {
  /** 打开「批量挂接」 */
  openBatchImport: () => void
  /** 按当前筛选导出补扫清单；失败已在这里提示，不向外抛 */
  exportUnarchivedList: () => Promise<void>
}

interface Props {
  ref?: Ref<ContractArchiveHandle>
  /** 外层通知刷新（台账里归档了合同后切回来） */
  refreshKey?: number
  /** 读完概览后回传「是不是全量数据范围（HR）」，外层据此画 HR 专属按钮 */
  onHrChange?: (isHr: boolean) => void
  /** 档案库里归档了合同之后通知外层（台账的「归档」列要刷新） */
  onChanged?: () => void
}

export default function ContractArchiveClient({ ref, refreshKey = 0, onHrChange, onChanged }: Props) {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:contract:manage')

  const [rows, setRows] = useState<ContractArchiveRow[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [archiveFilter, setArchiveFilter] = useState<ArchiveFilter>('unarchived')
  const [population, setPopulation] = useState<Population>('in_service')
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [department, setDepartment] = useState<string | undefined>()
  const [education, setEducation] = useState<string[]>([])
  const [educationOptions, setEducationOptions] = useState<string[]>([])
  const [stats, setStats] = useState<ContractArchiveStats | null>(null)
  const [departments, setDepartments] = useState<ContractArchiveDepartment[]>([])
  const [statsSeq, setStatsSeq] = useState(0)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  // 行内直接上传 / 查看原件
  const [uploadTarget, setUploadTarget] = useState<ContractArchiveRow | null>(null)
  const [preview, setPreview] = useState<PreviewTarget | null>(null)
  const [viewingId, setViewingId] = useState<string | null>(null)

  const seqRef = useRef(0)

  /** 按当前的部门 / 学历筛选导出补扫清单（按钮在外层页签行，加载态也由那边管） */
  const handleExport = useCallback(async () => {
    try {
      const r = await exportUnarchivedContracts(department, education.length ? education.join(',') : undefined)
      downloadBase64File(r.base64, r.filename || '合同补扫清单.xlsx')
      message.success('补扫清单已导出')
    } catch (e) {
      message.error(e instanceof Error ? e.message : '导出失败')
    }
    // message 刻意不进依赖：App.useApp() 的实例进依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [department, education])

  // 导出要用当前的部门 / 学历筛选，handle 随这两个筛选重建
  useImperativeHandle(ref, () => ({
    openBatchImport: () => setImportOpen(true),
    exportUnarchivedList: handleExport,
  }), [handleExport])

  const filters = useMemo(() => ({
    archive_status: archiveFilter === 'all' ? undefined : archiveFilter,
    population,
    keyword: keyword || undefined,
    department,
    education: education.length ? education.join(',') : undefined,
  }), [archiveFilter, population, keyword, department, education])

  // 筛选 / 页码 / 刷新计数变化 → 按当前条件重拉；请求序号守卫丢弃过期响应
  useEffect(() => {
    const seq = ++seqRef.current
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchContractArchive({ ...filters, page, page_size: PAGE_SIZE })
        if (cancelled || seq !== seqRef.current) return
        setRows(r.data)
        setTotal(r.meta.total)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载档案库失败')
      } finally {
        if (!cancelled && seq === seqRef.current) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, page, refreshKey, statsSeq])

  // 概览与部门 / 学历下拉；非全量数据范围读不到概览（403），列表照常，HR 专属入口不显示
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const [statsRes, deptRes, optionsRes] = await Promise.allSettled([
        fetchContractArchiveStats(),
        fetchContractArchiveDepartments(),
        fetchContractArchiveFilterOptions(),
      ])
      if (cancelled) return
      const nextStats = statsRes.status === 'fulfilled' ? statsRes.value.data : null
      setStats(nextStats)
      setDepartments(deptRes.status === 'fulfilled' ? (deptRes.value.data || []) : [])
      setEducationOptions(optionsRes.status === 'fulfilled' ? (optionsRes.value.data.education || []) : [])
      onHrChange?.(nextStats?.can_archive === true)
    })()
    return () => { cancelled = true }
  }, [statsSeq, refreshKey, onHrChange])

  const isHr = stats?.can_archive === true
  const counts = populationCounts(stats, population)

  const applyKeyword = (value: string) => {
    setKeyword(value.trim())
    setPage(1)
  }
  const { run: debouncedKeyword } = useDebouncedCallback(applyKeyword, 300)

  const refreshAll = () => {
    setStatsSeq((n) => n + 1)
    onChanged?.()
  }

  /** 行内「查看原件」：先取版本列表找到当前版，再打开预览 */
  const viewCurrent = async (r: ContractArchiveRow) => {
    setViewingId(r.id)
    try {
      const versions = (await fetchContractArchiveVersions(r.id)).data || []
      const current = versions.find((v) => v.is_current) ?? versions[0]
      if (!current) {
        message.warning('这份合同还没有扫描件')
        return
      }
      setPreview({ contractId: r.id, versionId: current.id, fileName: current.file_name, contentType: current.content_type })
    } catch (e) {
      message.error(e instanceof Error ? e.message : '获取原件失败')
    } finally {
      setViewingId(null)
    }
  }

  // 「本科及以上」快捷筛选：只选档案里实际出现过的取值；再点一次取消
  const bachelorValues = BACHELOR_PLUS.filter((e) => educationOptions.includes(e))
  const bachelorActive = bachelorValues.length > 0 && bachelorValues.every((e) => education.includes(e))
  const toggleBachelor = () => {
    setEducation(bachelorActive ? [] : bachelorValues)
    setPage(1)
  }

  const columns: ColumnsType<ContractArchiveRow> = [
    {
      title: '员工', key: 'employee', width: 250,
      render: (_, r) => (
        <PersonCell
          name={r.name}
          avatarUrl={r.avatar_url}
          employeeNumber={r.employee_number}
          department={r.department}
          position={r.position}
          onOpen={() => setDetailId(r.id)}
          badge={r.is_departed ? <ToneTag tone="history">离职</ToneTag> : undefined}
        />
      ),
    },
    { title: '学历', dataIndex: 'education', width: 72, render: (v) => v || '—' },
    { title: '合同', key: 'contract', width: 310, render: (_, r) => <ContractCell contract={r} /> },
    { title: '合同状态', key: 'status', width: 104, render: (_, r) => <ContractStatusTag status={r.status} label={r.status_label} /> },
    {
      title: '归档', key: 'archive', width: 190,
      render: (_, r) => (
        <div className={styles.cellStack}>
          <ArchiveStatusTag status={r.archive_status} />
          {r.archive_status === 'archived' && (
            <Tooltip title={r.archive_file_name || undefined}>
              <span className={styles.cellSub}>{formatDateTime(r.archive_uploaded_at)} 归档</span>
            </Tooltip>
          )}
        </div>
      ),
    },
    {
      title: '操作', key: 'actions', width: 170, fixed: 'right',
      render: (_, r) => (
        <span className={styles.cellLine}>
          {r.archive_status !== 'archived' && r.can_archive && (
            <Button type="link" size="small" className={styles.rowAction} onClick={() => setUploadTarget(r)}>
              上传扫描件
            </Button>
          )}
          {r.archive_status === 'archived' && r.can_access_file && (
            <Button type="link" size="small" className={styles.rowAction} loading={viewingId === r.id}
              onClick={() => void viewCurrent(r)}>
              查看原件
            </Button>
          )}
          <Button size="small" autoInsertSpace={false} className={styles.rowAction} onClick={() => setDetailId(r.id)}>
            详情
          </Button>
        </span>
      ),
    },
  ]

  return (
    <div className="flex flex-col gap-4">
      {stats && (
        <section className={styles.progressCard} aria-label="归档进度">
          <div className={styles.progressHead}>
            <h2 className={styles.progressTitle}>归档进度</h2>
            <p className={styles.progressNote}>先补本科及以上人员的合同，再逐步补齐一般员工。</p>
            <p className={styles.progressNote}>每周一自动汇总未归档清单给 HR。</p>
          </div>
          <div className={styles.progressRows}>
            <ProgressRow label="在职人员" done={stats.in_service_archived} total={stats.in_service_archived + stats.in_service_unarchived} />
            <ProgressRow label="离职人员" done={stats.departed_archived} total={stats.departed_archived + stats.departed_unarchived} />
          </div>
        </section>
      )}

      <div className={styles.toolbar}>
        <Segmented
          value={archiveFilter}
          onChange={(v) => { setArchiveFilter(v as ArchiveFilter); setPage(1) }}
          options={[
            { value: 'unarchived', label: <>未归档{counts && <span className={styles.segCount}>{counts.unarchived}</span>}</> },
            { value: 'archived', label: <>已归档{counts && <span className={styles.segCount}>{counts.archived}</span>}</> },
            { value: 'all', label: <>全部{counts && <span className={styles.segCount}>{counts.unarchived + counts.archived}</span>}</> },
          ]}
        />
        {/* 离职人员 / 全部人员只有全量数据范围（HR）可用，后端对其他人一律按在职收敛 */}
        {isHr && (
          <Select
            prefix="人员"
            style={{ width: 138 }}
            value={population}
            onChange={(v) => { setPopulation(v); setPage(1) }}
            options={[
              { label: '在职人员', value: 'in_service' },
              { label: '离职人员', value: 'departed' },
              { label: '全部人员', value: 'all' },
            ]}
            aria-label="人员范围"
          />
        )}
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          prefix="部门"
          placeholder="全部部门"
          style={{ width: 218 }}
          value={department}
          onChange={(v) => { setDepartment(v); setPage(1) }}
          options={departments.map((d) => ({
            value: d.department,
            label: `${d.department}（未归档 ${d.unarchived}）`,
          }))}
          aria-label="按部门筛选"
        />
        <Select
          mode="multiple"
          allowClear
          maxTagCount="responsive"
          prefix="学历"
          placeholder="不限"
          style={{ width: 150 }}
          value={education}
          onChange={(v) => { setEducation(v); setPage(1) }}
          options={educationOptions.map((e) => ({ value: e, label: e }))}
          aria-label="按学历筛选"
        />
        <Button type={bachelorActive ? 'primary' : 'default'} onClick={toggleBachelor}>
          本科及以上
        </Button>
        <Input
          allowClear
          prefix={<SearchOutlined style={{ color: 'var(--color-stone)' }} />}
          placeholder="姓名 / 工号"
          // 搜索框吃掉行内剩余宽度；行放不下时它先收窄，其它筛选保持原样
          style={{ flex: '1 1 150px', minWidth: 150, maxWidth: 220 }}
          value={keywordInput}
          onChange={(e) => { setKeywordInput(e.target.value); debouncedKeyword(e.target.value) }}
          onPressEnter={(e) => applyKeyword((e.target as HTMLInputElement).value)}
        />
        <Tooltip title="刷新">
          <Button aria-label="刷新" icon={<ReloadOutlined />} onClick={refreshAll} />
        </Tooltip>
      </div>

      <div className={styles.table}>
        <Table<ContractArchiveRow>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          dataSource={rows}
          scroll={{ x: 1040 }}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个筛选下没有合同。" /> }}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 份合同`,
            onChange: setPage,
          }}
        />
      </div>

      <ContractDetailDrawer
        contractId={detailId}
        canManage={canManage}
        onClose={() => setDetailId(null)}
        onChanged={refreshAll}
      />

      <ContractArchiveUploadModal
        open={!!uploadTarget}
        title={uploadTarget ? `上传合同扫描件：${uploadTarget.name}` : '上传合同扫描件'}
        onCancel={() => setUploadTarget(null)}
        onSubmit={async (file, remark) => {
          if (!uploadTarget) return
          const r = await uploadContractArchive(uploadTarget.id, file, remark)
          message.success(r.message || '已归档')
          setUploadTarget(null)
          refreshAll()
        }}
      />

      <ContractFilePreview target={preview} onClose={() => setPreview(null)} />

      <ContractArchiveBatchImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={refreshAll}
      />
    </div>
  )
}
