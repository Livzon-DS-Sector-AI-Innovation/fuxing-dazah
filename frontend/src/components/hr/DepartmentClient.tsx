'use client'

import { useState, useCallback, useEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import {
  App, Button, Input, Modal, Popconfirm, Table, Tag, Tooltip,
} from 'antd'
import type { TableColumnsType } from 'antd'
import {
  DeleteOutlined, EditOutlined, FilterOutlined, InboxOutlined, PlusOutlined,
  RightOutlined, SearchOutlined,
} from '@ant-design/icons'
import clsx from 'clsx'
import { Department, Employee, type ManagerAccountStatus } from '@/types/hr'
import { fetchDepartmentsAction, fetchEmployeesAction, deleteDepartment } from '@/actions/hr'
import { CLASSIFICATION_CHIP_PALETTE, EMPLOYEE_STATUS_TAG_COLORS } from '@/lib/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from './shared/PageGuideButton'
import DepartmentForm from './DepartmentForm'
import EmployeeAvatar from './employee/EmployeeAvatar'
import styles from './department.module.css'

/** 账号未就绪的三种原因：标签文案 + 给 HR 的处理说明 */
const MANAGER_ISSUE_META: Record<
  Exclude<ManagerAccountStatus, 'ok'>,
  { tone: 'warning' | 'risk'; text: string; tip: string }
> = {
  no_account: {
    tone: 'warning',
    text: '未登录过系统',
    tip: '系统按姓名匹配他的登录账号来发提醒和审批。此人还没登录过本系统，收不到；请他用飞书扫码登录一次。',
  },
  ambiguous: {
    tone: 'risk',
    text: '同名多账号',
    tip: '系统里有多个同名账号，无法确定发给谁，提醒和审批都不会发。请改为其他人，或联系管理员处理同名账号。',
  },
  left: {
    tone: 'risk',
    text: '已离职',
    tip: '此人已不在职，提醒和审批仍会继续发给他。请更换。',
  },
}

const MONOGRAM_TONES = CLASSIFICATION_CHIP_PALETTE.slice(0, 5)

function hashOf(text: string): number {
  let hash = 0
  for (let i = 0; i < text.length; i += 1) hash = (hash * 31 + text.charCodeAt(i)) >>> 0
  return hash
}

/** 负责人 / 分管领导单元格：姓名 + 未就绪原因标签（就绪的不加标记，避免满屏标签） */
function ManagerCell({ name, status }: { name?: string | null; status?: ManagerAccountStatus | '' | null }) {
  if (!name) return <span className={styles.unset}>未指定</span>
  const issue = status && status !== 'ok' ? MANAGER_ISSUE_META[status] : undefined
  return (
    <span className={styles.manager}>
      <span className={styles.managerName}>{name}</span>
      {issue && (
        <Tooltip title={issue.tip}>
          <span
            className={clsx(styles.issueTag, issue.tone === 'warning' ? styles.issueWarning : styles.issueRisk)}
            tabIndex={0}
            aria-label={`${issue.text}：${issue.tip}`}
          >
            {issue.text}
          </span>
        </Tooltip>
      )}
    </span>
  )
}

/** 部门标识：首两字徽记 + 部门名 + 与名称不同的编码 */
function DepartmentIdentity({ department }: { department: Department }) {
  const name = department.name?.trim() ?? ''
  const monogram = Array.from(name).slice(0, 2).join('') || '—'
  const tone = MONOGRAM_TONES[hashOf(name) % MONOGRAM_TONES.length]
  const showCode = Boolean(department.code) && department.code !== department.name
  return (
    <span className={styles.identity}>
      <span
        className={styles.monogram}
        style={{ backgroundColor: tone.bg, color: tone.text }}
        aria-hidden="true"
      >
        {monogram}
      </span>
      <span className={styles.identityText}>
        <span className={styles.departmentName}>{name || '—'}</span>
        {showCode && <span className={styles.departmentCode}>编码 {department.code}</span>}
      </span>
    </span>
  )
}

function EmptyState({ icon, title, description, action }: {
  icon: ReactNode
  title: string
  description: string
  action?: ReactNode
}) {
  return (
    <div className={styles.emptyState}>
      <span className={styles.emptyIcon} aria-hidden="true">{icon}</span>
      <p className={styles.emptyTitle}>{title}</p>
      <p className={styles.emptyDescription}>{description}</p>
      {action && <div className={styles.emptyAction}>{action}</div>}
    </div>
  )
}

/** 部门负责人需要处理：没填，或账号未就绪（分管领导不发提醒，不进这个筛选） */
function needsManagerAttention(d: Department): boolean {
  return !d.department_manager_name || d.manager_account_status !== 'ok'
}

function displayValue(value?: string | number | null): string {
  return value === undefined || value === null || value === '' ? '—' : String(value)
}

interface DepartmentClientProps {
  initialDepartments: Department[]
  initialTotal: number
  fetchAction?: typeof fetchDepartmentsAction
}

export default function DepartmentClient({
  initialDepartments,
  initialTotal,
  fetchAction }: DepartmentClientProps) {
  const { message } = App.useApp()
  const [departments, setDepartments] = useState<Department[]>(initialDepartments)
  const [total, setTotal] = useState(initialTotal)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [formOpen, setFormOpen] = useState(false)
  const [editingDepartment, setEditingDepartment] = useState<Department | null>(null)
  /** 初始数据为空时先转圈，避免把「还没有部门」闪给正在等待首屏请求的人 */
  const [loading, setLoading] = useState(initialDepartments.length === 0)
  const [loadFailed, setLoadFailed] = useState(false)
  const [searchKeyword, setSearchKeyword] = useState('')
  // 输入框即时回显值；防抖后才写入 searchKeyword 触发查询（此前每敲一个字发一次请求）
  const [keywordInput, setKeywordInput] = useState('')
  const loadSeq = useRef(0)
  const router = useRouter()

  const { run: debouncedSetKeyword, cancel: cancelKeywordDebounce } = useDebouncedCallback((val: string) => {
    setPage(1)
    setSearchKeyword(val)
  }, 300)

  const commitKeyword = (val: string) => {
    cancelKeywordDebounce()
    setPage(1)
    setSearchKeyword(val.trim())
  }

  const clearSearch = () => {
    cancelKeywordDebounce()
    setKeywordInput('')
    setPage(1)
    setSearchKeyword('')
  }

  // 展开行：部门员工列表
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(new Set())
  const [employeesByDept, setEmployeesByDept] = useState<Record<string, Employee[]>>({})
  const [loadingEmployees, setLoadingEmployees] = useState<Set<string>>(new Set())
  const [detailEmployee, setDetailEmployee] = useState<Employee | null>(null)
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<string | null>(null)

  const doFetch = fetchAction || fetchDepartmentsAction

  /** 拉当前页；请求序号守卫：慢响应回来时若已有更新的查询，返回 null 让调用方丢弃 */
  const fetchPage = useCallback(async () => {
    const seq = ++loadSeq.current
    const res = await doFetch({
      keyword: searchKeyword || undefined,
      page,
      page_size: pageSize })
    return seq === loadSeq.current ? res : null
  }, [searchKeyword, page, pageSize, doFetch])

  // 事件驱动的刷新（新增 / 编辑 / 删除后）：可以直接进 loading
  const loadData = useCallback(async () => {
    setLoading(true)
    setLoadFailed(false)
    try {
      const res = await fetchPage()
      if (!res) return
      setDepartments(res.data)
      setTotal(res.meta?.total || 0)
    } catch (err) {
      setLoadFailed(true)
      message.error(err instanceof Error ? err.message : '加载数据失败')
    } finally {
      setLoading(false)
    }
  }, [fetchPage, message])

  const handlePageChange = (newPage: number, newPageSize: number) => {
    setPage(newPage)
    setPageSize(newPageSize)
  }

  const handleEdit = (department: Department) => {
    setEditingDepartment(department)
    setFormOpen(true)
  }

  const handleAdd = () => {
    setEditingDepartment(null)
    setFormOpen(true)
  }

  const handleFormSuccess = () => {
    loadData()
  }

  const handleDelete = async (id: string) => {
    const r = await deleteDepartment(id)
    if (!r.ok) {
      message.error(r.error)
      return
    }
    message.success('删除成功')
    loadData()
  }

  // 加载部门下的员工
  const loadEmployeesForDept = async (deptName: string) => {
    if (employeesByDept[deptName]) return // 已加载过

    setLoadingEmployees((prev) => new Set(prev).add(deptName))
    try {
      // 分页加载该部门全部员工
      let allEmployees: Employee[] = []
      let page = 1
      const pageSize = 200
      while (true) {
        const res = await fetchEmployeesAction({ department: deptName, page, page_size: pageSize })
        const data = res.data || []
        allEmployees = allEmployees.concat(data)
        if (data.length < pageSize) break
        page++
      }
      setEmployeesByDept((prev) => ({ ...prev, [deptName]: allEmployees }))
    } catch {
      message.error(`加载 ${deptName} 人员失败`)
    } finally {
      setLoadingEmployees((prev) => {
        const next = new Set(prev)
        next.delete(deptName)
        return next
      })
    }
  }

  const handleExpand = (expanded: boolean, record: Department) => {
    const next = new Set(expandedKeys)
    if (expanded) {
      next.add(record.id)
      loadEmployeesForDept(record.name)
    } else {
      next.delete(record.id)
    }
    setExpandedKeys(next)
  }

  // 筛选 / 翻页变化时重新加载：请求写在 effect 内部，setState 都在 await 之后
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const res = await fetchPage()
        if (!cancelled && res) {
          setLoadFailed(false)
          setDepartments(res.data)
          setTotal(res.meta?.total || 0)
        }
      } catch (err) {
        if (!cancelled) {
          setLoadFailed(true)
          message.error(err instanceof Error ? err.message : '加载数据失败')
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetchPage])

  // 「只看负责人需要处理的」：在当前页数据里筛选（部门总量不大，翻页时逐页看）
  const [onlyAttention, setOnlyAttention] = useState(false)
  const managerReady = departments.filter((d) => d.department_manager_name && d.manager_account_status === 'ok').length
  const managerUnset = departments.filter((d) => !d.department_manager_name).length
  const managerUnready = departments.length - managerReady - managerUnset
  const attentionRows = departments.filter(needsManagerAttention)
  const shownRows = onlyAttention ? attentionRows : departments

  const handleToggleAttention = () => {
    const next = !onlyAttention
    setOnlyAttention(next)
    if (next) setPage(1)
  }

  let emptyState: ReactNode
  if (departments.length === 0 && loadFailed) {
    emptyState = (
      <EmptyState
        icon={<InboxOutlined />}
        title="部门列表加载失败"
        description="网络或服务暂时不可用，请稍后重试。"
        action={<Button onClick={() => { void loadData() }}>重新加载</Button>}
      />
    )
  } else if (departments.length === 0 && total > 0) {
    emptyState = (
      <EmptyState
        icon={<InboxOutlined />}
        title="本页没有部门"
        description="这一页的部门可能已被删除，回到第一页继续查看。"
        action={(
          <Button onClick={() => { if (page > 1) setPage(1); else void loadData() }}>
            {page > 1 ? '回到第一页' : '重新加载'}
          </Button>
        )}
      />
    )
  } else if (departments.length === 0 && searchKeyword) {
    emptyState = (
      <EmptyState
        icon={<SearchOutlined />}
        title="没有找到匹配的部门"
        description={`没有名称或编码包含“${searchKeyword}”的部门，换个关键词试试。`}
        action={<Button onClick={clearSearch}>清空搜索</Button>}
      />
    )
  } else if (departments.length === 0) {
    emptyState = (
      <EmptyState
        icon={<InboxOutlined />}
        title="还没有部门"
        description="新增第一个部门，开始搭建组织架构。"
        action={<Button icon={<PlusOutlined />} onClick={handleAdd}>新增部门</Button>}
      />
    )
  } else if (onlyAttention && shownRows.length === 0) {
    emptyState = (
      <EmptyState
        icon={<FilterOutlined />}
        title="本页没有需要处理的负责人"
        description="当前页的部门负责人都已就绪，或暂未被筛选条件命中。"
        action={<Button onClick={() => setOnlyAttention(false)}>查看本页全部部门</Button>}
      />
    )
  } else {
    emptyState = null
  }

  const employeeColumns: TableColumnsType<Employee> = [
    { title: '工号', dataIndex: 'employee_number', width: 110 },
    { title: '姓名', dataIndex: 'name', width: 100,
      render: (name: string, record: Employee) => (
        <button type="button" className={styles.memberName} onClick={() => setDetailEmployee(record)}>
          {name}
        </button>
      ) },
    { title: '职位', dataIndex: 'position', width: 140, ellipsis: true },
    { title: '职级', dataIndex: 'level', width: 80 },
    { title: '岗位类别', dataIndex: 'job_category', width: 80 },
    { title: '状态', dataIndex: 'status', width: 80,
      render: (s: string) => (
        <Tag color={EMPLOYEE_STATUS_TAG_COLORS[s] || 'default'} className={styles.statusTag}>{s}</Tag>
      ) },
    { title: '入职日期', dataIndex: 'hire_date', width: 110 },
    { title: '手机', dataIndex: 'phone', width: 120, ellipsis: true },
    { title: '员工性质', dataIndex: 'status_category', width: 90 },
  ]

  const columns: TableColumnsType<Department> = [
    {
      title: '部门',
      key: 'department',
      width: 260,
      rowScope: 'row',
      render: (_, record) => <DepartmentIdentity department={record} />,
    },
    {
      title: '人数',
      dataIndex: 'employee_count',
      key: 'employee_count',
      width: 96,
      render: (count: number | undefined, record: Department) => (
        <button
          type="button"
          className={styles.headcount}
          onClick={() => router.push(`/hr/profile?department=${encodeURIComponent(record.name)}`)}
          aria-label={`查看 ${record.name} 的员工，共 ${count || 0} 人`}
        >
          <span className={styles.headcountNumber}>{count || 0}</span>
          <span className={styles.headcountUnit}>人</span>
        </button>
      ),
    },
    {
      title: '部门负责人',
      dataIndex: 'department_manager_name',
      key: 'department_manager_name',
      width: 190,
      render: (v: string | null, record: Department) => (
        <ManagerCell name={v} status={record.manager_account_status} />
      ),
    },
    {
      title: '分管领导',
      dataIndex: 'supervising_leader_name',
      key: 'supervising_leader_name',
      width: 190,
      render: (v: string | null, record: Department) => (
        <ManagerCell name={v} status={record.leader_account_status} />
      ),
    },
    {
      title: '描述',
      dataIndex: 'description',
      key: 'description',
      ellipsis: true,
      render: (description?: string) => (
        description
          ? <span className={styles.description}>{description}</span>
          : <span className={styles.dash}>—</span>
      ),
    },
    {
      title: '操作',
      key: 'action',
      width: 96,
      align: 'right',
      render: (_: unknown, record: Department) => (
        <span className={styles.rowActions}>
          <Tooltip title="编辑部门">
            <Button
              type="text"
              size="small"
              icon={<EditOutlined />}
              aria-label={`编辑部门 ${record.name}`}
              onClick={() => handleEdit(record)}
              className={styles.rowAction}
            />
          </Tooltip>
          <Popconfirm
            title="确认删除部门"
            // 有员工的部门删除后在确认里写明人数，避免误以为人员会随之处理
            description={record.employee_count
              ? `「${record.name}」下现有 ${record.employee_count} 名员工，删除部门不会改动这些人员的档案。确定删除？`
              : `确定要删除部门 ${record.name} 吗？`}
            onConfirm={() => handleDelete(record.id)}
            onOpenChange={(open) => setConfirmingDeleteId(open ? record.id : null)}
            okText="确定"
            cancelText="取消"
            okButtonProps={{ danger: true }}
          >
            <Tooltip title="删除部门" open={confirmingDeleteId === record.id ? false : undefined}>
              <Button
                type="text"
                size="small"
                danger
                icon={<DeleteOutlined />}
                aria-label={`删除部门 ${record.name}`}
                className={clsx(styles.rowAction, styles.rowActionDanger)}
              />
            </Tooltip>
          </Popconfirm>
        </span>
      ),
    },
  ]

  const birth = detailEmployee
    ? [detailEmployee.birth_year, detailEmployee.birth_month, detailEmployee.birth_day]
        .filter((part) => part !== undefined && part !== null)
        .join('/')
    : ''
  const detailFacts = detailEmployee ? [
    { label: '工号', value: displayValue(detailEmployee.employee_number) },
    { label: '部门', value: displayValue(detailEmployee.department) },
    { label: '职务', value: displayValue(detailEmployee.duty) },
    { label: '岗位', value: displayValue(detailEmployee.position) },
    { label: '职级', value: displayValue(detailEmployee.level) },
    { label: '岗位类别', value: displayValue(detailEmployee.job_category) },
    { label: '员工性质', value: displayValue(detailEmployee.status_category) },
    { label: '状态', value: displayValue(detailEmployee.status) },
    { label: '入职日期', value: displayValue(detailEmployee.hire_date) },
    { label: '手机', value: displayValue(detailEmployee.phone) },
    { label: '域账号', value: displayValue(detailEmployee.domain_account) },
    { label: '出生年月', value: birth || '—' },
    { label: '性别', value: displayValue(detailEmployee.gender) },
    { label: '学历', value: displayValue(detailEmployee.education) },
    { label: '毕业院校', value: displayValue(detailEmployee.school) },
    { label: '专业', value: displayValue(detailEmployee.major) },
    { label: '报表用职级', value: displayValue(detailEmployee.report_grade) },
  ] : []

  return (
    <div className={styles.page}>
      <PageHeading
        title="部门管理"
        actions={(
          // 页面动作在前、「使用手册」在最右（与通知记录、质量标准页同一版式）
          <div className="flex items-center gap-2">
            <Button type="primary" icon={<PlusOutlined />} onClick={handleAdd}>新增部门</Button>
            <PageGuideButton />
          </div>
        )}
      />

      <section className={styles.sheet} aria-label="部门列表">
        <div className={styles.toolbar}>
          <div className={styles.toolbarMain}>
            <div className={styles.searchBox}>
              <Input
                aria-label="搜索部门名称或编码"
                placeholder="搜索部门名称或编码"
                value={keywordInput}
                onChange={(e) => { setKeywordInput(e.target.value); debouncedSetKeyword(e.target.value.trim()) }}
                onPressEnter={(e) => commitKeyword((e.target as HTMLInputElement).value)}
                prefix={<SearchOutlined aria-hidden="true" />}
                allowClear
              />
            </div>
            <Tooltip title="未指定负责人，或负责人登录账号未就绪；只筛选当前页">
              <button
                type="button"
                className={clsx(styles.filterChip, onlyAttention && styles.filterChipOn)}
                aria-pressed={onlyAttention}
                onClick={handleToggleAttention}
              >
                <FilterOutlined aria-hidden="true" />
                <span>只看负责人待处理</span>
                <span className={styles.filterCount}>{attentionRows.length}</span>
              </button>
            </Tooltip>
          </div>

          {departments.length > 0 && (
            <div className={styles.readiness}>
              <span className={styles.readinessLabel}>本页负责人</span>
              <span className={styles.readinessItem}>
                <span className={clsx(styles.dot, styles.dotReady)} aria-hidden="true" />
                已就绪 <strong>{managerReady}</strong>
              </span>
              <span className={styles.readinessItem}>
                <span className={clsx(styles.dot, styles.dotUnset)} aria-hidden="true" />
                未指定 <strong>{managerUnset}</strong>
              </span>
              <span className={styles.readinessItem}>
                <span className={clsx(styles.dot, styles.dotUnready)} aria-hidden="true" />
                账号未就绪 <strong>{managerUnready}</strong>
              </span>
            </div>
          )}
        </div>

        <Table<Department>
          className={styles.table}
          columns={columns}
          dataSource={shownRows}
          rowKey="id"
          loading={loading}
          scroll={{ x: 980 }}
          locale={{
            emptyText: loading
              ? <span className={styles.tableLoadingSpace} aria-hidden="true" />
              : emptyState,
          }}
          expandable={{
            expandedRowKeys: Array.from(expandedKeys),
            onExpand: handleExpand,
            columnWidth: 44,
            expandIcon: ({ expanded, onExpand, record }) => (
              <button
                type="button"
                className={clsx(styles.expandButton, expanded && styles.expandButtonOpen)}
                aria-label={`${expanded ? '收起' : '展开'} ${record.name} 的成员`}
                aria-expanded={expanded}
                onClick={(event) => {
                  event.stopPropagation()
                  onExpand(record, event)
                }}
              >
                <RightOutlined aria-hidden="true" />
              </button>
            ),
            expandedRowRender: (record: Department) => {
              const employees = employeesByDept[record.name]
              const isLoading = loadingEmployees.has(record.name)
              const count = employees ? employees.length : record.employee_count || 0
              return (
                <div className={styles.members}>
                  <div className={styles.membersHead}>
                    <span className={styles.membersTitle}>{record.name}的成员</span>
                    <span className={styles.membersCount}>{count} 人</span>
                  </div>
                  <Table<Employee>
                    className={styles.memberTable}
                    columns={employeeColumns}
                    dataSource={employees || []}
                    rowKey="id"
                    loading={isLoading}
                    size="small"
                    pagination={false}
                    scroll={{ x: 920 }}
                    locale={{
                      emptyText: (
                        <span className={styles.memberEmpty}>
                          {isLoading ? '' : '该部门暂无员工'}
                        </span>
                      ),
                    }}
                  />
                </div>
              )
            },
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            // 筛选只作用于当前页数据，分页总数仍是全部部门
            showTotal: (t) => (onlyAttention ? `共 ${t} 条（筛选仅作用于当前页）` : `共 ${t} 条`),
            onChange: handlePageChange,
          }}
        />
      </section>

      <DepartmentForm
        open={formOpen}
        department={editingDepartment}
        onClose={() => setFormOpen(false)}
        onSuccess={handleFormSuccess}
      />

      <Modal title="员工资料" open={!!detailEmployee}
        onCancel={() => setDetailEmployee(null)} footer={null} width={720} destroyOnHidden>
        {detailEmployee && (
          <div>
            <div className={styles.profileHead}>
              <EmployeeAvatar name={detailEmployee.name} avatarUrl={detailEmployee.avatar_url} size={52} />
              <div className={styles.profileText}>
                <h2 className={styles.profileName}>{detailEmployee.name || '—'}</h2>
                <p className={styles.profileMeta}>
                  {[detailEmployee.department, detailEmployee.position].filter(Boolean).join(' · ') || '—'}
                </p>
              </div>
            </div>
            <dl className={styles.facts}>
              {detailFacts.map((fact) => (
                <div key={fact.label} className={styles.fact}>
                  <dt>{fact.label}</dt>
                  <dd>{fact.value}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}
      </Modal>
    </div>
  )
}
