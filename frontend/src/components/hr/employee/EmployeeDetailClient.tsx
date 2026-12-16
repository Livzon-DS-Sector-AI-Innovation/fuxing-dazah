'use client'

// 员工完整档案页：页头（姓名 · 工号 · 部门岗位 + 返回 / 通知发起转正 / 发起离职办理）
// → 身份卡（入职、用工性质、证件脱敏、合同期、转正到期）→ 四个资料页签：
// 证件档案 / 劳动合同 / 离职材料 / 转正资料。
// 列表页的「快速查看」只给概览，要看证件原件、合同、转正资料从这里进。

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import { App, Button, Empty, Skeleton, Tabs, Tag } from 'antd'
import { ArrowLeftOutlined, AuditOutlined, PlusOutlined } from '@ant-design/icons'
import { fetchEmployeeByIdAction } from '@/actions/hr'
import type { Employee } from '@/types/hr'
import { EMPLOYEE_STATUS_TAG_COLORS } from '@/lib/hr/status-color'
import { usePermission } from '@/hooks/usePermission'
import { PageHeading } from '@/components/shared/PageHeading'
import { afterNavigationTransition, navigateWithTransition, settleNavigation } from '@/components/hr/shared/transitionNavigate'
import EmployeeAvatar from './EmployeeAvatar'
import EmployeeCertificatesPanel from './EmployeeCertificatesPanel'
import ProbationReviewModal from './ProbationReviewModal'
import RegularizationFilesPanel from './RegularizationFilesPanel'
import EmployeeContractsPanel from '@/components/hr/labor-contract/EmployeeContractsPanel'
import EmployeeOffboardingPanel from './EmployeeOffboardingPanel'
import styles from './employee.module.css'

/** 身份证 / 手机号默认脱敏，点「显示」看明文（纯前端交互；后端本身已按权限对无敏感权限的角色脱敏） */
function MaskedText({ value, keepHead, keepTail }: { value: string; keepHead: number; keepTail: number }) {
  const [show, setShow] = useState(false)
  const masked = value.length > keepHead + keepTail
    ? `${value.slice(0, keepHead)}${'*'.repeat(value.length - keepHead - keepTail)}${value.slice(-keepTail)}`
    : '*'.repeat(value.length)
  return (
    <span className={`${styles.identityMono} whitespace-nowrap`}>
      {show ? value : masked}
      <Button type="link" size="small" className="!px-1 !h-auto" onClick={() => setShow((s) => !s)}>
        {show ? '隐藏' : '显示'}
      </Button>
    </span>
  )
}

/** 身份卡里的一项：标签 + 值 */
function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className={styles.fact}>
      <dt className={styles.factLabel}>{label}</dt>
      <dd className={styles.factValue}>{children}</dd>
    </div>
  )
}

