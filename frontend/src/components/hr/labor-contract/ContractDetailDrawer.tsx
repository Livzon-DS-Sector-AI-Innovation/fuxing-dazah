'use client'

// 合同详情抽屉，自上而下按办事员要看的顺序排：
// ①「下一步」办理面板（当前环节的动作都在这里）→ ② 六步进度（后端按状态推导）→ ③ 合同信息 →
// ④ 电子档案（扫描件版本 / 调阅留痕）→ ⑤ 历次合同 → ⑥ 通知留痕。
// 办理续签后直接切到新合同，把「盖章 → 领取 → 归档」串下去（员工领取合同即签收，
// 系统只在公司内网可达，没有领取后的线上签字）；
// 部门不同意续签 / 到期未续签的，在这里直接为员工发起离职办理。

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, App, Button, Drawer, Dropdown, Input, Modal, Popconfirm, Space, Spin, Steps, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DownOutlined } from '@ant-design/icons'
import {
  decideLaborContract,
  deliverLaborContract,
  fetchLaborContractDetail,
  reAnnounceLaborContract,
  resendLaborContractNotice,
  stampLaborContract,
  terminateLaborContract,
  transferLaborContractToOffboarding,
} from '@/actions/hr'
import type { ContractNotice, LaborContract, LaborContractDetail } from '@/types/hr'
import { noticeKindLabel, noticeStatusMeta, rowNextAction, toStepItems } from '@/lib/hr'
import { formatDateTime } from '@/lib/hr/format'
import EmployeeAvatar from '../employee/EmployeeAvatar'
import ContractFormModal from './ContractFormModal'
import ContractArchivePanel, { type ContractArchivePanelHandle } from './ContractArchivePanel'
import { ArchiveStatusTag, ContractStatusTag, ToneTag } from './ContractCells'
import styles from './laborContract.module.css'

interface Props {
  contractId: string | null
  canManage: boolean
  /** 有「部门续签审批」权限：部门负责人只凭它就能登记同意 / 不同意 */
  canApprove?: boolean
  onClose: () => void
  onChanged: () => void
}

/** 后端返回的是带 +00:00 的 UTC 时间串：按本地时区格式化（此前直接截取显示的是 UTC，差 8 小时） */
function fmtTime(iso?: string | null): string {
  return iso ? formatDateTime(iso) : '—'
}

const DECIDABLE_STATUSES = ['active', 'pending_renewal', 'renewing', 'expired_unrenewed']
const DONE_STATUSES = ['superseded', 'terminated']

/** 抽屉里的小节标题（统一 14px / 600） */
function SectionTitle({ children }: { children: ReactNode }) {
  return <h3 className={`${styles.sectionTitle} m-0`}>{children}</h3>
}

/** 「办理续签」按钮：部门还没登记同意时是灰的，鼠标放上去说明为什么
 *  （禁用状态的按钮收不到鼠标事件，提示挂在包着它的一层上） */
function RenewButton({ size, disabled, locked, onClick }: {
  size?: 'small' | 'middle'
  disabled: boolean
  /** 部门还没同意续签 */
  locked: boolean
  onClick: () => void
}) {
  const button = (
    <Button type={size === 'small' ? 'default' : 'primary'} size={size} disabled={disabled} onClick={onClick}>
      办理续签
    </Button>
  )
  if (!locked) return button
  return (
    <Tooltip title="先登记部门同意续签，才能办理续签">
      <span className="inline-flex">{button}</span>
    </Tooltip>
  )
}

