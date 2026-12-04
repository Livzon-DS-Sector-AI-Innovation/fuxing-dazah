'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { App, Badge, Button, Card, Descriptions, Drawer, Empty, Form, Modal, Popconfirm, Select, Spin, Tabs, Tag } from 'antd'
import { AuditOutlined, CheckOutlined } from '@ant-design/icons'
import { usePermission } from '@/hooks/usePermission'
import {
  cancelProbationReview, fetchProbationReviews, finalizeProbationReview, notifyProbationStart,
} from '@/actions/hr'
import { fetchEmployeesAction } from '@/actions/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import type { ProbationReviewItem } from '@/types/hr'

const STATUS_META: Record<string, { label: string; color: string }> = {
  pending_step1: { label: '直属上级待评', color: 'processing' },
  pending_step2: { label: '部门经理待审', color: 'processing' },
  pending_step3: { label: '分管领导待审', color: 'processing' },
  pending: { label: '飞书审批中', color: 'processing' },
  extend_pending: { label: '建议延长待HR处理', color: 'warning' },
  effective: { label: '已生效', color: 'success' },
  rejected: { label: '未通过/退回', color: 'red' },
  cancelled: { label: '已取消', color: 'default' },
}

const ACTIVE_STATUSES = ['pending_step1', 'pending_step2', 'pending_step3', 'pending', 'extend_pending']

const CONCLUSION_COLOR: Record<string, string> = { 通过: 'green', 延长: 'orange', 不通过: 'red' }

/** 需要人事动手的进行中状态：第三级已同意待确认生效 / 部门经理建议延长待处理 */
const needsHrAction = (status: string) => status === 'pending_step3' || status === 'extend_pending'

/** 部门经理评估意见的结论标签（飞书流程的补充卡片） */
function ManagerOpinionTag({ item }: { item: ProbationReviewItem }) {
  if (!item.manager_conclusion_label) return null
  return (
    <Tag color={item.manager_conclusion === 'extend' ? 'orange' : 'green'} style={{ fontSize: 10, marginInlineEnd: 4 }}>
      {item.manager_conclusion_label}
    </Tag>
  )
}

