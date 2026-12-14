'use client'

// 档案页「转正管理」页签：试用期员工的转正审批进度。
// 转正申请由员工本人在飞书审批发起，系统同步进度；HR 在这里通知还没发起的员工、
// 确认第三级同意的结果、处理部门经理的延长建议、撤回进行中的评估。
// 列表数据由页面外壳的 useProbationReviews 提供（页签角标共用同一份）。
// 审批进度实时同步，办结后自动转正生效。试用期时长：一般岗位 3 个月 / 重点岗位 6 个月。

import { useRef, useState, type ReactNode } from 'react'
import {
  App, Button, Drawer, Empty, Form, Modal, Pagination, Popconfirm, Segmented, Select, Spin, Table, Tag, Tooltip,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { AuditOutlined, CheckOutlined, ExportOutlined } from '@ant-design/icons'
import type { ProbationReviewItem } from '@/types/hr'
import { usePermission } from '@/hooks/usePermission'
import { useDebouncedCallback, useFillHeight } from '@/hooks/hr'
import { cancelProbationReview, fetchEmployeesAction, finalizeProbationReview, notifyProbationStart } from '@/actions/hr'
import { confirmAsync } from '../shared/confirmAsync'
import tableStyles from '../lifecycleTable.module.css'
import EmployeeAvatar from './EmployeeAvatar'
import styles from './employee.module.css'

const STATUS_META: Record<string, { label: string; color: string }> = {
  pending_step1: { label: '直属上级待评', color: 'processing' },
  pending_step2: { label: '部门经理待审', color: 'processing' },
  pending_step3: { label: '分管领导待审', color: 'processing' },
  pending: { label: '飞书审批中', color: 'processing' },
  extend_pending: { label: '建议延长待HR处理', color: 'processing' },
  effective: { label: '已生效', color: 'success' },
  rejected: { label: '未通过/退回', color: 'red' },
  cancelled: { label: '已取消', color: 'default' },
}

const ACTIVE_STATUSES = ['pending_step1', 'pending_step2', 'pending_step3', 'pending', 'extend_pending']

const CONCLUSION_COLOR: Record<string, string> = { 通过: 'green', 延长: 'orange', 不通过: 'red' }

/** 需要人事动手的进行中状态：第三级已同意待确认生效 / 部门经理建议延长待处理 */
const needsHrAction = (status: string) => status === 'pending_step3' || status === 'extend_pending'

/** 页签角标：等人事处理的转正事项数 */
export function countProbationHrActions(items: ProbationReviewItem[]): number {
  return items.filter((i) => ACTIVE_STATUSES.includes(i.status) && needsHrAction(i.status)).length
}

const PAGE_SIZE = 20
// 列宽之和（「部门 / 岗位」不设宽度，随容器伸缩）
const FLEX_COL_MIN = 96

interface ProbationWorkspaceProps {
  items: ProbationReviewItem[]
  loading: boolean
  reload: () => void
}

/** 部门经理评估意见的结论标签（飞书流程的补充卡片） */
function ManagerOpinionTag({ item }: { item: ProbationReviewItem }) {
  if (!item.manager_conclusion_label) return null
  return (
    <Tag color={item.manager_conclusion === 'extend' ? 'orange' : 'green'} className="!mr-1">
      {item.manager_conclusion_label}
    </Tag>
  )
}

export default function ProbationWorkspace({ items, loading, reload }: ProbationWorkspaceProps) {
  const { message, modal } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:profile:update')

  const [tab, setTab] = useState<'pending' | 'done'>('pending')
  const [page, setPage] = useState(1)

  // 通知员工发起
  const [sendOpen, setSendOpen] = useState(false)
  const [sending, setSending] = useState(false)
  const [empOptions, setEmpOptions] = useState<{ value: string; label: string }[]>([])
  const [empSearching, setEmpSearching] = useState(false)
  const [sendForm] = Form.useForm()
  const searchSeq = useRef(0)

  // 详情抽屉 / 处理延长建议。开关与目标分开存：关闭动画期间内容还在，不会闪成空白
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailTarget, setDetailTarget] = useState<ProbationReviewItem | null>(null)
  const [extendOpen, setExtendOpen] = useState(false)
  const [extendTarget, setExtendTarget] = useState<ProbationReviewItem | null>(null)
  const [resolving, setResolving] = useState(false)

  const { ref: bodyRef, height: bodyHeight } = useFillHeight<HTMLDivElement>('thead')
  const scrollY = bodyHeight >= 140 ? bodyHeight : undefined

  const searchEmployees = async (keyword: string) => {
    const seq = ++searchSeq.current
    setEmpSearching(true)
    try {
      const d = await fetchEmployeesAction({ status: '试用期', keyword, page: 1, page_size: 20 })
      if (seq !== searchSeq.current) return
      const raw = (d as { data?: { items?: unknown[] } | unknown[] })?.data
      const list = (Array.isArray(raw) ? raw : (raw as { items?: unknown[] })?.items || []) as Array<{
        id: string; name: string; employee_number?: string; department?: string
      }>
      setEmpOptions(list.map(e => ({
        value: e.id,
        label: `${e.name}（${e.employee_number || ''} · ${e.department || '-'}）`,
      })))
    } catch { /* 静默 */ }
    finally { if (seq === searchSeq.current) setEmpSearching(false) }
  }

  // 远程搜索防抖（300ms）；首拉全量（searchEmployees('')）不经防抖直接执行
  const { run: debouncedSearchEmployees } = useDebouncedCallback(searchEmployees, 300)

  const openSend = () => {
    sendForm.resetFields()
    setSendOpen(true)
    void searchEmployees('')
  }

  const handleSend = async () => {
    let values: { employee_id?: string }
    try {
      values = await sendForm.validateFields()
    } catch {
      return
    }
    setSending(true)
    try {
      const r = await notifyProbationStart(values.employee_id!)
      message.success(r.message || '已推送转正发起通知')
      setSendOpen(false)
      reload()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '推送失败')
    } finally {
      setSending(false)
    }
  }

  const handleFinalize = (item: ProbationReviewItem) => {
    const verb = item.conclusion === '通过' ? '转正生效' : item.conclusion === '延长' ? '延长试用期' : '按结果处理'
    confirmAsync(modal, {
      title: `确认${verb}：${item.employee_name}？`,
      content: item.conclusion === '通过'
        ? '将写入源表「员工性质 = 转正员工」，员工状态转为在职。'
        : item.conclusion === '延长'
          ? `试用期将延长至 ${item.proposed_probation_end}，到期后需重新发起评估。`
          : '不改动员工状态，请按需走离职流程。',
      okText: '确认',
      onOk: async () => {
        try {
          const r = await finalizeProbationReview(item.id, item.hr_note || undefined)
          message.success(r.message || '已确认')
          reload()
        } catch (e) {
          message.error(e instanceof Error ? e.message : '确认失败')
        }
      },
    })
  }

  /** 延长建议的处理：extend 按建议延长试用期 / approve 不采纳、按通过生效 */
  const resolveExtend = async (action: 'extend' | 'approve') => {
    if (!extendTarget) return
    setResolving(true)
    try {
      const r = await finalizeProbationReview(extendTarget.id, undefined, action)
      message.success(r.message || '已处理')
      setExtendOpen(false)
      reload()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '处理失败')
    } finally {
      setResolving(false)
    }
  }

  const handleCancel = async (item: ProbationReviewItem) => {
    const r = await cancelProbationReview(item.id)
    if (!r.ok) {
      message.error(r.error)
      return
    }
    message.success(r.data.message || '已撤回')
    reload()
  }

  const pending = items.filter(i => ACTIVE_STATUSES.includes(i.status))
  const done = items.filter(i => !ACTIVE_STATUSES.includes(i.status))
  const list = tab === 'pending' ? pending : done
  // 列表变短（采纳/驳回后 reload）时页码回夹，别停在越界空页上
  const safePage = Math.min(page, Math.max(1, Math.ceil(list.length / PAGE_SIZE)))
  const pageItems = list.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE)

  const columns: TableColumnsType<ProbationReviewItem> = [
    {
      title: '员工',
      key: 'employee',
      width: 210,
      render: (_, r) => (
        <span className={styles.person}>
          <EmployeeAvatar name={r.employee_name} avatarUrl={r.avatar_url} />
          <span className={styles.personName}>{r.employee_name}</span>
          {r.employee_number && <span className={styles.personNumber}>{r.employee_number}</span>}
        </span>
      ) },
    {
      title: '部门 / 岗位',
      key: 'dept',
      // 弹性列：不设宽度，吃掉剩余空间
      ellipsis: true,
      render: (_, r) => `${r.department || '—'} / ${r.position || '—'}` },
    {
      title: '当前进度',
      key: 'progress',
      // 300：放得下「分管领导待审」标签 + 三级审批人「① 张三 → ② 李四 → ③ 王五」
      width: 300,
      render: (_, r) => {
        const meta = STATUS_META[r.status] || { label: r.status, color: 'default' }
        const node = r.source === 'feishu'
          ? `飞书审批，当前节点：${r.current_node || '流转中'}`
          : `① ${r.direct_manager_name || '—'} → ② ${r.dept_manager_name || '未配置'} → ③ ${r.leader_name || '未配置'}`
        return (
          <span className={styles.statusCell}>
            <Tag color={needsHrAction(r.status) ? 'warning' : meta.color}>{meta.label}</Tag>
            <span className={styles.cellSecondary} title={node}>{node}</span>
          </span>
        )
      } },
    {
      title: '结论',
      key: 'conclusion',
      width: 80,
      render: (_, r) => (r.conclusion
        ? <Tag color={CONCLUSION_COLOR[r.conclusion]}>{r.conclusion}</Tag>
        : <span className="text-[var(--color-muted)]">—</span>) },
    {
      title: '转正到期',
      key: 'due',
      width: 110,
      render: (_, r) => {
        if (ACTIVE_STATUSES.includes(r.status) && r.days_left != null) {
          return r.days_left < 0
            ? <span className={styles.cellError}>{`已超 ${Math.abs(r.days_left)} 天`}</span>
            : <span className={styles.cellSecondary}>{`${r.days_left} 天后`}</span>
        }
        return <span className={styles.cellSecondary}>{r.probation_end?.slice(0, 10) || '—'}</span>
      } },
    {
      title: '操作',
      key: 'action',
      width: 280,
      fixed: 'right',
      render: (_, item) => {
        // 平台三级流程随时可撤回；飞书流程只有「建议延长待处理」能撤（其余节点在飞书里操作）
        const cancellable = ACTIVE_STATUSES.includes(item.status)
          && (item.source !== 'feishu' || item.status === 'extend_pending')
        return (
          <span className={styles.rowActions}>
            <Button size="small" type="text" onClick={() => { setDetailTarget(item); setDetailOpen(true) }}>详情</Button>
            {item.status === 'pending_step3' && canManage && (
              <Button size="small" type="primary" icon={<CheckOutlined />} onClick={() => handleFinalize(item)}>
                确认{item.conclusion === '通过' ? '转正' : item.conclusion === '延长' ? '延长' : '结果'}
              </Button>
            )}
            {item.status === 'extend_pending' && canManage && (
              <Button size="small" type="primary" icon={<AuditOutlined />} onClick={() => { setExtendTarget(item); setExtendOpen(true) }}>
                处理延长建议
              </Button>
            )}
            {cancellable && canManage && (
              // 撤回不可恢复（已填意见作废），须二次确认；按钮此前叫「取消」，易被当成关闭抽屉
              <Popconfirm
                title="撤回这次转正评估？"
                description="已填写的评估意见一并作废；撤回后可重新发起。"
                okText="撤回"
                okButtonProps={{ danger: true }}
                cancelText="再想想"
                onConfirm={() => handleCancel(item)}
              >
                <Button size="small" type="text" danger>撤回</Button>
              </Popconfirm>
            )}
            {item.source === 'feishu' && item.feishu_url && (
              <Tooltip title="打开飞书审批单">
                <Button
                  size="small"
                  type="text"
                  icon={<ExportOutlined />}
                  aria-label="打开飞书审批单"
                  href={item.feishu_url}
                  target="_blank"
                  rel="noreferrer"
                />
              </Tooltip>
            )}
          </span>
        )
      } },
  ]
  const scrollX = columns.reduce((sum, col) => sum + (typeof col.width === 'number' ? col.width : FLEX_COL_MIN), 0)

  const dt = detailTarget

  return (
    <div className={styles.view}>
      <p className={styles.viewHint}>
        跟进试用期员工的转正审批。还没发起申请的，点「通知发起转正」给员工飞书私发提醒。
      </p>
      <div className={styles.tableCard}>
        <div className={styles.tableCardBar}>
          <Segmented
            size="small"
            value={tab}
            onChange={(v) => { setTab(v as 'pending' | 'done'); setPage(1) }}
            aria-label="转正评估范围"
            options={[
              { value: 'pending', label: `进行中 ${pending.length}` },
              { value: 'done', label: `已完结 ${done.length}` },
            ]}
          />
          <div className={styles.tableCardBarSide}>
            {canManage && (
              <Button size="small" type="primary" icon={<AuditOutlined />} onClick={openSend}>
                通知发起转正
              </Button>
            )}
          </div>
        </div>

        <div ref={bodyRef} className={styles.tableCardBody}>
          <Table
            className={tableStyles.tableLg}
            rowKey="id"
            columns={columns}
            dataSource={pageItems}
            loading={loading}
            tableLayout="fixed"
            pagination={false}
            scroll={{ x: scrollX, y: scrollY }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={tab === 'pending' ? '没有进行中的转正评估' : '还没有已完结的评估'}
                />
              ),
            }}
          />
        </div>
        <div className={styles.tableCardFoot}>
          <span>{loading ? '加载中' : `共 ${list.length} 条`}</span>
          <Pagination
            size="small"
            current={safePage}
            pageSize={PAGE_SIZE}
            total={list.length}
            hideOnSinglePage
            onChange={setPage}
          />
        </div>
      </div>

      <Modal
        title="通知发起转正"
        open={sendOpen}
        onCancel={() => setSendOpen(false)}
        width={520}
        footer={(
          <div className="flex justify-end gap-2">
            <Button onClick={() => setSendOpen(false)}>取消</Button>
            <Button type="primary" loading={sending} onClick={handleSend}>推送通知</Button>
          </div>
        )}
      >
        <p className="mt-0 mb-3 text-[13px] text-[var(--color-slate)]">
          推送后，员工在飞书工作台「审批 → 发起申请」里发起转正申请，审批进度自动同步到这里。
        </p>
        <Form form={sendForm} layout="vertical">
          <Form.Item name="employee_id" label="试用期员工" rules={[{ required: true, message: '请选择员工' }]}>
            <Select
              showSearch
              placeholder="搜索姓名或工号"
              filterOption={false}
              onSearch={debouncedSearchEmployees}
              notFoundContent={empSearching ? <Spin size="small" /> : null}
              options={empOptions}
            />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={extendTarget ? `${extendTarget.employee_name} 的延长建议` : '处理延长建议'}
        open={extendOpen}
        onCancel={() => setExtendOpen(false)}
        width={560}
        footer={[
          <Button key="back" onClick={() => setExtendOpen(false)}>再想想</Button>,
          <Button key="approve" loading={resolving} onClick={() => resolveExtend('approve')}>不采纳，按通过生效</Button>,
          <Button key="extend" type="primary" loading={resolving} disabled={!extendTarget?.extend_to}
            onClick={() => resolveExtend('extend')}>
            按建议延长{extendTarget?.extend_to ? `至 ${extendTarget.extend_to}` : ''}
          </Button>,
        ]}
      >
        {extendTarget && (
          <div className="space-y-3">
            <p className="m-0 text-[14px] text-[var(--color-slate)]">
              飞书审批已通过，部门经理 <b className="text-[var(--color-ink)]">{extendTarget.extend_by || '—'}</b> 建议延长试用期
              {extendTarget.extend_to ? <>至 <b className="text-[var(--color-ink)]">{extendTarget.extend_to}</b></> : '（未填写日期）'}。
            </p>
            {extendTarget.manager_opinion && (
              <blockquote className={styles.quote}>评估意见：{extendTarget.manager_opinion}</blockquote>
            )}
            <ul className="m-0 list-disc space-y-1 pl-5 text-[13px] text-[var(--color-slate)]">
              <li>「按建议延长」：写入新的转正到期日，员工继续试用期，到期前系统会再次提醒发起。</li>
              <li>「按通过生效」：不采纳延长建议，员工性质改为转正员工、状态转为在职。</li>
            </ul>
            {!extendTarget.extend_to && (
              <p className="m-0 text-[13px] text-[var(--color-warning)]">
                部门经理没有填「延长至」日期，无法按建议延长；请先线下办妥延期手续。
              </p>
            )}
          </div>
        )}
      </Modal>

      <Drawer
        title={dt && (
          <div className={styles.drawerHead}>
            <EmployeeAvatar name={dt.employee_name} size={40} avatarUrl={dt.avatar_url} />
            <div className={styles.drawerHeadText}>
              <div className={styles.drawerHeadName}>{dt.employee_name}</div>
              <div className={styles.drawerHeadMeta}>
                {[dt.employee_number, dt.department, dt.position].filter(Boolean).join(' / ')}
              </div>
            </div>
          </div>
        )}
        extra={dt && (
          <Tag color={needsHrAction(dt.status) ? 'warning' : (STATUS_META[dt.status] || { color: 'default' }).color}>
            {dt.status_label}
          </Tag>
        )}
        size={560}
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        // 关完再清目标：抽屉滑出动画期间还要显示上一个人的内容
        afterOpenChange={(o) => { if (!o) setDetailTarget(null) }}
      >
        {dt && <ProbationDetail item={dt} />}
      </Drawer>
    </div>
  )
}