export default function ContractDetailDrawer({ contractId, canManage, canApprove = false, onClose, onChanged }: Props) {
  const { message } = App.useApp()
  const router = useRouter()
  const [detail, setDetail] = useState<LaborContractDetail | null>(null)
  const [acting, setActing] = useState(false)
  const [renewOpen, setRenewOpen] = useState(false)
  const [editOpen, setEditOpen] = useState(false)
  const [terminateOpen, setTerminateOpen] = useState(false)
  const [terminateReason, setTerminateReason] = useState('')
  // 不同意续签 / 到期未续签之后：提醒 HR 给员工办离职，发起成功后给直达入口
  const [handoff, setHandoff] = useState<{ contractId: string; caseId?: string; caseNo?: string } | null>(null)
  // 续签后在抽屉内切到新合同：记下「从哪张切到了哪张」，外层关掉或换成别的合同时自然失效
  const [switched, setSwitched] = useState<{ from: string; to: string } | null>(null)
  // 电子档案区：待归档时「下一步」面板直接打开它的上传弹窗
  const archiveRef = useRef<ContractArchivePanelHandle>(null)

  const currentId = contractId && switched?.from === contractId ? switched.to : contractId

  // 打开 / 切换合同时加载：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    if (!currentId) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchLaborContractDetail(currentId)
        if (!cancelled) setDetail(r.data)
      } catch (e) {
        if (cancelled) return
        message.error(e instanceof Error ? e.message : '加载合同详情失败')
        onClose()
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentId])

  // 事件驱动的刷新（流转动作 / 续签 / 编辑 / 归档之后）
  const load = useCallback(async (id: string) => {
    try {
      const r = await fetchLaborContractDetail(id)
      setDetail(r.data)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '加载合同详情失败')
    }
  }, [message])

  /** 执行一个流转动作 → 刷详情 + 通知台账刷新；失败弹错不中断 */
  const act = async (fn: () => Promise<unknown>, successText: string, after?: () => void) => {
    if (!currentId) return
    setActing(true)
    try {
      await fn()
      message.success(successText)
      after?.()
      await load(currentId)
      onChanged()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '操作失败')
    } finally {
      setActing(false)
    }
  }

  // 只展示当前请求的那份合同：抽屉关掉或切到另一份时，旧详情不顶替（不必在 effect 里清状态）
  const c = detail && detail.id === currentId ? detail : null
  const canDecide = !!c && (canManage || canApprove) && DECIDABLE_STATUSES.includes(c.status) && !c.stamped_at
  const feishuApproving = !!c && c.approval_mode === 'feishu' && c.status === 'pending_renewal'
  const canRenew = !!c && canManage && DECIDABLE_STATUSES.includes(c.status) && c.term_type !== 'open' && !c.stamped_at
  const deptAgreed = c?.dept_decision === 'agree'
  const canStamp = !!c && canManage && ['active', 'renewing'].includes(c.status) && !c.stamped_at
  const canDeliver = !!c && canManage && !!c.stamped_at && !c.delivered_at
  const canTerminate = !!c && canManage && !DONE_STATUSES.includes(c.status)
  const canTransfer = !!c && canManage && (
    c.status === 'expired_unrenewed' || (c.status === 'terminated' && c.dept_decision === 'disagree')
  )
  const action = c ? rowNextAction(c) : null
  const live = !!c && !DONE_STATUSES.includes(c.status)
  const editable = !!c && ['active', 'renewing'].includes(c.status)
  const waitingText = (who: string) => <span className={styles.actionPanelHint}>{who}</span>

  /** 重发员工通知（续签通知 / 领取通知） */
  const resend = (kind: 'renew' | 'collect') => {
    if (!c) return Promise.resolve()
    return act(async () => {
      const r = await resendLaborContractNotice(c.id, kind)
      if (r.data.status !== 'sent') {
        message.warning(`通知没有送达：${r.data.error || '原因未知'}`, 8)
      }
    }, '已重发')
  }

  /** 转入离职办理：成功后把办理单编号亮出来，并给「去离职管理继续办理」的入口 */
  const doTransfer = async () => {
    if (!c) return
    setActing(true)
    try {
      const r = await transferLaborContractToOffboarding(c.id)
      setHandoff({ contractId: c.id, caseId: r.data.id, caseNo: r.data.case_no })
      message.success(`已转入离职办理（${r.data.case_no}）`)
      await load(c.id)
      onChanged()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '转入离职办理失败')
    } finally {
      setActing(false)
    }
  }

  /** 部门意见：同意 / 不同意（飞书审批进行中时不提供站内登记） */
  const decideButtons = (primary: boolean) => {
    if (!c) return null
    if (feishuApproving) {
      return (
        <Tooltip title="部门负责人在飞书审批，结果自动回写；不需要在这里操作">
          <Button disabled>飞书审批中</Button>
        </Tooltip>
      )
    }
    return (
      <Space wrap>
        <Popconfirm
          title="部门同意续签？"
          description="登记后进入续签办理，并给员工发续签通知。代部门负责人登记的，系统会记录登记人。"
          okText="同意续签"
          onConfirm={() => void act(() => decideLaborContract(c.id, 'agree'), '已登记：部门同意续签')}
          disabled={acting}
        >
          <Button type={primary ? 'primary' : 'default'} loading={acting}>同意续签</Button>
        </Popconfirm>
        <Popconfirm
          title="部门不同意续签？"
          description="合同将标记终止。登记后可以在这里直接为员工发起离职办理。"
          okText="不同意续签"
          okButtonProps={{ danger: true }}
          cancelText="取消"
          onConfirm={() =>
            void act(
              () => decideLaborContract(c.id, 'disagree'),
              '已登记：部门不同意续签，合同已终止',
              () => setHandoff({ contractId: c.id }),
            )
          }
          disabled={acting}
        >
          <Button danger loading={acting}>不同意续签</Button>
        </Popconfirm>
        {c.renewal_approval_configured && c.status === 'pending_renewal' && (
          <Button disabled={acting} onClick={() => void act(() => reAnnounceLaborContract(c.id), '已重新发起审批')}>
            转飞书审批
          </Button>
        )}
      </Space>
    )
  }

  /** 「下一步」面板里的动作区：有权限给按钮，没权限说明在等谁 */
  const nextBody = (): ReactNode => {
    if (!c || !action) return null
    switch (action.kind) {
      case 'decide':
        return canDecide ? decideButtons(true) : waitingText('等部门负责人给出意见；有「部门续签审批」权限的人才能登记。')
      case 'renew':
        return canRenew ? (
          <RenewButton disabled={acting || !deptAgreed} locked={!deptAgreed} onClick={() => setRenewOpen(true)} />
        ) : waitingText('等 HR 办理（需要「管理劳动合同」权限）。')
      case 'stamp':
        return canStamp ? (
          <Popconfirm
            title="员工已签字、公司已盖章？"
            description="登记后给员工发领取通知。"
            okText="登记已盖章"
            onConfirm={() =>
              void act(async () => {
                const r = await stampLaborContract(c.id)
                if (r.data.notice && r.data.notice.status !== 'sent') {
                  message.warning(`已登记盖章，但领取通知没有送达：${r.data.notice.error || '员工可能没有飞书账号'}`)
                }
              }, '已登记盖章')
            }
            disabled={acting}
          >
            <Button type="primary" loading={acting}>登记已盖章</Button>
          </Popconfirm>
        ) : waitingText('等 HR 办理（需要「管理劳动合同」权限）。')
      case 'deliver':
        return canDeliver ? (
          <Popconfirm
            title="员工已领取合同原件？"
            description="员工到人事办公室领取合同即完成签收，登记后可以上传扫描件归档。"
            okText="登记已领取"
            onConfirm={() => void act(() => deliverLaborContract(c.id), '已登记领取')}
            disabled={acting}
          >
            <Button type="primary" loading={acting}>登记已领取</Button>
          </Popconfirm>
        ) : waitingText('等 HR 办理（需要「管理劳动合同」权限）。')
      case 'archive':
        return (
          <Space wrap>
            <Button type="primary" onClick={() => archiveRef.current?.openUpload()}>
              上传扫描件
            </Button>
            <span className={styles.actionPanelHint}>逐页扫描合并成一份文件，传到下方「电子档案」。</span>
          </Space>
        )
      case 'transfer':
        return canTransfer ? (
          <Space wrap>
            {c.status === 'expired_unrenewed' && canDecide && (
              <Popconfirm
                title="部门同意续签？"
                description="员工留下、补办续签时登记；登记后可以办理续签。"
                okText="同意续签"
                onConfirm={() => void act(() => decideLaborContract(c.id, 'agree'), '已登记：部门同意续签')}
                disabled={acting}
              >
                <Button loading={acting}>部门同意续签</Button>
              </Popconfirm>
            )}
            <Popconfirm
              title="为这位员工发起离职办理？"
              description="合同置为已终止，并在「离职管理」里新建一张办理单，离职日期默认取合同到期日。"
              okText="发起离职办理"
              onConfirm={() => void doTransfer()}
              disabled={acting}
            >
              <Button type="primary" danger loading={acting}>转入离职办理</Button>
            </Popconfirm>
          </Space>
        ) : waitingText('等 HR 处理（转入离职办理需要「管理劳动合同」权限）。')
    }
  }

  const steps = c ? toStepItems(c.progress).map((step) => ({
    key: step.title,
    title: step.title,
    status: step.status,
    disabled: step.disabled,
    // antd 6.6 起条目正文用 content（description 已弃用）：说明和时间分两行
    content: (
      <>
        {step.note && <span className="block">{step.note}</span>}
        {step.time && <span className="block">{step.time}</span>}
      </>
    ),
  })) : []

  const facts: { key: string; label: string; value: ReactNode; wide?: boolean }[] = c ? [
    { key: 'start', label: '起始日', value: c.start_date || '—' },
    { key: 'end', label: '到期日', value: c.end_date || '无固定期限' },
    { key: 'sign', label: '签订日', value: c.sign_date || '—' },
    {
      key: 'decision',
      label: '部门审批',
      value: c.dept_decision
        ? `${c.dept_decision_label || ''}${c.dept_decision_by ? `（${c.dept_decision_by}）` : ''}`
        : c.status === 'pending_renewal' ? `待审批（${c.approval_mode_label || '未发起'}）`
        : c.status === 'expired_unrenewed' ? '还没登记'
        : '—',
    },
    { key: 'stamp', label: '盖章完成', value: fmtTime(c.stamped_at) },
    { key: 'deliver', label: '领取时间', value: fmtTime(c.delivered_at) },
    ...(c.terminated_at ? [{
      key: 'terminated',
      label: '终止',
      value: `${c.terminated_reason || '—'}，${fmtTime(c.terminated_at)}`,
    }] : []),
    ...(c.approval_instance_code ? [{ key: 'instance', label: '飞书审批实例', value: c.approval_instance_code }] : []),
    { key: 'origin', label: '来源', value: c.origin_label || '存量迁移' },
    ...(c.remark ? [{ key: 'remark', label: '备注', value: c.remark, wide: true }] : []),
  ] : []

  const titleNode = c ? (
    <div className={styles.drawerTitle}>
      <EmployeeAvatar name={c.name} avatarUrl={c.avatar_url} size={40} />
      <div className={styles.drawerTitleText}>
        <div className={styles.drawerNameRow}>
          <span className={styles.drawerName}>{c.name}</span>
          <ContractStatusTag status={c.status} label={c.status_label} />
        </div>
        <span className={styles.drawerMeta}>
          {c.seq_label}，期限 {c.term_label}
        </span>
        <span className={styles.drawerMeta}>
          工号 {c.employee_number}，{c.department}{c.position ? ` / ${c.position}` : ''}
        </span>
      </div>
    </div>
  ) : '合同详情'

  const historyColumns: ColumnsType<LaborContract> = [
    {
      title: '合同',
      render: (_, r) => (
        <span className={styles.cellLine}>
          <span className={styles.cellMain}>{r.seq_label}</span>
          <span className={styles.cellCode}>{r.term_label}</span>
        </span>
      ),
    },
    {
      title: '起止',
      render: (_, r) => (
        <span className={styles.cellNum}>{r.start_date || '—'} ~ {r.end_date || '无固定期限'}</span>
      ),
    },
    { title: '状态', width: 124, render: (_, r) => <ContractStatusTag status={r.status} label={r.status_label} /> },
    {
      title: '领取', width: 84,
      render: (_, r) => (r.delivered_at ? <ToneTag tone="done">已领取</ToneTag> : <span className={styles.cellMuted}>—</span>),
    },
    { title: '归档', width: 84, render: (_, r) => <ArchiveStatusTag status={r.archive_status} /> },
  ]

  return (
    <Drawer
      open={!!contractId}
      onClose={onClose}
      size={800}
      title={titleNode}
    >
      <Spin spinning={!!currentId && !c}>
        {c && (
          <div className={styles.drawerBody}>
            {handoff && handoff.contractId === c.id && (
              <Alert
                type={handoff.caseId ? 'success' : 'warning'}
                showIcon
                closable
                onClose={() => setHandoff(null)}
                title={
                  handoff.caseId
                    ? `已转入离职办理：${handoff.caseNo}`
                    : c.status === 'terminated'
                      ? '部门不同意续签，合同已终止。这位员工的离职手续还没发起。'
                      : '合同到期未续签。这位员工的离职手续还没发起。'
                }
                action={
                  handoff.caseId ? (
                    <Button size="small" type="primary" onClick={() => router.push(`/hr/departure?case=${handoff.caseId}`)}>
                      去离职管理继续办理
                    </Button>
                  ) : canTransfer ? (
                    <Popconfirm
                      title="现在为这位员工发起离职办理？"
                      description="在「离职管理」里新建一张办理单，离职日期默认取合同到期日。"
                      okText="发起"
                      onConfirm={() => void doTransfer()}
                    >
                      <Button size="small" type="primary" danger>发起离职办理</Button>
                    </Popconfirm>
                  ) : undefined
                }
              />
            )}

            {live && action && (
              <section
                className={`${styles.actionPanel} ${action.kind === 'transfer' ? styles.actionPanelRisk : ''}`}
                aria-label="下一步"
              >
                <div className={styles.actionPanelHead}>
                  <span className={styles.actionPanelKicker}>下一步</span>
                  <span className={styles.actionPanelTitle}>{action.label}</span>
                </div>
                <p className={styles.actionPanelHint}>{action.hint}</p>
                <div className={styles.actionPanelBody}>{nextBody()}</div>
              </section>
            )}

            <Steps
              className={styles.steps}
              type="dot"
              size="small"
              titlePlacement="vertical"
              classNames={{ itemTitle: styles.stepTitle, itemContent: styles.stepContent }}
              items={steps}
            />

            <section className={styles.section} aria-label="合同信息">
              <div className={styles.sectionHead}>
                <SectionTitle>合同信息</SectionTitle>
                {live && (
                  <div className={styles.sectionActions}>
                    {/* 已登记部门同意、但当前卡在别的环节时，这里也能直接办续签 */}
                    {canRenew && action?.kind !== 'renew' && c.status !== 'active' && (
                      <RenewButton size="small" disabled={acting || !deptAgreed} locked={!deptAgreed}
                        onClick={() => setRenewOpen(true)} />
                    )}
                    {editable && (
                      <Button size="small" disabled={acting} onClick={() => setEditOpen(true)}>编辑</Button>
                    )}
                    {canTerminate && (
                      <Dropdown
                        menu={{
                          items: [
                            {
                              key: 'terminate',
                              label: <span style={{ color: 'var(--color-error)' }}>终止合同</span>,
                              onClick: () => { setTerminateReason(''); setTerminateOpen(true) },
                            },
                          ],
                        }}
                      >
                        <Button size="small" disabled={acting}>
                          更多 <DownOutlined />
                        </Button>
                      </Dropdown>
                    )}
                  </div>
                )}
              </div>

              <dl className={styles.facts}>
                {facts.map((f) => (
                  <div key={f.key} className={`${styles.fact} ${f.wide ? styles.factWide : ''}`}>
                    <dt className={styles.factLabel}>{f.label}</dt>
                    <dd className={`${styles.factValue} m-0`}>{f.value}</dd>
                  </div>
                ))}
              </dl>

              {/* 还没进公告期的在履约合同：要提前续签，先在这里登记部门意见 */}
              {live && canDecide && action?.kind !== 'decide' && c.status === 'active' && (
                <div className={styles.sectionHead}>
                  <span className={styles.sectionMeta}>要提前续签，先登记部门意见</span>
                  {decideButtons(false)}
                </div>
              )}
            </section>

            {/* 电子档案：扫描件版本 / 上传换版 / 原件调阅留痕（能力由后端按数据范围下发） */}
            <ContractArchivePanel
              ref={archiveRef}
              contractId={c.id}
              archiveStatus={c.archive_status}
              canManage={!!c.can_archive}
              canAccessFile={!!c.can_access_file}
              onChanged={() => {
                if (currentId) void load(currentId)
                onChanged()
              }}
            />

            {c.history.length > 1 && (
              <section className={styles.section} aria-label="历次合同">
                <div className={styles.sectionHead}>
                  <SectionTitle>历次合同</SectionTitle>
                  <span className={styles.sectionMeta}>共 {c.history.length} 份，点一行切换</span>
                </div>
                <Table<LaborContract>
                  className={styles.historyTable}
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={[...c.history].reverse()}
                  rowClassName={(r) => (r.id === c.id ? 'ant-table-row-current' : 'cursor-pointer')}
                  onRow={(r) => ({ onClick: () => { if (r.id !== c.id) switchTo(r.id) } })}
                  columns={historyColumns}
                />
              </section>
            )}

            {live && (
              <section className={styles.section} aria-label="通知记录">
                <div className={styles.sectionHead}>
                  <SectionTitle>通知记录</SectionTitle>
                  {canManage && c.status !== 'active' && (
                    <div className={styles.sectionActions}>
                      <Space size={4}>
                        {deptAgreed && !c.stamped_at && (
                          <Button size="small" onClick={() => void resend('renew')}>重发续签通知</Button>
                        )}
                        {!!c.stamped_at && !c.delivered_at && (
                          <Button size="small" onClick={() => void resend('collect')}>重发领取通知</Button>
                        )}
                      </Space>
                    </div>
                  )}
                </div>
                <NoticeList notices={c.notices || []} />
              </section>
            )}
          </div>
        )}
      </Spin>

      {/* 续签办理 / 编辑：期限按签订次数自动带出，仅确认日期；续签成功后切到新合同 */}
      {c && (
        <ContractFormModal
          open={renewOpen}
          mode="renew"
          contract={c}
          onClose={() => setRenewOpen(false)}
          onSaved={(saved) => {
            setRenewOpen(false)
            onChanged()
            if (saved?.id && saved.id !== c.id) {
              message.success(`续签已办理，已切换到新合同（第 ${saved.seq_no} 份）：接着登记盖章、领取`)
              switchTo(saved.id)
            } else {
              void load(c.id)
            }
          }}
        />
      )}
      {c && (
        <ContractFormModal
          open={editOpen}
          mode="edit"
          contract={c}
          onClose={() => setEditOpen(false)}
          onSaved={() => {
            setEditOpen(false)
            void load(c.id)
            onChanged()
          }}
        />
      )}

      {/* 终止：原因写台账 */}
      <Modal
        open={terminateOpen}
        title="终止合同"
        okText="确认终止"
        okButtonProps={{ danger: true }}
        confirmLoading={acting}
        onCancel={() => setTerminateOpen(false)}
        onOk={() => {
          if (!c) return
          void act(
            () => terminateLaborContract(c.id, terminateReason.trim() || undefined),
            '合同已终止',
          ).then(() => setTerminateOpen(false))
        }}
      >
        <p className={styles.modalNote}>
          终止原因将写入台账（如：到期未续签、协商解除等）；已离职员工的合同在「离职合同台账」单独保管。
        </p>
        <Input
          placeholder="终止原因（选填）"
          maxLength={100}
          value={terminateReason}
          onChange={(e) => setTerminateReason(e.target.value)}
        />
      </Modal>
    </Drawer>
  )

  /** 抽屉内切到另一份合同（续签后的新合同 / 历次合同） */
  function switchTo(id: string) {
    if (!contractId) return
    setSwitched({ from: contractId, to: id })
    setHandoff(null)
  }
}

