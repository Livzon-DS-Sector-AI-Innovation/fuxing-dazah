'use client'

// 员工快速查看抽屉：不离开名册就能看全档案字段。
// 分组与源数据表（飞书「员工信息表」）字段保持一致；「状态」为系统派生，
// 源表没有的字段归入「系统附加」（同步模式下为空，仅手动维护的员工有值）。
// 证件 / 合同 / 离职材料 / 安全考试 / 转正历史在完整档案页，底部按钮过去。

import { useEffect, type MouseEvent } from 'react'
import { useRouter } from 'next/navigation'
import { Button, Drawer, Tag } from 'antd'
import type { Employee } from '@/types/hr'
import { EMPLOYEE_STATUS_TAG_COLORS } from '@/lib/hr'
import { isPlainClick, navigateWithTransition } from '@/components/hr/shared/transitionNavigate'
import EmployeeAvatar from './EmployeeAvatar'
import styles from './employee.module.css'

interface Props {
  employee: Employee | null
  open: boolean
  onClose: () => void
}

function val(v: unknown): string {
  if (v == null || v === '') return '未填写'
  if (Array.isArray(v)) return v.join('、') || '未填写'
  return String(v)
}

// 文字较长的字段独占一整行，免得在半栏里折成好几行
const WIDE_LABELS = new Set(['居住地址', '任命与岗位调动', '证书', '毕业院校'])

export default function EmployeeQuickViewDrawer({ employee, open, onClose }: Props) {
  const router = useRouter()
  const profileHref = employee ? `/hr/profile/${employee.id}` : ''
  // 抽屉打开时预取完整档案页：底部按钮点下去只需等首屏数据，少一段路由加载
  useEffect(() => {
    if (profileHref) router.prefetch(profileHref)
  }, [profileHref, router])
  if (!employee) return null

  // 底部两个跳转都走站内路由：antd Button 的 href 是原生链接，点下去会整页重新加载
  const clientNavigate = (href: string, withTransition = false) =>
    (e: MouseEvent<HTMLAnchorElement | HTMLButtonElement>) => {
      if (!isPlainClick(e)) return
      e.preventDefault()
      if (withTransition) navigateWithTransition(() => router.push(href))
      else router.push(href)
    }

  const birthText = employee.birth_year
    ? `${employee.birth_year}-${String(employee.birth_month ?? 1).padStart(2, '0')}-${String(employee.birth_day ?? 1).padStart(2, '0')}`
    : null
  const sections: [string, [string, unknown][]][] = [
    ['基本信息', [
      ['工号', employee.employee_number], ['姓名', employee.name],
      ['部门', employee.department], ['岗位', employee.position],
      ['职务', employee.duty], ['职能分类', employee.job_category],
      ['职级', employee.level], ['岗位职级', employee.report_grade],
      ['员工性质', employee.status_category], ['直属上级', employee.direct_manager_name],
      ['是否重点岗位', employee.is_key_position ? '是' : '否'],
      ['域账号', employee.domain_account], ['人力资源分析', employee.hr_analysis],
    ]],
    ['个人信息', [
      ['性别', employee.gender], ['出生日期', birthText],
      ['年龄', employee.computed_age != null ? `${employee.computed_age} 岁` : null], ['民族', employee.ethnicity],
      ['籍贯', employee.native_place], ['婚姻状况', employee.marital_status],
      ['户口类型', employee.household_type], ['身份证有效期', employee.id_card_expiry],
      ['身份证号', employee.id_card],
    ]],
    ['联系信息', [
      ['联系电话', employee.phone], ['紧急联系人', employee.emergency_contact_name
        ? [employee.emergency_contact_name, employee.emergency_contact_relation, employee.emergency_contact_phone].filter(Boolean).join('，')
        : null],
      ['居住地址', employee.current_address],
    ]],
    ['教育信息', [
      ['学历', employee.education], ['学位类型', employee.degree_type],
      ['学习形式', employee.classification], ['专业', employee.major],
      ['毕业时间', employee.graduation_date], ['毕业证书', employee.graduation_certificate],
      ['毕业院校', employee.school], ['证书', employee.certificates],
    ]],
    ['工作与合同', [
      ['入职日期', employee.hire_date], ['司龄', employee.computed_tenure ?? employee.company_tenure],
      ['参加工作时间', employee.work_start_date], ['合同期', employee.contract_start_date && employee.contract_end_date
        ? `${employee.contract_start_date} 至 ${employee.contract_end_date}` : null],
      ['离职日期', employee.departure_date], ['离职原因', employee.departure_reason],
      ['任命与岗位调动', employee.transfer_history],
    ]],
  ]

  const meta = [employee.employee_number, employee.department, employee.position].filter(Boolean).join(' / ')

  return (
    <Drawer
      size={640}
      open={open}
      onClose={onClose}
      title={(
        <div className={styles.drawerHead}>
          <EmployeeAvatar name={employee.name} size={40} avatarUrl={employee.avatar_url} />
          <div className={styles.drawerHeadText}>
            <div className={styles.drawerHeadName}>{employee.name}</div>
            <div className={styles.drawerHeadMeta}>{meta}</div>
          </div>
        </div>
      )}
      extra={<Tag color={EMPLOYEE_STATUS_TAG_COLORS[employee.status] || 'default'}>{employee.status}</Tag>}
      footer={(
        <div className="flex items-center justify-between gap-3">
          <span className="text-[13px] text-[var(--color-steel)]">
            {employee.candidate_id && (
              <Button type="link" size="small" className="!px-0"
                href={`/hr/recruitment/${employee.candidate_id}`}
                onClick={clientNavigate(`/hr/recruitment/${employee.candidate_id}`)}>
                查看招聘记录
              </Button>
            )}
          </span>
          <Button type="primary" href={`/hr/profile/${employee.id}`}
            onClick={clientNavigate(`/hr/profile/${employee.id}`, true)}>
            打开完整档案
          </Button>
        </div>
      )}
    >
      {sections.map(([title, rows]) => (
        <section key={title} className={styles.factGroup}>
          <h3 className={styles.factGroupTitle}>{title}</h3>
          <dl className={styles.facts}>
            {rows.map(([label, value]) => (
              <div key={label} className={WIDE_LABELS.has(label) ? `${styles.fact} ${styles.factWide}` : styles.fact}>
                <dt className={styles.factLabel}>{label}</dt>
                <dd className={value ? styles.factValue : `${styles.factValue} ${styles.factValueMuted}`}>
                  {val(value)}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      ))}
    </Drawer>
  )
}