/** 转正管理面板：入口按钮 + Drawer（通知员工发起 / 进行中 / 记录 / 处理延长建议） */
export default function ProbationPanel() {
  const { message: msg, modal } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:profile:update')

  const [items, setItems] = useState<ProbationReviewItem[]>([])
  const [loading, setLoading] = useState(true)
  const [activeTab, setActiveTab] = useState('pending')
  const [panelOpen, setPanelOpen] = useState(false)

  // 通知员工发起
  const [sendOpen, setSendOpen] = useState(false)
  const [sending, setSending] = useState(false)
  const [empOptions, setEmpOptions] = useState<{ value: string; label: string }[]>([])
  const [empSearching, setEmpSearching] = useState(false)
  const [sendForm] = Form.useForm()
  const empSeq = useRef(0)

  // 详情
  const [detailTarget, setDetailTarget] = useState<ProbationReviewItem | null>(null)

  // 处理延长建议（飞书审批通过 + 部门经理建议延长）
  const [extendTarget, setExtendTarget] = useState<ProbationReviewItem | null>(null)
  const [resolving, setResolving] = useState(false)

  const load = useCallback(async () => {
    try {
      const r = await fetchProbationReviews()
      setItems(r.data || [])
    } catch { setItems([]) }
    finally { setLoading(false) }
  }, [])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchProbationReviews()
        if (!cancelled) setItems(r.data || [])
      } catch {
        if (!cancelled) setItems([])
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [])

  const searchEmployees = async (keyword: string) => {
    const seq = ++empSeq.current
    setEmpSearching(true)
    try {
      const d = await fetchEmployeesAction({ status: '试用期', keyword, page: 1, page_size: 20 })
      if (seq !== empSeq.current) return
      const raw = (d as { data?: { items?: unknown[] } | unknown[] })?.data
      const list = (Array.isArray(raw) ? raw : (raw as { items?: unknown[] })?.items || []) as Array<{
        id: string; name: string; employee_number?: string; department?: string
      }>
      setEmpOptions(list.map(e => ({
        value: e.id,
        label: `${e.name}（${e.employee_number || ''} · ${e.department || '-'}）`,
      })))
    } catch { /* 静默 */ }
    finally { if (seq === empSeq.current) setEmpSearching(false) }
  }

  // 远程搜索防抖（300ms）；首拉全量（searchEmployees('')）不经防抖直接执行
  const { run: debouncedSearchEmployees } = useDebouncedCallback(searchEmployees, 300)

  const handleSend = async () => {
    const v = await sendForm.validateFields()
    setSending(true)
    try {
      const r = await notifyProbationStart(v.employee_id)
      msg.success(r.message || '已推送转正发起通知')
      setSendOpen(false); sendForm.resetFields(); load()
    } catch (e) { msg.error(e instanceof Error ? e.message : '推送失败') }
    finally { setSending(false) }
  }

  const handleFinalize = (item: ProbationReviewItem) => {
    modal.confirm({
      title: `确认${item.conclusion === '通过' ? '转正生效' : item.conclusion === '延长' ? '延长试用期' : '不通过'} — ${item.employee_name}？`,
      content: item.conclusion === '通过'
        ? '将写入源表「员工性质=正式」，员工状态转为在职（下轮同步口径一致）。'
        : item.conclusion === '延长'
          ? `试用期将延长至 ${item.proposed_probation_end}，到期后需重新发起评估。`
          : '不改动员工状态，请按需走离职流程。',
      okText: '确认',
      onOk: async () => {
        try {
          const r = await finalizeProbationReview(item.id, item.hr_note || undefined)
          msg.success(r.message || '已确认')
          load()
        } catch (e) { msg.error(e instanceof Error ? e.message : '确认失败') }
      },
    })
  }

  /** 延长建议的处理：extend 按建议延长试用期 / approve 不采纳、按通过生效 */
  const resolveExtend = async (action: 'extend' | 'approve') => {
    if (!extendTarget) return
    setResolving(true)
    try {
      const r = await finalizeProbationReview(extendTarget.id, undefined, action)
      msg.success(r.message || '已处理')
      setExtendTarget(null)
      load()
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '处理失败')
    } finally {
      setResolving(false)
    }
  }

  const handleCancel = async (item: ProbationReviewItem) => {
    try {
      const r = await cancelProbationReview(item.id)
      msg.success(r.message || '已取消')
      load()
    } catch (e) { msg.error(e instanceof Error ? e.message : '取消失败') }
  }

  const pending = items.filter(i => ACTIVE_STATUSES.includes(i.status))
  const done = items.filter(i => !ACTIVE_STATUSES.includes(i.status))
  const hrActionCount = pending.filter(i => needsHrAction(i.status)).length

  const renderItem = (item: ProbationReviewItem) => {
    const meta = STATUS_META[item.status] || { label: item.status, color: 'default' }
    // 平台三级流程随时可撤回；飞书流程只有「建议延长待处理」能撤（其余节点在飞书里操作）
    const cancellable = ACTIVE_STATUSES.includes(item.status)
      && (item.source !== 'feishu' || item.status === 'extend_pending')
    return (
      <Card key={item.id} size="small">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <b className="text-sm">{item.employee_name}</b>
            <span className="text-xs text-gray-400">{item.employee_number}</span>
            <span className="text-xs text-gray-500 truncate">{item.department} · {item.position}</span>
            <Tag color={meta.color} style={{ margin: 0 }}>{meta.label}</Tag>
            {item.conclusion && (
              <Tag color={CONCLUSION_COLOR[item.conclusion]} style={{ margin: 0 }}>{item.conclusion}</Tag>
            )}
            {item.days_left != null && ACTIVE_STATUSES.includes(item.status) && (
              <span className={`text-xs ${item.days_left < 0 ? 'text-red-400' : 'text-gray-400'}`}>
                {item.days_left < 0 ? `已过期 ${Math.abs(item.days_left)} 天` : `${item.days_left} 天后到期`}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2 flex-shrink-0">
            <Button size="small" onClick={() => setDetailTarget(item)}>详情</Button>
            {item.status === 'pending_step3' && canManage && (
              <Button size="small" type="primary" icon={<CheckOutlined />} onClick={() => handleFinalize(item)}>
                确认{item.conclusion === '通过' ? '转正' : item.conclusion === '延长' ? '延长' : '结果'}
              </Button>
            )}
            {item.status === 'extend_pending' && canManage && (
              <Button size="small" type="primary" icon={<AuditOutlined />} onClick={() => setExtendTarget(item)}>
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
                <Button size="small" danger>撤回</Button>
              </Popconfirm>
            )}
            {item.source === 'feishu' && item.feishu_url && (
              <Button size="small" href={item.feishu_url} target="_blank" rel="noreferrer">
                打开飞书审批单 ↗
              </Button>
            )}
          </div>
        </div>
        <div className="text-xs text-gray-500 mt-2 pl-0.5 flex flex-wrap items-center gap-x-3 gap-y-1">
          {item.source === 'feishu' ? (
            <span className="text-gray-400">飞书审批 · 当前节点：{item.current_node || '流转中'}</span>
          ) : (<>
          <span className="text-gray-400">①{item.direct_manager_name}</span>
          <span className="text-gray-400">②{item.dept_manager_name || '未配置'}</span>
          <span className="text-gray-400">③{item.leader_name || '未配置'}</span>
          </>)}
          {item.source === 'feishu' && item.manager_opinion ? (
            <span className="min-w-0">
              <span className="text-gray-400">{item.extend_by || '部门经理'}评估：</span>
              <ManagerOpinionTag item={item} />
              <span className="text-gray-600">{item.manager_opinion}</span>
            </span>
          ) : item.comment && (
            <span className="min-w-0">
              <span className="text-gray-400">{item.direct_manager_name}评语：</span>{item.comment}
              {item.conclusion === '延长' && item.proposed_probation_end && (
                <Tag color="orange" style={{ fontSize: 10, margin: '0 0 0 8px' }}>建议新到期日 {item.proposed_probation_end}</Tag>
              )}
            </span>
          )}
        </div>
      </Card>
    )
  }

  const tabItems = [
    {
      key: 'pending',
      label: <Badge count={hrActionCount} size="small" offset={[8, -2]}>
        <span className="px-1">进行中（{pending.length}）</span>
      </Badge>,
      children: loading ? <div className="text-center py-8"><Spin /></div> : pending.length === 0
        ? <Empty description="暂无进行中的转正评估" className="py-6" />
        : <div className="space-y-2">{pending.map(renderItem)}</div>,
    },
    {
      key: 'done',
      label: `已完结（${done.length}）`,
      children: loading ? <div className="text-center py-8"><Spin /></div> : done.length === 0
        ? <Empty description="暂无已完结记录" className="py-6" />
        : <div className="space-y-2">
            {done.slice(0, 30).map(renderItem)}
            {done.length > 30 && (
              <div className="text-xs text-gray-400 text-center py-1">仅显示最近 30 条，共 {done.length} 条</div>
            )}
          </div>,
    },
  ]

  const dt = detailTarget

  return (
    <>
      <Badge count={hrActionCount} size="small" offset={[6, -2]}>
        <Button icon={<AuditOutlined />} onClick={() => setPanelOpen(true)}>转正管理</Button>
      </Badge>

      <Drawer title="试用期转正管理" size={720} open={panelOpen} onClose={() => setPanelOpen(false)}
        extra={canManage && (
          <Button type="primary" size="small" icon={<AuditOutlined />}
            onClick={() => { searchEmployees(''); setSendOpen(true) }}>
            通知发起转正
          </Button>
        )}
      >
        <div className="text-xs text-gray-400 mb-3">
          转正申请由员工本人在飞书审批发起（填写个人总结），系统实时同步审批进度、办结后自动转正生效；
          流转到「部门经理审批」时会给部门经理发评估意见卡，评估意见归入员工档案。
          HR 从这里推送「请发起转正申请」通知给待转正员工；重点岗位的安全考试情况以飞书审批表单为准（系统跟进提醒）。
          试用期时长：一般岗位 3 个月 / 重点岗位 6 个月（系统设置可调）。
        </div>
        <Tabs activeKey={activeTab} onChange={setActiveTab} items={tabItems} />
      </Drawer>

      <Modal title="通知发起转正" open={sendOpen} onCancel={() => { setSendOpen(false); sendForm.resetFields() }}
        onOk={handleSend} okText="推送通知" confirmLoading={sending}>
        <div className="text-xs text-gray-400 mt-1 mb-2">
          推送后员工在飞书工作台「审批 → 发起申请」发起转正申请；审批进度自动同步到这里。
        </div>
        <Form form={sendForm} layout="vertical" className="mt-2">
          <Form.Item name="employee_id" label="试用期员工" rules={[{ required: true, message: '请选择员工' }]}>
            <Select showSearch placeholder="搜索试用期员工（姓名/工号）" filterOption={false}
              onSearch={debouncedSearchEmployees} notFoundContent={empSearching ? <Spin size="small" /> : null}
              options={empOptions} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal title={`处理延长建议 — ${extendTarget?.employee_name || ''}`} open={!!extendTarget}
        onCancel={() => setExtendTarget(null)} width={560}
        footer={[
          <Button key="back" onClick={() => setExtendTarget(null)}>再想想</Button>,
          <Button key="approve" loading={resolving} onClick={() => resolveExtend('approve')}>不采纳，按通过生效</Button>,
          <Button key="extend" type="primary" loading={resolving} disabled={!extendTarget?.extend_to}
            onClick={() => resolveExtend('extend')}>
            按建议延长{extendTarget?.extend_to ? `至 ${extendTarget.extend_to}` : ''}
          </Button>,
        ]}>
        {extendTarget && (
          <div className="space-y-2 text-[13px]">
            <div>
              飞书审批已通过，部门经理 <b>{extendTarget.extend_by || '—'}</b> 建议延长试用期
              {extendTarget.extend_to ? <>至 <b>{extendTarget.extend_to}</b></> : '（未填写日期）'}。
            </div>
            {extendTarget.manager_opinion && (
              <div className="rounded-md bg-[var(--color-bg-gray, #f5f5f5)] px-3 py-2 whitespace-pre-wrap">
                评估意见：{extendTarget.manager_opinion}
              </div>
            )}
            <ul className="list-disc pl-5 text-xs text-gray-500 space-y-1">
              <li>「按建议延长」：写入新的转正到期日，员工继续试用期，到期前系统会再次提醒发起。</li>
              <li>「按通过生效」：不采纳延长建议，员工性质改为正式、状态转为在职。</li>
            </ul>
            {!extendTarget.extend_to && (
              <div className="text-xs text-orange-600">部门经理没有填「延长至」日期，无法按建议延长；请先线下办妥延期手续。</div>
            )}
          </div>
        )}
      </Modal>

      <Drawer title={`评估详情 — ${dt?.employee_name || ''}`} size={560} open={!!dt}
        onClose={() => setDetailTarget(null)}>
        {dt && (
          <Descriptions size="small" column={1} bordered items={[
            { key: 'e', label: '员工', children: `${dt.employee_name}（${dt.employee_number || '-'}）` },
            ...(dt.source === 'feishu'
              ? [
                  { key: 'fs', label: '流程', children: <span>员工飞书原生发起 {dt.current_node ? `· 当前节点：${dt.current_node}` : ''}</span> },
                  ...(dt.feishu_url
                    ? [{ key: 'fu', label: '飞书审批单', children: <a href={dt.feishu_url} target="_blank" rel="noreferrer">打开飞书审批单 ↗</a> }]
                    : []),
                  ...(dt.employee_summary
                    ? [{ key: 'sum', label: '员工个人总结', children: <span style={{ whiteSpace: 'pre-wrap' }}>{dt.employee_summary}</span> }]
                    : []),
                  ...(dt.safety_exam_note
                    ? [{ key: 'safe', label: '安全考试情况', children: dt.safety_exam_note }]
                    : []),
                  { key: 'mo', label: `部门经理评估${dt.extend_by ? `（${dt.extend_by}）` : ''}`, children:
                    dt.manager_opinion
                      ? <span><ManagerOpinionTag item={dt} />{dt.manager_opinion}</span>
                      : dt.extend_requested ? '建议延长试用期（升级前的旧卡片，未填评估意见）' : '未提交评估意见' },
                  ...(dt.extend_requested
                    ? [{ key: 'ext', label: '延长建议', children: dt.extend_to ? `建议延长至 ${dt.extend_to}` : '建议延长（未填日期）' }]
                    : []),
                ]
              : [{ key: 's', label: '状态', children: `${dt.status_label}（当前第 ${dt.current_step} 级）` }]),
            // 三级明细只属于平台卡片流程：飞书流程没有这三步，照搬会显示成「待评估/待审批」的假象
            ...(dt.source !== 'feishu' ? [
              { key: 's1', label: `① 直属上级 ${dt.direct_manager_name}`,
                children: dt.conclusion ? `${dt.conclusion}：${dt.comment || '—'}` : '待评估' },
              { key: 's2', label: `② 部门经理 ${dt.dept_manager_name || '-'}`,
                children: dt.dept_manager_decision
                  ? <span>{dt.dept_manager_decision}{dt.dept_manager_comment ? `：${dt.dept_manager_comment}` : ''}</span>
                  : '待审批' },
              { key: 's3', label: `③ 分管领导 ${dt.leader_name || '-'}`,
                children: dt.leader_decision
                  ? <span>{dt.leader_decision}{dt.leader_comment ? `：${dt.leader_comment}` : ''}</span>
                  : '待审批' },
              ...(dt.proposed_probation_end && dt.conclusion === '延长'
                ? [{ key: 'p', label: '建议新到期日', children: dt.proposed_probation_end }] : []),
            ] : []),
            { key: 'n', label: 'HR 附注', children: dt.hr_note || '无' },
          ]} />
        )}
      </Drawer>
    </>
  )
}