/** 通知留痕：每条通知发给谁、是否送达；没送达的说明原因 */
function NoticeList({ notices }: { notices: ContractNotice[] }) {
  if (!notices.length) {
    return <p className={`${styles.archiveHint} m-0`}>还没有发过通知。</p>
  }
  return (
    <div className={styles.noticeList}>
      {notices.slice(0, 8).map((n, idx) => {
        const meta = noticeStatusMeta(n.status)
        return (
          <div key={`${n.kind}-${n.created_at}-${idx}`} className={styles.noticeRow}>
            <span className={styles.noticeTime}>{fmtTime(n.created_at).slice(0, 16)}</span>
            <span className={styles.noticeKind}>{noticeKindLabel(n.kind)}</span>
            <span className={styles.noticeWho}>{n.recipient_name || '—'}</span>
            <ToneTag
              tone={n.status === 'sent' ? 'done' : n.status === 'failed' ? 'risk' : 'neutral'}
            >
              {meta.label}
            </ToneTag>
            {n.status !== 'sent' && n.error_message && (
              <Tooltip title={n.error_message}>
                <span className={styles.noticeError}>{n.error_message}</span>
              </Tooltip>
            )}
          </div>
        )
      })}
      {notices.length > 8 && (
        <div className={`px-3 py-1.5 text-[12px] text-[var(--color-steel)]`}>仅显示最近 8 条</div>
      )}
    </div>
  )
}
