'use client'

// 员工完整档案页：页头（姓名 · 工号 · 部门岗位 + 返回 / 通知发起转正 / 发起离职办理）
// → 身份卡（入职、用工性质、证件脱敏、合同期、转正到期）→ 五个资料页签：
// 证件档案 / 劳动合同 / 离职材料 / 安全考试 / 转正历史。
// 列表页的「快速查看」只给概览，要看证件原件、合同、评估明细从这里进。

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, App, Button, DatePicker, Empty, Form, Input, InputNumber, Modal, Popconfirm, Radio, Skeleton, Table, Tabs, Tag } from 'antd'
import { ArrowLeftOutlined, AuditOutlined, PlusOutlined } from '@ant-design/icons'
import {
  createProbationSafetyExam,
  deleteProbationSafetyExam,
  fetchEmployeeByIdAction,
  fetchProbationReviews,
  fetchProbationSafetyExams,
} from '@/actions/hr'
import type { Employee, ProbationReviewItem, ProbationSafetyExamItem } from '@/types/hr'
import { EMPLOYEE_STATUS_TAG_COLORS } from '@/lib/hr/status-color'
import { usePermission } from '@/hooks/usePermission'
import { PageHeading } from '@/components/shared/PageHeading'
import { afterNavigationTransition, navigateWithTransition, settleNavigation } from '@/components/hr/shared/transitionNavigate'
import EmployeeAvatar from './EmployeeAvatar'
import EmployeeCertificatesPanel from './EmployeeCertificatesPanel'
import ProbationReviewModal from './ProbationReviewModal'
import EmployeeContractsPanel from '@/components/hr/labor-contract/EmployeeContractsPanel'
import EmployeeOffboardingPanel from './EmployeeOffboardingPanel'
import tableStyles from '../lifecycleTable.module.css'
import styles from './employee.module.css'

const CONCLUSION_COLOR: Record<string, string> = { 通过: 'green', 延长: 'orange', 不通过: 'red' }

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
  // 与列表页一致：有档案编辑权限才能发起转正评估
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
    // 一人一事一档：证件、合同、离职材料在同一个员工的档案下并排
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
    { key: 'exams', label: '安全考试', children: <SafetyExamSection employeeId={employeeId} isKeyPosition={!!employee.is_key_position} /> },
    { key: 'probation', label: '转正历史', children: <ProbationHistorySection employeeId={employeeId} /> },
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