export default function EmployeeDetailClient({ employeeId }: { employeeId: string }) {
  const router = useRouter()
  const { message: msg } = App.useApp()
  const { hasPermission } = usePermission()
  // 与列表页一致：有档案编辑权限才能通知发起转正
  const canEditProfile = hasPermission('hr:profile:update')
  // 劳动合同页签按合同读权限显隐
  const canViewContracts = hasPermission('hr:contract:read')
  // 离职材料页签按离职读权限显隐
  const canViewDeparture = hasPermission('hr:departure:read')
  // 证件档案页签按证件读权限显隐
  const canViewCertificates = hasPermission('hr:certificate:read')
  const canStartOffboarding = hasPermission('hr:departure:manage')
  const [employee, setEmployee] = useState<Employee | null>(null)
  const [loading, setLoading] = useState(true)
  const [probationOpen, setProbationOpen] = useState(false)
  const [tab, setTab] = useState('certs')
  const pageRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const e = await fetchEmployeeByIdAction(employeeId)
        if (!cancelled) setEmployee(e)
      } catch (e) {
        if (!cancelled) msg.error(e instanceof Error ? e.message : '加载员工失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [employeeId, msg])

  // 从名册页带着交叉淡入跳进来时：首屏数据渲染完才定格新画面，过渡结束后把焦点交给本页
  useEffect(() => {
    if (loading) return
    if (settleNavigation()) {
      void afterNavigationTransition().then(() => pageRef.current?.focus({ preventScroll: true }))
    }
  }, [loading])

  // 返回：优先回上一页（保留列表的筛选与页码）；直接打开的深链没有上一页时回员工档案列表
  const goBack = () => {
    navigateWithTransition(() => {
      if (typeof window !== 'undefined' && window.history.length > 1) router.back()
      else router.push('/hr/profile')
    })
  }

  if (loading) {
    return (
      <div className={styles.page}>
        <PageHeading title="员工档案" />
        <Skeleton active paragraph={{ rows: 8 }} />
      </div>
    )
  }
  if (!employee) {
    return (
      <div ref={pageRef} className={styles.page} tabIndex={-1}>
        <PageHeading
          title="员工档案"
          actions={<Button icon={<ArrowLeftOutlined />} onClick={goBack}>返回</Button>}
        />
        <Empty description="员工不存在或已被删除" style={{ padding: '64px 0' }}>
          <Button type="primary" onClick={goBack}>返回</Button>
        </Empty>
      </div>
    )
  }

  // 页签按权限显隐；默认选中的「证件档案」可能不存在，activeKey 回落到第一个可用页签
  const tabItems = [
    // 一人一事一档：证件、合同、离职材料、转正资料在同一个员工的档案下并排
    // 证件档案同合同 / 离职材料一样按读权限显隐——页签一挂载就发请求，没权限的人一进档案页就吃两条「缺少权限」
    ...(canViewCertificates ? [{
      key: 'certs', label: '证件档案', children: <EmployeeCertificatesPanel employeeId={employeeId} />,
    }] : []),
    // 劳动合同页签：需合同读权限，没有的用户不显示，避免点进去 403
    ...(canViewContracts ? [{
      key: 'contracts', label: '劳动合同',
      children: <EmployeeContractsPanel employeeNumber={employee.employee_number} />,
    }] : []),
    ...(canViewDeparture ? [{
      key: 'offboarding', label: '离职材料',
      children: <EmployeeOffboardingPanel employee={employee} />,
    }] : []),
    // 转正资料随档案读权限（接口按数据范围把关）：存量员工默认为空，HR 可上传
    { key: 'regularization', label: '转正资料', children: <RegularizationFilesPanel employeeId={employeeId} /> },
  ]

  const probationEnd = employee.computed_probation_end
  const probationDaysLeft = employee.computed_probation_days_left

  return (
    <div ref={pageRef} className={styles.page} tabIndex={-1}>
      <PageHeading
        title={(
          <span className={styles.titleRow}>
            <Button
              type="text"
              shape="circle"
              icon={<ArrowLeftOutlined />}
              aria-label="返回"
              onClick={goBack}
            />
            <EmployeeAvatar name={employee.name} size={32} avatarUrl={employee.avatar_url} />
            {employee.name}
            <Tag color={EMPLOYEE_STATUS_TAG_COLORS[employee.status] || 'default'}>{employee.status}</Tag>
            {employee.is_key_position && <Tag color="purple">重点岗位</Tag>}
          </span>
        )}
        subtitle={`${employee.employee_number} · ${employee.department || '—'}${employee.position ? ` / ${employee.position}` : ''}`}
        actions={(
          <div className="flex items-center gap-2">
            {canEditProfile && employee.status === '试用期' && (
              <Button type="primary" icon={<AuditOutlined />} onClick={() => setProbationOpen(true)}>
                通知发起转正
              </Button>
            )}
            {/* 页级操作：在职员工可以直接从这里发起离职（跳到「离职材料」页签） */}
            {canViewDeparture && canStartOffboarding && ['在职', '试用期'].includes(employee.status) && (
              <Button danger icon={<PlusOutlined />} onClick={() => setTab('offboarding')}>
                发起离职办理
              </Button>
            )}
          </div>
        )}
      />
      <ProbationReviewModal open={probationOpen} employee={employee} onClose={() => setProbationOpen(false)} />

      <section className={styles.identityCard} aria-label="基本信息">
        <dl className={styles.identityGrid}>
          <Fact label="入职日期">{employee.hire_date || '—'}</Fact>
          <Fact label="用工性质">{employee.status_category || '—'}</Fact>
          <Fact label="直属上级">{employee.direct_manager_name || '未登记'}</Fact>
          <Fact label="是否重点岗位">{employee.is_key_position ? '是' : '否'}</Fact>
          <Fact label="身份证号">
            {employee.id_card ? <MaskedText value={employee.id_card} keepHead={3} keepTail={2} /> : '—'}
          </Fact>
          <Fact label="身份证有效期">{employee.id_card_expiry || '—'}</Fact>
          <Fact label="学历">{[employee.education, employee.school].filter(Boolean).join(' · ') || '—'}</Fact>
          <Fact label="手机">
            {employee.phone ? <MaskedText value={employee.phone} keepHead={0} keepTail={4} /> : '—'}
          </Fact>
          <Fact label="合同期">
            {employee.contract_start_date && employee.contract_end_date
              ? `${employee.contract_start_date} ~ ${employee.contract_end_date}`
              : '—'}
          </Fact>
          {employee.status === '试用期' && (
            <Fact label="转正到期">
              {probationEnd || '—'}
              {probationDaysLeft != null && (
                <span className={probationDaysLeft < 0 ? `${styles.statusNote} ${styles.statusNoteOverdue} ${styles.statusNoteGap}` : `${styles.statusNote} ${styles.statusNoteGap}`}>
                  {probationDaysLeft < 0 ? `已超 ${Math.abs(probationDaysLeft)} 天` : `剩 ${probationDaysLeft} 天`}
                </span>
              )}
            </Fact>
          )}
        </dl>
      </section>

      <Tabs
        className={styles.materialTabs}
        activeKey={tabItems.some((item) => item.key === tab) ? tab : (tabItems[0]?.key ?? '')}
        onChange={setTab}
        items={tabItems}
      />
    </div>
  )
}
