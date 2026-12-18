'use client'

// 合同详情抽屉：① 合同信息（签订次数、期限、起止日期）→ ② 扫描件（历次归档 / 上传替换 / 原件调阅留痕）
// → ③ 签收确认（仅在职劳动合同台账）→ ④ 这位员工的历次合同。
// 合同行本身不做流转：这里能做的是改正档案信息、删除录错的合同、上传扫描件、发送签收确认；「合同状态」只读展示，
// 发起续签、终止、撤销都在台账的「操作」列。劳动合同档案页与离职合同台账共用。

import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { App, Button, Drawer, Spin, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { deleteLaborContract, fetchLaborContractDetail } from '@/actions/hr'
import { contractExpiryNote } from '@/lib/hr'
import type { LaborContract, LaborContractDetail } from '@/types/hr'
import EmployeeAvatar from '../employee/EmployeeAvatar'
import ContractFormModal from './ContractFormModal'
import ContractArchivePanel from './ContractArchivePanel'
import ContractReceiptPanel from './ContractReceiptPanel'
import { confirmAsync } from './confirm'
import { ArchiveStatusTag, ToneTag } from './ContractCells'
import { ContractStatusBadge } from './ContractStatusBadge'
import styles from './laborContract.module.css'

interface Props {
  contractId: string | null
  /** 有「管理劳动合同」权限：可编辑 / 删除（扫描件上传另由后端按数据范围下发） */
  canManage: boolean
  /** 显示「签收确认」区：在职劳动合同台账打开；离职合同台账不开（离职人员不能再发） */
  allowReceipt?: boolean
  onClose: () => void
  onChanged: () => void
}

/** 抽屉里的小节标题（统一 14px / 600） */
function SectionTitle({ children }: { children: ReactNode }) {
  return <h3 className={`${styles.sectionTitle} m-0`}>{children}</h3>
}

export default function ContractDetailDrawer({ contractId, canManage, allowReceipt = false, onClose, onChanged }: Props) {
  const { message, modal } = App.useApp()
  const [detail, setDetail] = useState<LaborContractDetail | null>(null)
  const [editOpen, setEditOpen] = useState(false)
  // 在抽屉内切到历次合同里的另一份：记下「从哪张切到了哪张」，外层关掉或换成别的合同时自然失效
  const [switched, setSwitched] = useState<{ from: string; to: string } | null>(null)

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

  // 事件驱动的刷新（编辑 / 归档之后）
  const load = useCallback(async (id: string) => {
    try {
      const r = await fetchLaborContractDetail(id)
      setDetail(r.data)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '加载合同详情失败')
    }
  }, [message])

  // 只展示当前请求的那份合同：抽屉关掉或切到另一份时，旧详情不顶替（不必在 effect 里清状态）
  const c = detail && detail.id === currentId ? detail : null

  const expiry = c ? contractExpiryNote(c) : null

  const facts: { key: string; label: string; value: ReactNode; wide?: boolean }[] = c ? [
    { key: 'seq', label: '签订次数', value: c.seq_label },
    { key: 'term', label: '合同期限', value: c.term_label },
    { key: 'start', label: '起始日', value: c.start_date || '—' },
    {
      key: 'end',
      label: '到期日',
      value: (
        <span className={styles.cellLine}>
          <span>{c.end_date || '无固定期限'}</span>
          {expiry && <ToneTag tone={expiry.tone}>{expiry.text}</ToneTag>}
        </span>
      ),
    },
    { key: 'sign', label: '签订日', value: c.sign_date || '—' },
    // 合同状态只在每人最新的一份上有、且只下发给 HR：没有就不显示这一行
    ...(c.contract_status
      ? [{ key: 'status', label: '合同状态', value: <ContractStatusBadge row={c} note /> }]
      : []),
    ...(c.position ? [{ key: 'position', label: '岗位', value: c.position }] : []),
    { key: 'origin', label: '来源', value: c.origin_label || '离职台账建档' },
    ...(c.remark ? [{ key: 'remark', label: '备注', value: c.remark, wide: true }] : []),
  ] : []

  const titleNode = c ? (
    <div className={styles.drawerTitle}>
      <EmployeeAvatar name={c.name} avatarUrl={c.avatar_url} size={40} />
      <div className={styles.drawerTitleText}>
        <span className={styles.drawerName}>{c.name}</span>
        <span className={styles.drawerMeta}>
          工号 {c.employee_number}，{c.department}{c.position ? ` / ${c.position}` : ''}
        </span>
        <span className={styles.drawerMeta}>
          {c.seq_label}，期限 {c.term_label}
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
    {
      title: '签订日', width: 112,
      render: (_, r) => (r.sign_date ? <span className={styles.cellNum}>{r.sign_date}</span> : <span className={styles.cellMuted}>—</span>),
    },
    { title: '扫描件', width: 92, render: (_, r) => <ArchiveStatusTag status={r.archive_status} /> },
  ]

  /** 抽屉内切到另一份合同（历次合同） */
  function switchTo(id: string) {
    if (!contractId) return
    setSwitched({ from: contractId, to: id })
  }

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
            <section className={styles.section} aria-label="合同信息">
              <div className={styles.sectionHead}>
                <SectionTitle>合同信息</SectionTitle>
                {canManage && (
                  <div className={styles.sectionActions}>
                    <Button size="small" onClick={() => setEditOpen(true)}>编辑</Button>
                    <Button size="small" danger onClick={() => void handleDelete(c)}>删除</Button>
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
            </section>

            {/* 扫描件：历次归档 / 上传替换 / 原件调阅留痕（能力由后端按数据范围下发） */}
            {c.id && (
              <ContractArchivePanel
                contractId={c.id}
                archiveStatus={c.archive_status}
                canManage={!!c.can_archive}
                canAccessFile={!!c.can_access_file}
                onChanged={() => {
                  if (currentId) void load(currentId)
                  onChanged()
                }}
              />
            )}

            {/* 签收确认：员工签完纸质合同后请其在线确认已收到合同（仅 HR 可见；发送另需管理权限，把关在后端） */}
            {c.id && allowReceipt && c.can_archive && (
              <ContractReceiptPanel
                contractId={c.id}
                employeeName={c.name}
                canManage={canManage}
                archiveUploadedAt={c.archive_uploaded_at}
              />
            )}

            {c.history.length > 1 && (
              <section className={styles.section} aria-label="历次合同">
                <div className={styles.sectionHead}>
                  <SectionTitle>历次合同</SectionTitle>
                  <span className={styles.sectionMeta}>共 {c.history.length} 份，点一行切换</span>
                </div>
                <Table<LaborContract>
                  className={styles.historyTable}
                  rowKey={(r) => r.id ?? `history:${r.employee_number}:${r.seq_no}`}
                  size="small"
                  pagination={false}
                  dataSource={[...c.history].reverse()}
                  rowClassName={(r) => (r.id === c.id ? 'ant-table-row-current' : 'cursor-pointer')}
                  onRow={(r) => ({ onClick: () => { if (r.id && r.id !== c.id) switchTo(r.id) } })}
                  columns={historyColumns}
                />
              </section>
            )}
          </div>
        )}
      </Spin>

      {c?.id && (
        <ContractFormModal
          open={editOpen}
          mode="edit"
          contract={c}
          onClose={() => setEditOpen(false)}
          onSaved={() => {
            setEditOpen(false)
            if (c.id) void load(c.id)
            onChanged()
          }}
        />
      )}
    </Drawer>
  )

  /** 删除录错的合同：合同行与扫描件一起软删（后台仍可找回），腾出的签订次数可以重新录入 */
  async function handleDelete(contract: LaborContractDetail) {
    const contractId = contract.id
    if (!contractId) return
    confirmAsync(modal, {
      title: `删除 ${contract.name} 的这份合同？`,
      content: `${contract.seq_label}（${contract.start_date || '—'} 起）的档案信息和扫描件会一并删除；之后这次签订可以重新录入。`,
      okText: '删除',
      okButtonProps: { danger: true },
      onOk: async () => {
        const r = await deleteLaborContract(contractId)
        if (!r.ok) {
          message.error(r.error)
          return
        }
        message.success('合同已删除')
        onClose()
        onChanged()
      },
    })
  }
}
