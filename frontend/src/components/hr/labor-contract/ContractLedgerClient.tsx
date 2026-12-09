'use client'

// 在职合同台账：顶部一条续签流程导轨（哪个环节有多少份待办，点了就筛）+ 筛选 + 台账。
// 期限 / 状态标签由后端按签订次数自动计算下发，前端只读展示；
// 行上的按钮直接进到那份合同的办理抽屉（动作都在抽屉里做，单入口防误触）。
// 筛选、页码、刷新计数都走同一条加载路径：变了就按当前条件重拉当前页。
// 「录入合同 / Excel导入」按钮画在外层页签行，通过 handle 打开这里的弹窗。

import { useEffect, useImperativeHandle, useMemo, useRef, useState, type Ref } from 'react'
import { App, Button, Checkbox, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { fetchLaborContracts, fetchLaborContractStats } from '@/actions/hr'
import { useDebouncedCallback, useHasPermission, useHrDepartments } from '@/hooks/hr'
import { NOTICE_PERIOD_DAYS, rowIdleText, rowNextAction } from '@/lib/hr'
import type { ContractTodoKey, LaborContract, LaborContractListParams, LaborContractStats } from '@/types/hr'
import { LedgerImportModal } from '@/components/hr/LedgerImportModal'
import ContractDetailDrawer from './ContractDetailDrawer'
import ContractFormModal from './ContractFormModal'
import ContractStageRail from './ContractStageRail'
import { ArchiveStatusTag, ContractCell, ContractStatusTag, PersonCell } from './ContractCells'
import styles from './laborContract.module.css'
import { STICKY_HEADER } from './stickyHeader'

// 「全部」是显式选项而不是占位文字：选中项始终写明当前筛的是什么，不用靠有没有清除叉来猜
const STATUS_ALL = 'all'
const EXPIRING_ALL = 0

// 状态筛选的值直接透传后端 status 参数（逗号分隔多值）
const STATUS_FILTERS = [
  { value: STATUS_ALL, label: '全部状态' },
  { value: 'active', label: '生效中' },
  { value: 'pending_renewal', label: '公告期' },
  { value: 'renewing', label: '续签办理中' },
  { value: 'expired_unrenewed', label: '到期未续签' },
  { value: 'terminated', label: '已终止' },
  { value: 'superseded', label: '已续签取代' },
]

const EXPIRING_FILTERS = [
  { value: EXPIRING_ALL, label: '不限' },
  { value: NOTICE_PERIOD_DAYS, label: `${NOTICE_PERIOD_DAYS} 天内` },
  { value: 90, label: '90 天内' },
  { value: 180, label: '180 天内' },
]

type ListFilters = Omit<LaborContractListParams, 'page' | 'page_size' | 'education'>

export interface ContractLedgerHandle {
  /** 打开「录入合同」 */
  openCreate: () => void
  /** 打开「Excel导入」 */
  openImport: () => void
}

interface Props {
  ref?: Ref<ContractLedgerHandle>
  /** 外层通知刷新（在电子档案库归档后切回来，「归档」列要是最新的） */
  refreshKey?: number
  /** 进页面就筛在某个环节口径（?todo=，人事看板待办栏用）；不传看全部合同 */
  initialTodo?: ContractTodoKey
  /** 台账里推进了流程之后通知外层 */
  onChanged?: () => void
}

export default function ContractLedgerClient({ ref, refreshKey = 0, initialTodo, onChanged }: Props) {
  const { message } = App.useApp()
  // 水合安全的权限判断：页面在 Suspense 边界内
  const canManage = useHasPermission('hr:contract:manage')
  const canApprove = useHasPermission('hr:contract:approve')
  const { departments } = useHrDepartments({ pageSize: 200 })

  const [rows, setRows] = useState<LaborContract[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [loading, setLoading] = useState(true)
  const [stats, setStats] = useState<LaborContractStats | null>(null)
  // 默认看全部合同：台账页先让人找得到合同，「需要处理」在导轨上一键可达
  const [todo, setTodo] = useState<ContractTodoKey | undefined>(initialTodo)
  const [status, setStatus] = useState<string | undefined>()
  const [expiringDays, setExpiringDays] = useState<number | undefined>()
  const [department, setDepartment] = useState<string | undefined>()
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [includeHistory, setIncludeHistory] = useState(false)
  // 办理 / 录入 / 导入之后自增，触发重拉（条件不变时也要刷新）
  const [refreshSeq, setRefreshSeq] = useState(0)
  const [statsSeq, setStatsSeq] = useState(0)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)

  const seqRef = useRef(0)

  useImperativeHandle(ref, () => ({
    openCreate: () => setFormOpen(true),
    openImport: () => setImportOpen(true),
  }), [])

  const filters = useMemo<ListFilters>(() => ({
    todo,
    status,
    keyword: keyword || undefined,
    expiring_days: expiringDays,
    department: department || undefined,
    include_history: includeHistory,
  }), [todo, status, keyword, expiringDays, department, includeHistory])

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
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载台账失败')
      } finally {
        if (!cancelled && seq === seqRef.current) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, page, pageSize, refreshSeq, refreshKey])

  // 环节导轨的数字；部门筛选会改变统计范围
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchLaborContractStats(department || undefined)
        if (!cancelled) setStats(r.data)
      } catch {
        if (!cancelled) setStats(null) // 统计失败不影响列表
      }
    })()
    return () => { cancelled = true }
  }, [department, statsSeq, refreshKey])

  const applyKeyword = (value: string) => {
    setKeyword(value.trim())
    setPage(1)
  }
  const { run: debouncedKeyword } = useDebouncedCallback(applyKeyword, 300)

  /** 选导轨上的环节只换环节：到期窗口照旧叠加（「到期 N 天内 × 某个环节」是常见的看法）；
   *  选「全部合同」把环节 / 状态 / 到期三个视图筛选一起清掉，回到整本台账 */
  const pickTodo = (key: ContractTodoKey | undefined) => {
    setTodo(key)
    if (key === undefined) {
      setStatus(undefined)
      setExpiringDays(undefined)
    }
    setPage(1)
  }

  // 状态、到期与环节按需叠加（后端取交集），不再选一个就清掉另一个
  const pickStatus = (value: string) => {
    setStatus(value === STATUS_ALL ? undefined : value)
    setPage(1)
  }

  const pickExpiring = (value: number) => {
    setExpiringDays(value === EXPIRING_ALL ? undefined : value)
    setPage(1)
  }

  const refreshAll = () => {
    setRefreshSeq((n) => n + 1)
    setStatsSeq((n) => n + 1)
    onChanged?.()
  }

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
          onOpen={() => setDetailId(r.id)}
        />
      ),
    },
    { title: '合同', key: 'contract', width: 330, render: (_, r) => <ContractCell contract={r} /> },
    {
      title: '状态', key: 'status', width: 104,
      render: (_, r) => (
        <Tooltip title={r.terminated_reason || r.remark || undefined}>
          <span>
            <ContractStatusTag status={r.status} label={r.status_label} />
          </span>
        </Tooltip>
      ),
    },
    { title: '归档', key: 'archive', width: 84, render: (_, r) => <ArchiveStatusTag status={r.archive_status} /> },
    {
      title: '下一步', key: 'next', width: 150, fixed: 'right',
      render: (_, r) => {
        const action = rowNextAction(r)
        return action ? (
          <Tooltip title={action.hint}>
            <Button type="link" size="small" className={styles.rowAction} onClick={() => setDetailId(r.id)}>
              {action.label}
            </Button>
          </Tooltip>
        ) : (
          <span className={styles.cellMuted}>{rowIdleText(r)}</span>
        )
      },
    },
  ]

  // 「都处理完了」只在没有叠加别的筛选时才成立，否则只是这个条件下没搜到
  const narrowed = !!(keyword || department)
  const stacked = !!(status || expiringDays)
  const emptyText = todo && status
    ? '所选环节和状态没有同时满足的合同：换一个状态，或点「全部合同」。'
    : todo === 'attention' && !narrowed && !stacked
      ? '目前没有需要处理的合同：部门意见都已登记，续签的合同都已盖章、领取并归档。'
      : todo || stacked || narrowed
        ? '这个筛选下没有合同。'
        : '没有未完结的合同。历史合同勾选「含已终止 / 已续签取代」查看；新合同可用「Excel导入」或「录入合同」登记。'

  return (
    <div className="flex flex-col gap-4">
      <ContractStageRail
        stats={stats}
        value={todo}
        narrowed={!!status || expiringDays !== undefined}
        onChange={pickTodo}
      />

      <div className={styles.toolbar}>
        <Select
          prefix="状态"
          style={{ width: 176 }}
          value={status ?? STATUS_ALL}
          onChange={pickStatus}
          options={STATUS_FILTERS}
          aria-label="按状态筛选"
        />
        <Select
          prefix="到期"
          style={{ width: 150 }}
          value={expiringDays ?? EXPIRING_ALL}
          onChange={pickExpiring}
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
        <Checkbox
          checked={includeHistory}
          onChange={(e) => { setIncludeHistory(e.target.checked); setPage(1) }}
        >
          含已终止 / 已续签取代
        </Checkbox>
      </div>

      {!canManage && !canApprove && (
        <p className={`${styles.toolbarNote} m-0 -mt-2`}>
          您只有查看权限；登记部门意见、续签、盖章、领取等操作需要相应权限。
        </p>
      )}

      <div className={styles.table}>
        <Table<LaborContract>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          dataSource={rows}
          // 整行可点开合同详情：编辑、办理都在详情里，不要求先发现「姓名能点」
          onRow={(r) => ({ onClick: () => setDetailId(r.id), style: { cursor: 'pointer' } })}
          scroll={{ x: 940 }}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} /> }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 份合同`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
        />
      </div>

      <ContractDetailDrawer
        contractId={detailId}
        canManage={canManage}
        canApprove={canApprove}
        onClose={() => setDetailId(null)}
        onChanged={refreshAll}
      />

      <LedgerImportModal
        open={importOpen}
        ledger="contract"
        label="劳动合同"
        onClose={() => setImportOpen(false)}
        onSuccess={() => { setImportOpen(false); refreshAll() }}
      />

      <ContractFormModal
        open={formOpen}
        mode="create"
        onClose={() => setFormOpen(false)}
        onSaved={() => { setFormOpen(false); refreshAll() }}
      />
    </div>
  )
}
