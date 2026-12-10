'use client'

// 员工档案名册的列定义（40+ 列与飞书「员工信息表」源表保持一致）。
// 纯数据化：行内操作的回调与权限由 EmployeeTable 注入。
// 列宽口径：默认「常用列」在 1366 宽（侧栏展开）下不出横向滚动条——
// 固定列按内容所需收紧，「部门」「职务」两列不设宽度、随容器伸缩（见 EmployeeTable 的 scroll.x 计算）。

import type { TableColumnsType } from 'antd'
import { Button, Tag, Tooltip } from 'antd'
import { AuditOutlined, EditOutlined, EyeOutlined, SwapOutlined } from '@ant-design/icons'
import Link from 'next/link'
import type { Employee } from '@/types/hr'
import { EMPLOYEE_STATUS_TAG_COLORS } from '@/lib/hr'
import { isPlainClick } from '@/components/hr/shared/transitionNavigate'
import EmployeeAvatar from './EmployeeAvatar'
import styles from './employee.module.css'

/** 操作列与行内入口依赖的回调/权限，由 EmployeeTable 注入 */
export interface EmployeeColumnHandlers {
  /** 打开快速查看抽屉 */
  onDetail: (employee: Employee) => void
  /** 打开完整档案（站内跳转，带交叉淡入） */
  onOpenProfile: (employee: Employee) => void
  /** 推送「请发起转正申请」通知（仅试用期员工显示） */
  onProbation: (employee: Employee) => void
  onEdit: (employee: Employee) => void
  onTransfer: (employee: Employee) => void
  canEditProfile: boolean
  canTransfer: boolean
  /** 多维表格同步模式：隐藏会改写档案的编辑/异动入口 */
  syncMode: boolean
}

const text = (value: unknown) => (value == null || value === '' ? '-' : String(value))

// 行内图标按钮 28px + 间距 4px（见 employee.module.css 的 .rowActions）
const ROW_ACTION_SIZE = 28
const ROW_ACTION_GAP = 4