/** 评估详情：飞书原生流程（个人总结 + 部门经理评估意见）或平台三级卡片流程的全部节点 */
function ProbationDetail({ item: dt }: { item: ProbationReviewItem }) {
  const rows: { label: string; value: ReactNode; wide?: boolean }[] = []
  if (dt.source === 'feishu') {
    rows.push({ label: '审批进度', value: dt.current_node || '流转中' })
    if (dt.feishu_url) {
      rows.push({
        label: '飞书审批单',
        value: <a href={dt.feishu_url} target="_blank" rel="noreferrer">打开飞书审批单</a>,
      })
    }
    if (dt.employee_summary) rows.push({ label: '个人总结', value: dt.employee_summary, wide: true })
    if (dt.safety_exam_note) rows.push({ label: '安全考试情况', value: dt.safety_exam_note, wide: true })
    rows.push({
      // 审批人姓名放值里：标签列只有 88px，放不下「部门经理评估（张三）」
      label: '部门经理评估',
      value: (
        <>
          {dt.extend_by && <span className={styles.factValueMuted}>{dt.extend_by}：</span>}
          <ManagerOpinionTag item={dt} />
          {dt.manager_opinion
            ? dt.manager_opinion
            : dt.extend_requested ? '建议延长试用期（升级前的旧卡片，未填评估意见）' : '未提交评估意见'}
        </>
      ),
      wide: true,
    })
    if (dt.extend_requested) {
      rows.push({ label: '延长建议', value: dt.extend_to ? `建议延长至 ${dt.extend_to}` : '建议延长（未填写日期）' })
    }
  } else {
    // 三级明细只属于平台卡片流程：飞书流程没有这三步，照搬会显示成「待评估 / 待审批」的假象
    rows.push({ label: '评估进度', value: `${dt.status_label}（当前第 ${dt.current_step} 级）`, wide: true })
    rows.push({
      label: '① 直属上级',
      value: `${dt.direct_manager_name || '—'}：${dt.conclusion ? `${dt.conclusion}：${dt.comment || '未填写意见'}` : '待评估'}`,
      wide: true,
    })
    rows.push({
      label: '② 部门经理',
      value: `${dt.dept_manager_name || '未配置'}：${dt.dept_manager_decision
        ? `${dt.dept_manager_decision}${dt.dept_manager_comment ? `：${dt.dept_manager_comment}` : ''}`
        : '待审批'}`,
      wide: true,
    })
    rows.push({
      label: '③ 分管领导',
      value: `${dt.leader_name || '未配置'}：${dt.leader_decision
        ? `${dt.leader_decision}${dt.leader_comment ? `：${dt.leader_comment}` : ''}`
        : '待审批'}`,
      wide: true,
    })
    if (dt.proposed_probation_end && dt.conclusion === '延长') {
      rows.push({ label: '建议新到期日', value: dt.proposed_probation_end })
    }
  }
  rows.push({ label: 'HR 附注', value: dt.hr_note || '无', wide: true })
  rows.push({ label: '发起日期', value: dt.created_at?.slice(0, 10) || '—' })
  if (dt.probation_end) rows.push({ label: '转正到期日', value: dt.probation_end.slice(0, 10) })

  return (
    <dl className={styles.facts}>
      {rows.map((row) => (
        <div key={row.label} className={row.wide ? `${styles.fact} ${styles.factWide}` : styles.fact}>
          <dt className={styles.factLabel}>{row.label}</dt>
          <dd className={styles.factValue}>{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}
