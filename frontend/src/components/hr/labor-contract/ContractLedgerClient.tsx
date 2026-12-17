'use client'

// 劳动合同档案（在职员工）：筛选 + 档案列表。
// 合同行本身不做流转，这一页管档案信息和扫描件；「合同状态」由后端按到期日和续签记录现算，
// 只看每位员工最新的一份合同。状态列只放状态徽标；续签的操作（发起 / 终止 / 撤销）在表格
// 最右的「操作」列。点一行打开合同详情（编辑 / 删除 / 扫描件都在详情里）。
// 筛选、页码、刷新计数都走同一条加载路径：变了就按当前条件重拉当前页。

import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { App, Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { FileAddOutlined, InboxOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { fetchLaborContracts } from '@/actions/hr'
import { cancelContractRenewal, startContractRenewal, terminateContract } from '@/lib/api/hr'
import { renewalActions } from '@/lib/hr'
import { useDebouncedCallback, useHasPermission, useHrDepartments } from '@/hooks/hr'
import { usePermissionStore } from '@/stores/permission'
import type { ContractStatus, LaborContract, LaborContractListParams } from '@/types/hr'
import ContractDetailDrawer from './ContractDetailDrawer'
import ContractFormModal from './ContractFormModal'
import ContractImportModal from './ContractImportModal'
import { ArchiveSourceTag, ContractArchiveCell, ContractCell, PersonCell } from './ContractCells'
import { ContractStatusBadge } from './ContractStatusBadge'
import { confirmAsync } from './confirm'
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

const STATUS_ALL = 'all'
type StatusFilter = ContractStatus | typeof STATUS_ALL
const STATUS_FILTERS: { value: StatusFilter; label: string }[] = [
  { value: STATUS_ALL, label: '全部状态' },
  { value: 'normal', label: '正常' },
  { value: 'renewing', label: '续签中' },
  { value: 'unrenewed', label: '未续签' },
  { value: 'terminated', label: '终止' },
]

export default function ContractLedgerClient() {
  const { message, modal } = App.useApp()
  // 水合安全的权限判断：页面在 Suspense 边界内
  const canManage = useHasPermission('hr:contract:manage')
  // 扫描件归档、批量导入、合同状态与续签只对全量数据范围（HR）开放：后端会拦，入口按范围隐藏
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
  const [status, setStatus] = useState<ContractStatus | undefined>()
  // 有续签请求在途的那一行：按钮暂不可点，防重复发起
  const [busyNumber, setBusyNumber] = useState<string | null>(null)
  // 录入 / 编辑 / 删除 / 归档 / 导入 / 续签操作之后自增，触发重拉（条件不变时也要刷新）
  const [refreshSeq, setRefreshSeq] = useState(0)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)

  const seqRef = useRef(0)

  const filters = useMemo<LaborContractListParams>(() => ({
    keyword: keyword || undefined,
    expiring_days: expiringDays,
    department: department || undefined,
    status,
  }), [keyword, expiringDays, department, status])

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

  /** 续签类操作的公共收口：请求在途时这一行的按钮禁用，成功后重拉列表；失败原因用后端给的文案 */
  async function runRenewalAction(
    row: LaborContract, request: () => Promise<{ message?: string }>, done: string,
  ) {
    setBusyNumber(row.employee_number)
    try {
      const res = await request()
      message.success(res.message || done)
      refreshAll()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '操作失败，请稍后重试')
    } finally {
      setBusyNumber(null)
    }
  }

  /** 发起续签：会真的给部门负责人发飞书卡片，先确认 */
  function handleStart(row: LaborContract) {
    confirmAsync(modal, {
      title: `为 ${row.name} 发起续签？`,
      content: `将给「${row.department}」的部门负责人发飞书卡片，确认是否续签（原合同 ${row.end_date} 到期）。负责人同意后，系统会通知 HR 接收人和员工本人，员工到人事部签纸质合同。`,
      okText: '发起',
      onOk: () => runRenewalAction(
        row, () => startContractRenewal(row.employee_number), '已通知部门负责人',
      ),
    })
  }

  /** 标记终止：线下已定好到期不续签；进行中的续签会一并撤销 */
  function handleTerminate(row: LaborContract) {
    // 负责人已经同意时员工可能已收到签约通知，不能再说「不会收到通知」
    const employeeNote = row.renewal?.status === 'agreed'
      ? (row.renewal.employee_notified
          ? '负责人已同意，员工本人也已收到签约通知；终止后请线下告知相关人。'
          : '负责人已同意，请确认员工通知情况并线下告知本人。')
      : '员工本人不会收到通知。'
    confirmAsync(modal, {
      title: `将 ${row.name} 的合同标记为终止？`,
      content: `合同 ${row.end_date} 到期后不再续签。${employeeNote}${
        row.renewal ? '进行中的续签会一并撤销，负责人的卡片按钮随之失效。' : ''
      }标记后可以撤销。`,
      okText: '标记终止',
      onOk: () => runRenewalAction(row, () => terminateContract(row.employee_number), '已标记终止'),
    })
  }

  /** 撤销续签 / 终止记录：合同状态回到按到期日计算 */
  function handleCancel(row: LaborContract) {
    const renewal = row.renewal
    let content = '撤销后负责人的卡片按钮随之失效，合同状态回到按到期日计算。'
    if (row.contract_status === 'terminated') {
      content = '撤销后不再标记终止，合同状态回到按到期日计算；可以重新发起续签。'
    } else if (renewal?.status === 'agreed') {
      // 负责人已经同意、可能已经通知了员工：撤销是 HR 的决定，要自己去说
      content = renewal.employee_notified
        ? '负责人已同意，员工本人也已收到签约通知；撤销后请线下告知相关人。合同状态回到按到期日计算。'
        : '负责人已同意续签；撤销后请线下告知负责人。合同状态回到按到期日计算。'
    }
    confirmAsync(modal, {
      title: row.contract_status === 'terminated' ? `撤销 ${row.name} 的终止标记？` : `撤销 ${row.name} 的续签记录？`,
      content,
      okText: '撤销',
      onOk: () => {
        if (renewal) void runRenewalAction(row, () => cancelContractRenewal(renewal.id), '已撤销')
      },
    })
  }

  // 合同状态与续签操作只对 HR 显示：状态带着续签的决定，后端只下发给全量数据范围
  const statusColumn: ColumnsType<LaborContract> = [{
    title: '状态', key: 'status', width: 170,
    // 状态是每位员工最新一份合同的；历史合同行不带
    render: (_, r) => (r.is_latest ? <ContractStatusBadge row={r} note /> : <span className={styles.cellMuted}>—</span>),
  }]

  const actionColumn: ColumnsType<LaborContract> = [{
    title: '操作', key: 'actions', width: 150, fixed: 'right',
    render: (_, r) => {
      const actions = renewalActions(r)
      if (!actions.start && !actions.terminate && !actions.cancel) return <span className={styles.cellMuted}>—</span>
      // 整行点击会打开合同详情，按钮要拦住冒泡
      const run = (action: () => void) => (event: MouseEvent) => {
        event.stopPropagation()
        action()
      }
      const busy = busyNumber === r.employee_number
      return (
        <span className={styles.rowLinks}>
          {actions.start && (
            <Button type="link" size="small" className={styles.rowAction} disabled={busy} onClick={run(() => handleStart(r))}>
              发起续签
            </Button>
          )}
          {actions.terminate && (
            <Button type="link" size="small" className={styles.rowAction} disabled={busy} onClick={run(() => handleTerminate(r))}>
              终止
            </Button>
          )}
          {actions.cancel && (
            <Button type="link" size="small" className={styles.rowAction} disabled={busy} onClick={run(() => handleCancel(r))}>
              撤销
            </Button>
          )}
        </span>
      )
    },
  }]

  // 列宽合计（HR）1116：1440 宽度下不横向滚动；更窄时「操作」列固定在右侧
  const columns: ColumnsType<LaborContract> = [
    {
      title: '员工', key: 'employee', width: 240,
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
    { title: '合同', key: 'contract', width: 340, render: (_, r) => <ContractCell contract={r} /> },
    ...(isHr ? statusColumn : []),
    {
      title: '签订日', key: 'sign_date', width: 120,
      render: (_, r) => <span className={r.sign_date ? styles.cellNum : styles.cellMuted}>{r.sign_date || '—'}</span>,
    },
    {
      title: '扫描件', key: 'archive', width: 96,
      render: (_, r) => <ContractArchiveCell source={r.source} status={r.archive_status} />,
    },
    ...(isHr && canManage ? actionColumn : []),
  ]

  const narrowed = !!(keyword || department || expiringDays || status)
  const emptyText = narrowed ? '这个筛选下没有合同。' : '还没有劳动合同档案。存量合同点右上角「导入合同」批量导入，单份点「录入合同」。'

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
        {isHr && (
          <Select<StatusFilter>
            prefix="状态"
            style={{ width: 144 }}
            value={status ?? STATUS_ALL}
            onChange={(v) => { setStatus(v === STATUS_ALL ? undefined : v); setPage(1) }}
            options={STATUS_FILTERS}
            aria-label="按合同状态筛选"
          />
        )}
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
                导入合同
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
          scroll={{ x: isHr ? 1120 : 800 }}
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
        allowReceipt
        onClose={() => setDetailId(null)}
        onChanged={refreshAll}
      />

      <ContractFormModal
        open={formOpen}
        mode="create"
        canArchive={isHr}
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