/** 安全考试记录（重点岗位 60 天节点，安全办录入） */
function SafetyExamSection({ employeeId, isKeyPosition }: { employeeId: string; isKeyPosition: boolean }) {
  const { message: msg } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:probation:exam:manage')
  const [items, setItems] = useState<ProbationSafetyExamItem[]>([])
  const [loading, setLoading] = useState(true)
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()

  // 事件驱动的刷新（录入 / 删除考试记录后）
  const load = useCallback(async () => {
    try {
      const r = await fetchProbationSafetyExams(employeeId)
      setItems(r.data || [])
    } catch { setItems([]) }
  }, [employeeId])

  // 首次加载：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchProbationSafetyExams(employeeId)
        if (!cancelled) setItems(r.data || [])
      } catch {
        if (!cancelled) setItems([])
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [employeeId])

  const hasPassed = items.some(i => i.passed)

  const handleSave = async () => {
    let v: { exam_date: { format: (f: string) => string }; passed: boolean; score?: number; remark?: string }
    try {
      v = await form.validateFields()
    } catch {
      return // 校验失败只走表单行内提示
    }
    setSaving(true)
    try {
      await createProbationSafetyExam({
        employee_id: employeeId,
        exam_date: v.exam_date.format('YYYY-MM-DD'),
        passed: v.passed,
        score: v.score ?? undefined,
        remark: v.remark,
      })
      msg.success('已录入')
      setOpen(false); form.resetFields()
      void load()
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '录入失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div>
      {isKeyPosition && (
        <Alert
          style={{ marginBottom: 16 }}
          type={hasPassed ? 'success' : 'warning'}
          showIcon
          title={hasPassed
            ? '已有合格记录，可发起转正审批。'
            : '重点岗位：须通过安全办安全考试（入职满 60 天提醒）后方可发起转正审批，当前无合格记录。'}
        />
      )}
      {canManage && (
        <div className="mb-3">
          <Button type="primary" icon={<PlusOutlined />}
            onClick={() => { form.setFieldsValue({ passed: true }); setOpen(true) }}>
            录入考试结果
          </Button>
        </div>
      )}
      <Table className={tableStyles.tableLg} size="small" rowKey="id" loading={loading} dataSource={items}
        pagination={false} locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无考试记录" className="py-6" /> }}
        columns={[
          { title: '考试日期', dataIndex: 'exam_date', width: 120 },
          { title: '结果', dataIndex: 'passed', width: 90, render: (v: boolean) => <Tag color={v ? 'green' : 'red'}>{v ? '合格' : '不合格'}</Tag> },
          { title: '分数', dataIndex: 'score', width: 80, render: (v: number | null) => v ?? '-' },
          { title: '录入人', dataIndex: 'entered_by', width: 100, render: (v: string | null) => v || '-' },
          { title: '备注', dataIndex: 'remark', ellipsis: true },
          ...(canManage ? [{
            title: '操作', width: 80, render: (_: unknown, r: ProbationSafetyExamItem) => (
              <Popconfirm title="删除该记录？" okText="删除" okButtonProps={{ danger: true }} onConfirm={async () => {
                const res = await deleteProbationSafetyExam(r.id)
                if (!res.ok) {
                  msg.error(res.error)
                  return
                }
                msg.success('已删除')
                void load()
              }}>
                <Button size="small" type="text" danger>删除</Button>
              </Popconfirm>
            ),
          }] : []),
        ]} />
      <Modal title="录入安全考试结果" open={open} onCancel={() => setOpen(false)}
        onOk={handleSave} okText="保存" confirmLoading={saving}>
        <Form form={form} layout="vertical" style={{ marginTop: 8 }}>
          <Form.Item name="exam_date" label="考试日期" rules={[{ required: true, message: '请选择考试日期' }]}>
            <DatePicker className="w-full" />
          </Form.Item>
          <Form.Item name="passed" label="结果" rules={[{ required: true }]}>
            <Radio.Group options={[{ label: '合格', value: true }, { label: '不合格', value: false }]} />
          </Form.Item>
          <Form.Item name="score" label="分数（选填）">
            <InputNumber className="w-full" min={0} max={200} precision={1} />
          </Form.Item>
          <Form.Item name="remark" label="备注">
            <Input.TextArea rows={2} maxLength={256} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}

/** 转正评估历史：飞书原生流程（个人总结 + 部门经理评估意见）与平台三级卡片流程的全部记录 */
function ProbationHistorySection({ employeeId }: { employeeId: string }) {
  const [items, setItems] = useState<ProbationReviewItem[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchProbationReviews()
        if (!cancelled) setItems((r.data || []).filter(i => i.employee_id === employeeId))
      } catch { if (!cancelled) setItems([]) }
      finally { if (!cancelled) setLoading(false) }
    })()
    return () => { cancelled = true }
  }, [employeeId])

  if (loading) return <div className="py-8 text-center"><Skeleton active paragraph={{ rows: 4 }} title={false} /></div>

  return (
    <div className={styles.historyList}>
      {items.map(r => (
        <div key={r.id} className={styles.historyCard}>
          <div className={styles.historyHead}>
            <Tag color={r.status === 'effective' ? 'green' : r.status === 'rejected' ? 'red'
              : r.status === 'cancelled' ? 'default' : 'processing'}>
              {r.status_label}
            </Tag>
            {r.conclusion && <Tag color={CONCLUSION_COLOR[r.conclusion]}>{r.conclusion}</Tag>}
            {r.proposed_probation_end && r.conclusion === '延长' && (
              <span className={styles.statusNote}>新到期日 {r.proposed_probation_end}</span>
            )}
            {r.source === 'feishu' && r.feishu_url && (
              <a href={r.feishu_url} target="_blank" rel="noreferrer" className={styles.historyLink}>
                飞书审批单 ↗
              </a>
            )}
            <span className={`${styles.statusNote} ${styles.historyDate}`}>{r.created_at?.slice(0, 10)} 发起</span>
          </div>
          {r.source === 'feishu' ? (
            // 飞书流程的评估材料：个人总结 + 部门经理评估意见（审批人意见在飞书审批单里）
            <dl className={styles.facts}>
              <div className={`${styles.fact} ${styles.factWide}`}>
                <dt className={styles.factLabel}>审批进度</dt>
                <dd className={styles.factValue}>{r.current_node || '—'}</dd>
              </div>
              {r.employee_summary && (
                <div className={`${styles.fact} ${styles.factWide}`}>
                  <dt className={styles.factLabel}>个人总结</dt>
                  <dd className={`${styles.factValue} ${styles.quote}`}>{r.employee_summary}</dd>
                </div>
              )}
              <div className={`${styles.fact} ${styles.factWide}`}>
                <dt className={styles.factLabel}>部门经理评估{r.extend_by ? `（${r.extend_by}）` : ''}</dt>
                <dd className={styles.factValue}>
                  {r.manager_opinion
                    ? <>{r.manager_conclusion_label ? `${r.manager_conclusion_label}：` : ''}{r.manager_opinion}</>
                    : r.extend_requested ? '建议延长试用期（未填评估意见）' : '未提交评估意见'}
                </dd>
              </div>
              {r.safety_exam_note && (
                <div className={`${styles.fact} ${styles.factWide}`}>
                  <dt className={styles.factLabel}>安全考试情况</dt>
                  <dd className={styles.factValue}>{r.safety_exam_note}</dd>
                </div>
              )}
            </dl>
          ) : (
            <dl className={styles.facts}>
              <div className={`${styles.fact} ${styles.factWide}`}>
                <dt className={styles.factLabel}>① 直属上级</dt>
                <dd className={styles.factValue}>
                  {r.direct_manager_name && <span className={styles.factValueStrong}>{r.direct_manager_name}</span>}
                  {r.conclusion ? <> {r.conclusion}：{r.comment || '未填写意见'}</> : '待评估'}
                </dd>
              </div>
              <div className={`${styles.fact} ${styles.factWide}`}>
                <dt className={styles.factLabel}>② 部门经理</dt>
                <dd className={styles.factValue}>
                  {r.dept_manager_name && <span className={styles.factValueStrong}>{r.dept_manager_name}</span>}
                  {r.dept_manager_decision ? <> {r.dept_manager_decision}{r.dept_manager_comment ? `：${r.dept_manager_comment}` : ''}</> : '待审批'}
                </dd>
              </div>
              <div className={`${styles.fact} ${styles.factWide}`}>
                <dt className={styles.factLabel}>③ 分管领导</dt>
                <dd className={styles.factValue}>
                  {r.leader_name && <span className={styles.factValueStrong}>{r.leader_name}</span>}
                  {r.leader_decision ? <> {r.leader_decision}{r.leader_comment ? `：${r.leader_comment}` : ''}</> : '待审批'}
                </dd>
              </div>
              {r.hr_note && (
                <div className={`${styles.fact} ${styles.factWide}`}>
                  <dt className={styles.factLabel}>HR 附注</dt>
                  <dd className={styles.factValue}>{r.hr_note}</dd>
                </div>
              )}
            </dl>
          )}
        </div>
      ))}
      {items.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无转正评估记录" style={{ padding: '24px 0' }} />}
    </div>
  )
}
