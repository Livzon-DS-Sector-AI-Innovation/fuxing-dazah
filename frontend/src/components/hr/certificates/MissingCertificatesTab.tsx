'use client'

// 缺件清单：应交而没交的证件，按人汇总成一员一行，供 HR 催收。
// 后端一次给全量清单（按员工 × 类别逐行、顺序不固定），这里按人合并、同部门的挨着排，
// 并算出每类证件各有多少人没交——做成筛选胶囊，一眼看出缺得最多的是哪类。
// 部门、类别、关键词都是前端筛选（数据已在手），不用等接口；导出走后端，只认部门。

import { useMemo, useState, type ReactNode } from 'react'
import { App, Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useRouter } from 'next/navigation'
import { DownloadOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { exportMissingCertificates } from '@/actions/hr'
import { downloadBase64File } from '@/lib/hr'
import {
  CERTIFICATE_CATEGORY_LABELS,
  type CertificateCategory,
  type MissingCertificateItem,
} from '@/types/hr'
import { PersonCell } from '../labor-contract/ContractCells'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import { type CertificateDetailTarget } from './CertificateDetailDrawer'
import {
  countMissingByCategory,
  filterMissingGroups,
  groupMissingCertificates,
  missingTotal,
  type MissingGroup,
} from './missingGroups'
import styles from './certificates.module.css'

const CATEGORY_OPTIONS = (Object.entries(CERTIFICATE_CATEGORY_LABELS) as [CertificateCategory, string][])
  .map(([value, label]) => ({ value, label }))

interface Props {
  /** 全量缺件清单；null = 还在加载 */
  missing: MissingCertificateItem[] | null
  /** 加载失败：表格里给重试，不弹一个空列表冒充「都交齐了」 */
  failed: boolean
  departments: string[]
  onRetry: () => void
  onOpenDetail: (target: CertificateDetailTarget) => void
}

/** 缺件类别筛选胶囊：选中反白（DESIGN.md 的 pill-tab），选中样式只认 aria-pressed */
function FilterChip({ active, onClick, children }: {
  active: boolean
  onClick: () => void
  children: ReactNode
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      className={styles.chip}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

export default function MissingCertificatesTab({
  missing, failed, departments, onRetry, onOpenDetail,
}: Props) {
  const { message } = App.useApp()
  const router = useRouter()
  const [department, setDepartment] = useState<string | undefined>()
  const [category, setCategory] = useState<CertificateCategory | undefined>()
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [exporting, setExporting] = useState(false)

  const groups = useMemo(() => groupMissingCertificates(missing ?? []), [missing])

  // 先按部门、关键词收窄：胶囊上的人数跟着这个范围变，点类别再往下筛
  const scoped = useMemo(
    () => filterMissingGroups(groups, { department, keyword }),
    [groups, department, keyword],
  )
  const counts = useMemo(() => countMissingByCategory(scoped), [scoped])
  const visible = useMemo(
    () => (category ? filterMissingGroups(scoped, { category }) : scoped),
    [scoped, category],
  )

  const openDetail = (g: MissingGroup) => onOpenDetail({ employeeId: g.employee_id })

  const handleExport = async () => {
    setExporting(true)
    try {
      const r = await exportMissingCertificates(department)
      downloadBase64File(r.base64, r.filename || '证件缺件清单.xlsx')
    } catch (e) {
      message.error(e instanceof Error ? e.message : '导出失败')
    } finally {
      setExporting(false)
    }
  }

  const columns: ColumnsType<MissingGroup> = [
    {
      title: '员工',
      key: 'employee',
      width: 280,
      render: (_, g) => (
        <PersonCell
          name={g.employee_name}
          employeeNumber={g.employee_number || undefined}
          department={g.department}
          onOpen={() => openDetail(g)}
        />
      ),
    },
    {
      title: '重点岗位',
      key: 'key',
      width: 120,
      // 只有重点岗位才写「是」：这一列绝大多数是「—」，写满了反而看不出谁是要追加证件的人
      render: (_, g) => (g.is_key_position ? <span className={styles.cellMain}>是</span> : <span className={styles.cellMuted}>—</span>),
    },
    {
      title: '缺件',
      key: 'missing',
      // 这张表里每一行都是要办的事，不必逐件再上警示色：缺几件写重一点，缺的是哪几类用正文列出
      render: (_, g) => (
        <span className={styles.cellLine}>
          <span className={styles.cellMain}>缺 {g.missing.length} 件</span>
          <span>
            {g.missing.map((m) => m.category_label || CERTIFICATE_CATEGORY_LABELS[m.category]).join('、')}
          </span>
        </span>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      render: (_, g) => (
        // 员工档案页默认停在「证件档案」页签，上传（带自动识别）在那里
        <Button type="link" size="small" className={styles.rowAction} onClick={() => router.push(`/hr/profile/${g.employee_id}`)}>
          去补交
        </Button>
      ),
    },
  ]

  const narrowed = !!(keyword || department || category)
  const emptyText = failed
    ? '缺件清单没有加载出来。'
    : narrowed
      ? '这个筛选下没有缺件的人。'
      : '应交的证件都已经交齐了。'

  return (
    <div className="flex flex-col gap-4">
      {/* 清单没加载出来时不出胶囊：那时人数算不出来，「全部 0 人」会被读成都交齐了 */}
      {missing !== null && <div className={styles.chipRow} role="group" aria-label="按缺件类别筛选">
        <FilterChip
          active={!category}
          onClick={() => { setCategory(undefined); setPage(1) }}
        >
          全部 <b>{scoped.length}</b> 人
        </FilterChip>
        {CATEGORY_OPTIONS.map(({ value, label }) => (
          counts[value]
            ? (
              <FilterChip
                key={value}
                active={category === value}
                onClick={() => { setCategory(category === value ? undefined : value); setPage(1) }}
              >
                缺{label} <b>{counts[value]}</b> 人
              </FilterChip>
            )
            : null
        ))}
      </div>}

      <search className={styles.toolbar} aria-label="筛选缺件清单">
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          prefix="部门"
          placeholder="全部部门"
          style={{ width: 196 }}
          value={department}
          onChange={(v) => { setDepartment(v); setPage(1) }}
          options={departments.map((d) => ({ value: d, label: d }))}
          aria-label="按部门筛选"
        />
        <Input
          allowClear
          prefix={<SearchOutlined style={{ color: 'var(--color-stone)' }} />}
          placeholder="姓名 / 工号 / 部门"
          aria-label="按姓名、工号或部门搜索"
          style={{ flex: '1 1 150px', minWidth: 150, maxWidth: 240 }}
          value={keywordInput}
          onChange={(e) => { setKeywordInput(e.target.value); setKeyword(e.target.value.trim()); setPage(1) }}
        />
        <Tooltip title="刷新">
          <Button aria-label="刷新缺件清单" icon={<ReloadOutlined />} onClick={onRetry} />
        </Tooltip>
        <div className={styles.toolbarActions}>
          <Tooltip title={department ? `导出「${department}」的全部缺件人员` : '导出全部缺件人员'}>
            <Button icon={<DownloadOutlined />} loading={exporting} onClick={() => void handleExport()}>
              导出 Excel
            </Button>
          </Tooltip>
        </div>
      </search>

      {/* 导出只认部门：点了缺件类别时，屏幕上是其中一部分，说清楚 Excel 里有什么 */}
      {category && (
        <p className={styles.note}>
          现在只列出缺「{CERTIFICATE_CATEGORY_LABELS[category]}」的人；导出的 Excel 里是他们的全部缺件，不按类别筛。
        </p>
      )}

      <div className={styles.table}>
        <Table<MissingGroup>
          rowKey="employee_id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={missing === null && !failed}
          columns={columns}
          dataSource={visible}
          onRow={(g) => ({ onClick: () => openDetail(g), style: { cursor: 'pointer' } })}
          scroll={{ x: 760 }}
          locale={{
            emptyText: missing === null && !failed ? null : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText}>
                {failed && <Button onClick={onRetry}>重新加载</Button>}
              </Empty>
            ),
          }}
          pagination={{
            current: page,
            pageSize,
            total: visible.length,
            showSizeChanger: true,
            pageSizeOptions: [50, 100, 200],
            showTotal: (t) => `共 ${t} 人、${missingTotal(visible)} 件`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
        />
      </div>
    </div>
  )
}
