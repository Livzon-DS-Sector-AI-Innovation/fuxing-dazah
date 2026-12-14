'use client'

// 档案页「信息收集」页签：给新员工飞书私发信息登记表单，员工提交后在这里核对、采纳或驳回。
// 采纳后写入飞书源表并更新本地档案（下轮同步结果一致）；驳回会带着原因给员工重发填写卡片。
// 列表数据由页面外壳的 useInfoCollections 提供（页签角标共用）。

import { useRef, useState } from 'react'
import {
  Alert, App, Button, Drawer, Empty, Form, Input, Modal, Pagination, Segmented, Select, Spin, Table, Tag, Tooltip,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { CheckOutlined, CloseOutlined, SendOutlined } from '@ant-design/icons'
import type { EmployeeInfoCollectionItem } from '@/types/hr'
import { usePermission } from '@/hooks/usePermission'
import { useDebouncedCallback, useFillHeight } from '@/hooks/hr'
import {
  approveInfoCollection, createInfoCollections, fetchEmployeesAction, rejectInfoCollection,
} from '@/actions/hr'
import { confirmAsync } from '../shared/confirmAsync'
import tableStyles from '../lifecycleTable.module.css'
import EmployeeAvatar from './EmployeeAvatar'
import styles from './employee.module.css'

const STATUS_META: Record<string, { label: string; color: string }> = {
  sent: { label: '待填写', color: 'default' },
  submitted: { label: '待审核', color: 'orange' },
  approved: { label: '已采纳', color: 'green' },
  rejected: { label: '已驳回', color: 'red' },
}

type TabKey = 'submitted' | 'sent' | 'done'

const TAB_LABEL: Record<TabKey, string> = { submitted: '待审核', sent: '待填写', done: '已结束' }

const PAGE_SIZE = 20
const FLEX_COL_MIN = 96

/** 页签角标：等人事审核的份数 */
export function countPendingReviews(items: EmployeeInfoCollectionItem[]): number {
  return items.filter((i) => i.status === 'submitted').length
}

const fmtTime = (value: string | null | undefined) => (value ? value.slice(0, 16).replace('T', ' ') : '—')

interface InfoCollectionWorkspaceProps {
  items: EmployeeInfoCollectionItem[]
  loading: boolean
  reload: () => void
}

export default function InfoCollectionWorkspace({ items, loading, reload }: InfoCollectionWorkspaceProps) {
  const { message, modal } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:profile:update')

  const [tab, setTab] = useState<TabKey>('submitted')
  const [page, setPage] = useState(1)

  // 发起收集
  const [sendOpen, setSendOpen] = useState(false)
  const [sending, setSending] = useState(false)
  const [empOptions, setEmpOptions] = useState<{ value: string; label: string }[]>([])
  const [empSearching, setEmpSearching] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const searchSeq = useRef(0)

  // 对比抽屉 / 驳回弹窗：开关与目标分开存，关闭动画期间内容还在、不会闪成空白
  const [diffOpen, setDiffOpen] = useState(false)
  const [diffItem, setDiffItem] = useState<EmployeeInfoCollectionItem | null>(null)
  const [rejectOpen, setRejectOpen] = useState(false)
  const [rejectForm] = Form.useForm()
  const [rejectTarget, setRejectTarget] = useState<EmployeeInfoCollectionItem | null>(null)
  const [rejecting, setRejecting] = useState(false)

  const { ref: bodyRef, height: bodyHeight } = useFillHeight<HTMLDivElement>('thead')
  const scrollY = bodyHeight >= 140 ? bodyHeight : undefined

  const groups: Record<TabKey, EmployeeInfoCollectionItem[]> = {
    submitted: items.filter(i => i.status === 'submitted'),
    sent: items.filter(i => i.status === 'sent'),
    done: items.filter(i => i.status === 'approved' || i.status === 'rejected'),
  }
  const list = groups[tab]
  // 列表变短（采纳/驳回后 reload）时页码回夹，别停在越界空页上
  const safePage = Math.min(page, Math.max(1, Math.ceil(list.length / PAGE_SIZE)))
  const pageItems = list.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE)

  const searchEmployees = async (keyword: string) => {
    const seq = ++searchSeq.current
    setEmpSearching(true)
    try {
      const d = await fetchEmployeesAction({ status: '在职', keyword, page: 1, page_size: 20 })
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
    setSelectedIds([])
    setSendOpen(true)
    void searchEmployees('')
  }

  const handleSend = async () => {
    if (selectedIds.length === 0) {
      message.warning('请选择员工')
      return
    }
    setSending(true)
    try {
      const r = await createInfoCollections(selectedIds)
      if (r.data?.created > 0) message.success(r.message || `已发送 ${r.data.created} 份`)
      r.data?.skipped?.forEach(s => message.warning(`${s.name || '员工'}：${s.reason}`))
      setSendOpen(false)
      reload()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '发起失败')
    } finally {
      setSending(false)
    }
  }

  const handleApprove = (item: EmployeeInfoCollectionItem) => {
    confirmAsync(modal, {
      title: `采纳 ${item.employee_name} 填写的信息？`,
      content: '将写入飞书源表并更新本地档案，下轮同步结果一致。',
      okText: '采纳',
      onOk: async () => {
        const r = await approveInfoCollection(item.id)
        if (!r.ok) {
          message.error(r.error)
          return
        }
        message.success(r.data.message || '已采纳')
        reload()
      },
    })
  }

  const openReject = (item: EmployeeInfoCollectionItem) => {
    rejectForm.resetFields()
    setRejectTarget(item)
    setRejectOpen(true)
  }

  const handleReject = async () => {
    if (!rejectTarget) return
    let values: { reason?: string }
    try {
      values = await rejectForm.validateFields()
    } catch {
      return
    }
    setRejecting(true)
    try {
      const r = await rejectInfoCollection(rejectTarget.id, values.reason!)
      if (!r.ok) {
        message.error(r.error)
        return
      }
      message.success(r.data.message || '已驳回')
      setRejectOpen(false)
      reload()
    } finally {
      setRejecting(false)
    }
  }

  const columns: TableColumnsType<EmployeeInfoCollectionItem> = [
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
      title: '状态',
      key: 'status',
      width: 96,
      render: (_, r) => {
        const meta = STATUS_META[r.status] || { label: r.status, color: 'default' }
        return <Tag color={meta.color}>{meta.label}</Tag>
      } },
    {
      title: '填写情况',
      key: 'change',
      width: 220,
      render: (_, r) => {
        if (r.status === 'rejected' && r.reject_reason) {
          return <span className={styles.cellError} title={`驳回原因：${r.reject_reason}`}>原因：{r.reject_reason}</span>
        }
        if (r.status === 'submitted') {
          const changed = r.diff.filter(d => d.submitted && d.submitted !== d.current).length
          if (changed > 0) return <span className={styles.cellSecondary}>{changed} 项与档案不同</span>
          return (
            <Tooltip title="员工填写内容与档案现值一致（补空 / 确认）">
              <span className={styles.cellSecondary}>无差异</span>
            </Tooltip>
          )
        }
        if (r.status === 'approved') return <span className={styles.cellSecondary}>已写入档案</span>
        return <span className="text-[var(--color-muted)]">—</span>
      } },
    {
      title: '提交时间',
      key: 'submitted_at',
      width: 150,
      render: (_, r) => (r.submitted_at
        ? <span className={styles.cellSecondary}>{fmtTime(r.submitted_at)}</span>
        : <span className="text-[var(--color-muted)]">—</span>) },
    {
      title: '操作',
      key: 'action',
      width: 200,
      fixed: 'right',
      render: (_, item) => (item.status === 'submitted'
        ? (
          <span className={styles.rowActions}>
            <Button size="small" type="text" onClick={() => { setDiffItem(item); setDiffOpen(true) }}>对比</Button>
            {canManage && (
              <>
                <Button size="small" type="primary" icon={<CheckOutlined />} onClick={() => handleApprove(item)}>采纳</Button>
                <Button size="small" type="text" danger icon={<CloseOutlined />} onClick={() => openReject(item)}>驳回</Button>
              </>
            )}
          </span>
        )
        : (
          <span className={styles.rowActions}>
            <Button size="small" type="text" onClick={() => { setDiffItem(item); setDiffOpen(true) }}>查看</Button>
          </span>
        )) },
  ]
  const scrollX = columns.reduce((sum, col) => sum + (typeof col.width === 'number' ? col.width : FLEX_COL_MIN), 0)

  const diff = diffItem
  const diffChanged = (d: { submitted: string; current: string }) => !!d.submitted && d.submitted !== d.current

  return (
    <div className={styles.view}>
      <p className={styles.viewHint}>
        给新员工飞书私发信息登记表，员工填好后在这里「对比」「采纳」，采纳的内容写回档案源表。
      </p>
      <div className={styles.tableCard}>
        <div className={styles.tableCardBar}>
          <Segmented
            size="small"
            value={tab}
            aria-label="信息收集状态"
            onChange={(v) => { setTab(v as TabKey); setPage(1) }}
            options={(['submitted', 'sent', 'done'] as TabKey[]).map(key => ({
              value: key,
              label: `${TAB_LABEL[key]} ${groups[key].length}`,
            }))}
          />
          <div className={styles.tableCardBarSide}>
            {canManage && (
              <Button size="small" type="primary" icon={<SendOutlined />} onClick={openSend}>
                发起收集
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
                  description={{
                    submitted: '没有待审核的信息',
                    sent: '没有进行中的收集任务',
                    done: '还没有已结束的任务',
                  }[tab]}
                />
              ),
            }}
          />
        </div>
        <div className={styles.tableCardFoot}>
          <span>{loading ? '加载中' : `共 ${list.length} 份`}</span>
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
        title="发起信息收集"
        open={sendOpen}
        onCancel={() => setSendOpen(false)}
        onOk={handleSend}
        okText="发送"
        cancelText="取消"
        confirmLoading={sending}
        okButtonProps={{ disabled: selectedIds.length === 0 }}
        width={520}
      >
        <Form layout="vertical">
          <Form.Item label="发送给">
            <Select
              mode="multiple"
              style={{ width: '100%' }}
              placeholder="搜索并选择员工（姓名 / 工号）"
              aria-label="选择员工"
              showSearch
              filterOption={false}
              onSearch={debouncedSearchEmployees}
              notFoundContent={empSearching ? <Spin size="small" /> : null}
              value={selectedIds}
              onChange={setSelectedIds}
              options={empOptions}
            />
          </Form.Item>
        </Form>
        <p className={styles.callout}>
          将向所选员工飞书私发「新员工信息登记」表单卡片（身份证、联系方式、学历、紧急联系人等 15 项）；
          没绑定飞书账号的员工会被跳过并提示。
        </p>
      </Modal>

      <Modal
        title={rejectTarget ? `驳回 ${rejectTarget.employee_name} 的信息` : '驳回'}
        open={rejectOpen}
        onCancel={() => setRejectOpen(false)}
        onOk={handleReject}
        okText="驳回并通知重填"
        okButtonProps={{ danger: true }}
        cancelText="取消"
        confirmLoading={rejecting}
        width={520}
      >
        <Form form={rejectForm} layout="vertical">
          <Form.Item
            name="reason"
            label="驳回原因"
            extra="会随新的填写卡片发给员工"
            rules={[{ required: true, message: '请填写驳回原因' }, { max: 200, message: '最多 200 字' }]}
          >
            <Input.TextArea rows={3} maxLength={200} placeholder="如：身份证号位数不对，请核对后重新填写" />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        title={diff && (
          <div className={styles.drawerHead}>
            <EmployeeAvatar name={diff.employee_name} size={40} avatarUrl={diff.avatar_url} />
            <div className={styles.drawerHeadText}>
              <div className={styles.drawerHeadName}>{diff.employee_name}</div>
              <div className={styles.drawerHeadMeta}>
                {[diff.employee_number, diff.department, diff.position].filter(Boolean).join(' / ')}
              </div>
            </div>
          </div>
        )}
        extra={diff && <Tag color={(STATUS_META[diff.status] || {}).color}>{(STATUS_META[diff.status] || {}).label}</Tag>}
        size={680}
        open={diffOpen}
        onClose={() => setDiffOpen(false)}
        // 关完再清目标：抽屉滑出动画期间还要显示这一份的对比
        afterOpenChange={(o) => { if (!o) setDiffItem(null) }}
        footer={diff?.status === 'submitted' && canManage && (
          <div className="flex items-center justify-end gap-2">
            <Button danger icon={<CloseOutlined />} onClick={() => { openReject(diff); setDiffOpen(false) }}>驳回</Button>
            <Button type="primary" icon={<CheckOutlined />} onClick={() => { handleApprove(diff); setDiffOpen(false) }}>
              采纳全部填写内容
            </Button>
          </div>
        )}
      >
        {diff && (
          <>
            <dl className={styles.facts}>
              <div className={styles.fact}>
                <dt className={styles.factLabel}>提交时间</dt>
                <dd className={styles.factValue}>{fmtTime(diff.submitted_at)}</dd>
              </div>
              <div className={styles.fact}>
                <dt className={styles.factLabel}>此前驳回</dt>
                <dd className={styles.factValue}>
                  {diff.reject_reason
                    ? <span className="text-[var(--color-error)]">{diff.reject_reason}</span>
                    : <span className={styles.factValueMuted}>无</span>}
                </dd>
              </div>
            </dl>
            <Table
              className={tableStyles.tableLg}
              size="small"
              rowKey="field"
              pagination={false}
              dataSource={diff.diff}
              rowClassName={(d) => (diffChanged(d) ? styles.diffChanged : '')}
              columns={[
                { title: '字段', dataIndex: 'label', width: 140 },
                {
                  title: '档案现值',
                  dataIndex: 'current',
                  render: (v: string) => (v
                    ? <span className={styles.cellSecondary}>{v}</span>
                    : <span className="text-[var(--color-muted)]">（空）</span>),
                },
                {
                  title: '员工填写',
                  dataIndex: 'submitted',
                  render: (v: string) => (v
                    ? <span className="font-medium text-[var(--color-ink)]">{v}</span>
                    : <span className="text-[var(--color-muted)]">（未填）</span>),
                },
              ]}
            />
            {diff.status === 'sent' ? (
              // 还没提交：没有可比的内容，别说成「有差异」
              <p className="mt-3 mb-0 text-[13px] text-[var(--color-slate)]">
                员工还没提交，提交后这里会逐项对比档案现值。
              </p>
            ) : (
              <p className="mt-3 mb-0 text-[13px] text-[var(--color-slate)]">
                <span className={styles.diffLegend} aria-hidden="true" />
                底色标出的是与档案不一致的字段；采纳后全部覆盖写入。
              </p>
            )}
            {diff.status === 'submitted' && diff.diff.every(d => !diffChanged(d)) && (
              <Alert
                style={{ marginTop: 12 }}
                type="info"
                showIcon
                title="员工填写内容与档案现值一致"
                description="没有需要覆盖的字段，可以直接采纳，或驳回让员工补充。"
              />
            )}
          </>
        )}
      </Drawer>
    </div>
  )
}