// 「状态」为系统按离职日期/员工性质派生，源表本身无此列。
export function buildEmployeeColumns(h: EmployeeColumnHandlers): TableColumnsType<Employee> {
  const { onDetail, onOpenProfile, onProbation, onEdit, onTransfer, canEditProfile, canTransfer, syncMode } = h

  // 操作列最大可见按钮数（与下方 render 的显示条件一一对应）：
  // 详情恒显；转正通知跟随档案编辑权限（同步模式下也保留）；编辑/异动仅在非同步模式
  const actionCount =
    1 + (canEditProfile ? 1 : 0) + (canEditProfile && !syncMode ? 1 : 0) + (canTransfer && !syncMode ? 1 : 0)

  return [
    {
      title: '工号',
      dataIndex: 'employee_number',
      key: 'employee_number',
      width: 112,
      ellipsis: true,
      fixed: 'left' },
    {
      title: '姓名',
      dataIndex: 'name',
      key: 'name',
      width: 112,
      fixed: 'left',
      // 姓名直达完整档案（证件 / 安全考试 / 转正历史）；长名字被截断时在悬浮提示里能看到全名
      render: (name: string, record: Employee) => (
        <Tooltip title={`${name}：查看完整档案`}>
          <Link
            href={`/hr/profile/${record.id}`}
            className={styles.person}
            onClick={(e) => {
              // 普通点击走带过渡的站内跳转；修饰键点击保持「新标签页打开」
              if (!isPlainClick(e)) return
              e.preventDefault()
              onOpenProfile(record)
            }}
          >
            <EmployeeAvatar name={name} avatarUrl={record.avatar_url} />
            <span className={styles.personName}>{name}</span>
          </Link>
        </Tooltip>
      ) },
    {
      title: '部门',
      dataIndex: 'department',
      key: 'department',
      // 弹性列：不设宽度，吃掉剩余空间
      ellipsis: true },
    {
      title: '岗位',
      dataIndex: 'position',
      key: 'position',
      width: 100,
      ellipsis: true },
    {
      title: '职务',
      dataIndex: 'duty',
      key: 'duty',
      // 弹性列：不设宽度，吃掉剩余空间
      ellipsis: true },
    {
      title: '职级',
      dataIndex: 'level',
      key: 'level',
      // 72：容纳「实习生」这类取值，避免折成两行
      width: 72,
      ellipsis: true },
    {
      title: '岗位职级',
      dataIndex: 'report_grade',
      key: 'report_grade',
      width: 110,
      ellipsis: true },
    {
      title: '员工性质',
      dataIndex: 'status_category',
      key: 'status_category',
      width: 84,
      ellipsis: true },
    {
      title: '职能分类',
      dataIndex: 'job_category',
      key: 'job_category',
      width: 100,
      ellipsis: true },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      // 148：放得下「试用期」标签 +「已超 128 天」（最宽的写法），三位数天数也不会被截断
      width: 148,
      ellipsis: true,
      render: (status: string, record: Employee) => {
        const daysLeft = record.computed_probation_days_left
        if (status === '试用期' && daysLeft != null) {
          return (
            <span className={styles.statusCell}>
              <Tag color={EMPLOYEE_STATUS_TAG_COLORS[status]}>试用期</Tag>
              <span className={daysLeft < 0 ? `${styles.statusNote} ${styles.statusNoteOverdue}` : styles.statusNote}>
                {daysLeft < 0 ? `已超 ${Math.abs(daysLeft)} 天` : `剩 ${daysLeft} 天`}
              </span>
            </span>
          )
        }
        return <Tag color={EMPLOYEE_STATUS_TAG_COLORS[status] || 'default'}>{status}</Tag>
      } },
    {
      title: '入职日期',
      dataIndex: 'hire_date',
      key: 'hire_date',
      width: 112,
      ellipsis: true },
    {
      title: '学历',
      dataIndex: 'education',
      key: 'education',
      width: 56,
      ellipsis: true },
    { title: '域账号', dataIndex: 'domain_account', key: 'domain_account', width: 110, ellipsis: true },
    { title: '性别', dataIndex: 'gender', key: 'gender', width: 64 },
    {
      title: '年龄',
      dataIndex: 'computed_age',
      key: 'age',
      width: 64,
      render: (_: unknown, record: Employee) => record.computed_age ?? '-',
    },
    {
      title: '出生日期',
      dataIndex: 'birth_year',
      key: 'birth_date',
      width: 110,
      render: (_: unknown, r: Employee) => r.birth_year
        ? `${r.birth_year}-${String(r.birth_month ?? 1).padStart(2, '0')}-${String(r.birth_day ?? 1).padStart(2, '0')}`
        : '-' },
    { title: '民族', dataIndex: 'ethnicity', key: 'ethnicity', width: 80, ellipsis: true },
    { title: '籍贯', dataIndex: 'native_place', key: 'native_place', width: 100, ellipsis: true },
    { title: '婚姻状况', dataIndex: 'marital_status', key: 'marital_status', width: 90, ellipsis: true },
    { title: '户口类型', dataIndex: 'household_type', key: 'household_type', width: 90, ellipsis: true },
    { title: '学位类型', dataIndex: 'degree_type', key: 'degree_type', width: 100, ellipsis: true },
    { title: '学习形式', dataIndex: 'classification', key: 'classification', width: 90, ellipsis: true },
    { title: '毕业院校', dataIndex: 'school', key: 'school', width: 150, ellipsis: true },
    { title: '专业', dataIndex: 'major', key: 'major', width: 120, ellipsis: true },
    { title: '毕业时间', dataIndex: 'graduation_date', key: 'graduation_date', width: 100, ellipsis: true },
    { title: '人力资源分析', dataIndex: 'hr_analysis', key: 'hr_analysis', width: 110, ellipsis: true },
    { title: '联系电话', dataIndex: 'phone', key: 'phone', width: 116, ellipsis: true },
    { title: '居住地址', dataIndex: 'current_address', key: 'current_address', width: 180, ellipsis: true },
    { title: '身份证号', dataIndex: 'id_card', key: 'id_card', width: 170, ellipsis: true },
    { title: '身份证有效期', dataIndex: 'id_card_expiry', key: 'id_card_expiry', width: 110, ellipsis: true },
    { title: '紧急联系人-姓名', dataIndex: 'emergency_contact_name', key: 'emergency_contact_name', width: 130, ellipsis: true },
    { title: '紧急联系人-联系电话', dataIndex: 'emergency_contact_phone', key: 'emergency_contact_phone', width: 150, ellipsis: true },
    { title: '紧急联系人-关系', dataIndex: 'emergency_contact_relation', key: 'emergency_contact_relation', width: 130, ellipsis: true },
    { title: '参加工作时间', dataIndex: 'work_start_date', key: 'work_start_date', width: 110, ellipsis: true },
    { title: '离职日期', dataIndex: 'departure_date', key: 'departure_date', width: 100, ellipsis: true },
    { title: '离职原因', dataIndex: 'departure_reason', key: 'departure_reason', width: 110, ellipsis: true },
    {
      title: '司龄',
      dataIndex: 'computed_tenure',
      key: 'company_tenure',
      width: 100,
      render: (_: unknown, record: Employee) => record.computed_tenure ?? record.company_tenure ?? '-',
    },
    { title: '合同开始日期', dataIndex: 'contract_start_date', key: 'contract_start_date', width: 110, ellipsis: true },
    { title: '合同结束日期', dataIndex: 'contract_end_date', key: 'contract_end_date', width: 110, ellipsis: true },
    {
      title: '证书',
      dataIndex: 'certificates',
      key: 'certificates',
      width: 150, ellipsis: true,
      render: text },
    {
      title: '任命与岗位调动',
      dataIndex: 'transfer_history',
      key: 'transfer_history',
      width: 200, ellipsis: true,
      render: text },
    {
      title: '操作',
      key: 'action',
      // 宽度按最大可见按钮数算：图标按钮 28px + 间距 4px + 单元格左右内边距 24px。
      // 不写死固定值：同步模式下试用期行还有「通知发起转正」，第二枚会被裁在列外。
      width: ROW_ACTION_SIZE * actionCount + ROW_ACTION_GAP * (actionCount - 1) + 24,
      fixed: 'right',
      render: (_, record: Employee) => (
        <span className={styles.rowActions}>
          <Tooltip title="查看详情">
            <Button
              type="text"
              size="small"
              icon={<EyeOutlined />}
              aria-label="查看详情"
              onClick={() => onDetail(record)}
            />
          </Tooltip>
          {canEditProfile && record.status === '试用期' && (
            <Tooltip title="通知发起转正">
              <Button
                type="text"
                size="small"
                icon={<AuditOutlined />}
                aria-label="通知发起转正"
                onClick={() => onProbation(record)}
              />
            </Tooltip>
          )}
          {canEditProfile && !syncMode && (
            <Tooltip title="编辑">
              <Button
                type="text"
                size="small"
                icon={<EditOutlined />}
                aria-label="编辑"
                onClick={() => onEdit(record)}
              />
            </Tooltip>
          )}
          {canTransfer && !syncMode && (
            <Tooltip title="异动记录">
              <Button type="text" size="small" icon={<SwapOutlined />} aria-label="异动记录"
                onClick={() => onTransfer(record)} />
            </Tooltip>
          )}
        </span>
      ) },
  ]
}

/**
 * 按用户的列设置过滤列。默认是「常用列」，想看全部在列设置里点「全部列」。
 * 操作列恒显示。
 */
export function applyColumnVisibility<T>(columns: TableColumnsType<T>, hiddenKeys: ReadonlySet<string>): TableColumnsType<T> {
  if (!hiddenKeys.size) return columns
  return columns.filter((col) => {
    const key = col.key as string
    return key === 'action' || !hiddenKeys.has(key)
  })
}
