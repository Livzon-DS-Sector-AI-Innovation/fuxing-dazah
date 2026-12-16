'use client'

// 员工名册的表格卡片：工具栏 / 已启用筛选 / 数据表 / 分页行。
// 卡片占满页面剩余高度，表头和工具栏固定，只有数据行在卡片内滚动。
// 列定义在 employee/columns；快速查看 / 异动记录 / 通知转正三个弹层挂在这里。

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import { Empty, Pagination, Table } from 'antd'
import type { Employee } from '@/types/hr'
import { usePermission } from '@/hooks/usePermission'
import { useFillHeight } from '@/hooks/hr'
import { afterNavigationTransition, navigateWithTransition, settleNavigation } from '@/components/hr/shared/transitionNavigate'
import tableStyles from './lifecycleTable.module.css'
import { applyColumnVisibility, buildEmployeeColumns } from './employee/columns'
import EmployeeQuickViewDrawer from './employee/EmployeeQuickViewDrawer'
import ProbationReviewModal from './employee/ProbationReviewModal'
import TransferRecordDrawer from './employee/TransferRecordDrawer'
import styles from './employee/employee.module.css'

// 未传列设置时的空集（模块级常量，引用稳定，不触发 useMemo 重算）
const EMPTY_HIDDEN: ReadonlySet<string> = new Set()
// 弹性列（未设 width 的列，如部门/职务）的最小宽度
const FLEX_COL_MIN = 96
// 视口太矮时不再让表格内部滚动，留一个最小数据区高度、整页滚动
const MIN_BODY_HEIGHT = 140
const PAGE_SIZE_OPTIONS = [20, 50, 100]

interface EmployeeTableProps {
  employees: Employee[]
  total: number
  page: number
  pageSize: number
  onPageChange: (page: number, pageSize: number) => void
  onEdit: (employee: Employee) => void
  loading?: boolean
  /** 多维表格同步模式：档案在飞书维护，隐藏会改写档案的编辑/异动入口 */
  syncMode?: boolean
  /** 用户在「列设置」里隐藏的列（key 集合）；默认常用列，见 employee/ColumnSettings */
  hiddenColumns?: ReadonlySet<string>
  /** 工具栏（部门 / 关键词 / 状态 / 筛选 / 列设置 / 刷新），筛选状态在页面容器里 */
  toolbar?: ReactNode
  /** 已启用的筛选标签行 */
  chips?: ReactNode
}

export default function EmployeeTable({
  employees,
  total,
  page,
  pageSize,
  onPageChange,
  onEdit,
  loading = false,
  syncMode = false,
  hiddenColumns,
  toolbar,
  chips,
}: EmployeeTableProps) {
  const { hasPermission } = usePermission()
  const router = useRouter()
  // 员工档案基础信息不开放给培训管理员等无档案编辑权限的角色
  const canEditProfile = hasPermission('hr:profile:update')
  const canTransfer = hasPermission('hr:profile:transfer')

  const [detailOpen, setDetailOpen] = useState(false)
  const [detailEmp, setDetailEmp] = useState<Employee | null>(null)
  const [probationOpen, setProbationOpen] = useState(false)
  const [probationEmp, setProbationEmp] = useState<Employee | null>(null)
  const [transferOpen, setTransferOpen] = useState(false)
  const [transferEmp, setTransferEmp] = useState<Employee | null>(null)

  // 从完整档案页带着交叉淡入返回时：名册首屏加载完才定格新画面，过渡结束后把焦点交还给名册
  useEffect(() => {
    if (loading) return
    if (settleNavigation()) {
      void afterNavigationTransition().then(() => cardRef.current?.focus({ preventScroll: true }))
    }
  }, [loading])

  const allColumns = useMemo(() => buildEmployeeColumns({
    onDetail: (emp) => { setDetailEmp(emp); setDetailOpen(true) },
    onOpenProfile: (emp) => navigateWithTransition(() => router.push(`/hr/profile/${emp.id}`)),
    onProbation: (emp) => { setProbationEmp(emp); setProbationOpen(true) },
    onEdit,
    onTransfer: (emp) => { setTransferEmp(emp); setTransferOpen(true) },
    canEditProfile,
    canTransfer,
    syncMode,
  }), [onEdit, canEditProfile, canTransfer, syncMode, router])
  const columns = useMemo(
    () => applyColumnVisibility(allColumns, hiddenColumns ?? EMPTY_HIDDEN),
    [allColumns, hiddenColumns],
  )
  // 横向宽度 = 固定列宽之和 + 弹性列按最小宽度计：
  // 容器更宽时弹性列自动拉伸填满（常用列视图不出横向滚动条），列多放不下时才横向滚动
  const scrollX = useMemo(
    () => columns.reduce((sum, col) => sum + (typeof col.width === 'number' ? col.width : FLEX_COL_MIN), 0),
    [columns],
  )

  // 数据区可用高度：量到的容器高度扣掉表头；量到之前（0）先按自然高度渲染
  const { ref: bodyRef, height: bodyHeight } = useFillHeight<HTMLDivElement>('thead')
  const scrollY = bodyHeight >= MIN_BODY_HEIGHT ? bodyHeight : undefined
  // 跳转过渡结束后承接焦点用（见上方 settleNavigation 处）
  const cardRef = useRef<HTMLDivElement>(null)

  return (
    <div ref={cardRef} className={styles.tableCard} tabIndex={-1}>
      {toolbar && (
        <div className={styles.tableCardBar}>
          {toolbar}
        </div>
      )}
      {chips}

      <div ref={bodyRef} className={styles.tableCardBody}>
        <Table
          className={tableStyles.tableLg}
          columns={columns}
          dataSource={employees}
          rowKey="id"
          loading={loading}
          tableLayout="fixed"
          pagination={false}
          scroll={{ x: scrollX, y: scrollY }}
          // 加载中不显示「没有符合条件的人员」：数据还没回来，别让人误读成筛选无结果
          locale={{ emptyText: loading ? ' ' : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有符合条件的人员" /> }}
        />
      </div>

      <div className={styles.tableCardFoot}>
        <span>{loading ? '加载中' : `共 ${total} 人`}</span>
        <Pagination
          size="small"
          current={page}
          pageSize={pageSize}
          total={total}
          pageSizeOptions={PAGE_SIZE_OPTIONS}
          showSizeChanger
          onChange={onPageChange}
        />
      </div>

      <EmployeeQuickViewDrawer employee={detailEmp} open={detailOpen} onClose={() => setDetailOpen(false)} />
      <TransferRecordDrawer open={transferOpen} employee={transferEmp} onClose={() => setTransferOpen(false)} />
      <ProbationReviewModal open={probationOpen} employee={probationEmp} onClose={() => setProbationOpen(false)} />
    </div>
  )
}
