'use client'

// 劳动合同档案（在职员工）：筛选 + 档案列表。
// 合同没有流转状态（续签在飞书审批里办），这一页只管档案信息和扫描件；「到期」是只读提示，
// 只看每位员工最新的一份合同。点一行打开合同详情（编辑 / 删除 / 扫描件都在详情里）。
// 筛选、页码、刷新计数都走同一条加载路径：变了就按当前条件重拉当前页。

import { useEffect, useMemo, useRef, useState } from 'react'
import { App, Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { FileAddOutlined, InboxOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { fetchLaborContracts } from '@/actions/hr'
import { useDebouncedCallback, useHasPermission, useHrDepartments } from '@/hooks/hr'
import { usePermissionStore } from '@/stores/permission'
import type { LaborContract, LaborContractListParams } from '@/types/hr'
import ContractDetailDrawer from './ContractDetailDrawer'
import ContractFormModal from './ContractFormModal'
import ContractImportModal from './ContractImportModal'
import { ArchiveSourceTag, ContractArchiveCell, ContractCell, PersonCell } from './ContractCells'
import styles from './laborContract.module.css'
import { STICKY_HEADER } from './stickyHeader'

// 「全部」是显式选项而不是占位文字：选中项始终写明当前筛的是什么
const EXPIRING_ALL = 0
const EXPIRING_FILTERS = [
  { value: EXPIRING_ALL, label: '全部合同' },
  { value: 30, label: '30 天内到期' },
  { value: 50, label: '50 天内到期' },
  { value: 90, label: '90 天内到期' },
  { value: 180, label: '180 天内到期' },
]

export default function ContractLedgerClient() {
  const { message } = App.useApp()
  // 水合安全的权限判断：页面在 Suspense 边界内
  const canManage = useHasPermission('hr:contract:manage')
  // 扫描件归档与批量导入只对全量数据范围（HR）开放：后端 ensure_can_archive 会拦，按钮按范围隐藏
  const isHr = usePermissionStore((s) => s.dataScopes['hr']) === 'all'
  const { departments } = useHrDepartments({ pageSize: 200 })

  const [rows, setRows] = useState<LaborContract[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [loading, setLoading] = useState(true)
  const [expiringDays, setExpiringDays] = useState<number | undefined>()
  const [department, setDepartment] = useState<string | undefined>()
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  // 录入 / 编辑 / 删除 / 归档 / 导入之后自增，触发重拉（条件不变时也要刷新）
  const [refreshSeq, setRefreshSeq] = useState(0)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)

  const seqRef = useRef(0)

  const filters = useMemo<LaborContractListParams>(() => ({
    keyword: keyword || undefined,
    expiring_days: expiringDays,
    department: department || undefined,
  }), [keyword, expiringDays, department])

  // 筛选 / 页码 / 刷新计数变化 → 按当前条件重拉。请求序号守卫：慢响应回来时若已有更新的查询，丢弃旧结果
  useEffect(() => {
    const seq = ++seqRef.current
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchLaborContracts({ ...filters, page, page_size: pageSize })
        if (cancelled || seq !== seqRef.current) return
        setRows(r.data)
        setTotal(r.meta.total)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载劳动合同档案失败')
      } finally {
        if (!cancelled && seq === seqRef.current) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, page, pageSize, refreshSeq])

  const applyKeyword = (value: string) => {
    setKeyword(value.trim())
    setPage(1)
  }
  const { run: debouncedKeyword } = useDebouncedCallback(applyKeyword, 300)

  const refreshAll = () => setRefreshSeq((n) => n + 1)

  const columns: ColumnsType<LaborContract> = [
    {
      title: '员工', key: 'employee', width: 260,
      render: (_, r) => (
        <PersonCell
          name={r.name}
          avatarUrl={r.avatar_url}
          employeeNumber={r.employee_number}
          department={r.department}
          position={r.position}
          onOpen={r.id ? () => setDetailId(r.id) : undefined}
        />
      ),
    },
    { title: '合同', key: 'contract', width: 360, render: (_, r) => <ContractCell contract={r} /> },
    {
      title: '签订日', key: 'sign_date', width: 120,
      render: (_, r) => <span className={r.sign_date ? styles.cellNum : styles.cellMuted}>{r.sign_date || '—'}</span>,
    },
    {
      title: '扫描件', key: 'archive', width: 96,
      render: (_, r) => <ContractArchiveCell source={r.source} status={r.archive_status} />,
    },
  ]

  const narrowed = !!(keyword || department || expiringDays)
  const emptyText = narrowed ? '这个筛选下没有合同。' : '还没有劳动合同档案。存量合同点右上角「导入存量合同」批量导入，单份点「录入合同」。'

  return (
    <div className="flex flex-col gap-4">
      <div className={styles.toolbar}>
        <Select
          prefix="到期"
          style={{ width: 156 }}
          value={expiringDays ?? EXPIRING_ALL}
          onChange={(v) => { setExpiringDays(v === EXPIRING_ALL ? undefined : v); setPage(1) }}
          options={EXPIRING_FILTERS}
          aria-label="按到期窗口筛选"
        />
        <Select
          allowClear
          showSearch
          prefix="部门"
          placeholder="全部部门"
          optionFilterProp="label"
          style={{ width: 196 }}
          value={department}
          onChange={(v) => { setDepartment(v); setPage(1) }}
          options={departments.map((d) => ({ value: d.name, label: d.name }))}
          aria-label="按部门筛选"
        />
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
        {canManage && (
          <div className={styles.toolbarActions}>
            {isHr && (
              <Button icon={<InboxOutlined />} onClick={() => setImportOpen(true)}>
                导入存量合同
              </Button>
            )}
            <Button type="primary" icon={<FileAddOutlined />} onClick={() => setFormOpen(true)}>
              录入合同
            </Button>
          </div>
        )}
      </div>

      <div className={styles.sourceLegend} role="note">
        <ArchiveSourceTag />
        <span className={styles.sourceLegendText}>
          员工档案里登记了合同期、但没有电子合同的，按只读行列出；补录电子合同后，这一行自动转为电子合同档案。
        </span>
      </div>

      <div className={styles.table}>
        <Table<LaborContract>
          rowKey={(r) => r.id ?? `archive:${r.employee_number}`}
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          dataSource={rows}
          // 整行可点开合同详情：编辑、扫描件都在详情里，不要求先发现「姓名能点」
          rowClassName={(r) => (r.source === 'employee_archive' ? styles.archiveRow : '')}
          onRow={(r) => (r.id
            ? { onClick: () => setDetailId(r.id), style: { cursor: 'pointer' } }
            : {})}
          scroll={{ x: 880 }}
          // 加载中传空白：loading 期间结果性文案会显示在加载圈下面
          locale={{ emptyText: loading ? null : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} /> }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 条合同记录`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
        />
      </div>

      <ContractDetailDrawer
        contractId={detailId}
        canManage={canManage}
        onClose={() => setDetailId(null)}
        onChanged={refreshAll}
      />

      <ContractFormModal
        open={formOpen}
        mode="create"
        onClose={() => setFormOpen(false)}
        onSaved={() => { setFormOpen(false); refreshAll() }}
      />

      <ContractImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={refreshAll}
      />
    </div>
  )
}
