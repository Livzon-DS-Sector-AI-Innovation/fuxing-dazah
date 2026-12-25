'use client'

// 合同签收确认区：员工线下签完纸质合同后，HR 在这里发起在线签字，请员工确认已收到合同。
// 签署页上给员工看的是当前归档的扫描件，所以必须先归档才能发；签署链接只经飞书卡片发给员工本人。
// 状态（未发送 / 待签署 / 已签收 / 已过期 / 已撤销）、能不能发和历次记录都由后端按签字记录现算下发，
// 打开详情时顺手向签字服务刷新——这里只负责展示，把关在后端端点。
// 撤销不在这里办：发起人在顶栏「我发起的签字」里撤，这里只显示结果（已撤销后可以重新发送）。

import { useEffect, useState } from 'react'
import { App, Button, Image, Spin, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { SendOutlined } from '@ant-design/icons'
import {
  fetchContractReceipt,
  fetchContractReceiptSignature,
  sendContractReceipt,
} from '@/lib/api/hr'
import { formatDateTime } from '@/lib/hr/format'
import type { ContractReceipt, ContractReceiptRecord, ContractReceiptStatus } from '@/types/hr'
import { ToneTag, type Tone } from './ContractCells'
import { confirmAsync } from './confirm'
import styles from './laborContract.module.css'

const STATUS_TONE: Record<ContractReceiptStatus, Tone> = {
  none: 'neutral',
  pending: 'progress',
  signed: 'done',
  expired: 'history',
  revoked: 'warning',
}

const RECORD_TONE: Record<ContractReceiptRecord['status'], Tone> = {
  pending: 'progress',
  signed: 'done',
  expired: 'history',
  revoked: 'warning',
}

/** 签署时的设备校验结论：陌生设备值得人工核实，用风险色 */
const DEVICE_CHECK: Record<string, { label: string; tone: Tone }> = {
  first_binding: { label: '首次绑定设备', tone: 'progress' },
  matched: { label: '常用设备', tone: 'done' },
  unmatched: { label: '陌生设备', tone: 'risk' },
  unknown: { label: '设备未核对', tone: 'neutral' },
}

/** 后端返回的是带 +00:00 的 UTC 时间串：按本地时区格式化 */
function fmtTime(iso?: string | null): string {
  return iso ? formatDateTime(iso) : '—'
}

interface Props {
  contractId: string
  employeeName: string
  /** 有「管理劳动合同」权限才能发送；查看签收情况不限 */
  canManage: boolean
  /** 最近一次归档时间：扫描件上传 / 替换 / 删除后它会变，借此重新取「能不能发」 */
  archiveUploadedAt: string | null | undefined
}

export default function ContractReceiptPanel({ contractId, employeeName, canManage, archiveUploadedAt }: Props) {
  const { message, modal } = App.useApp()
  const [receipt, setReceipt] = useState<ContractReceipt | null>(null)
  const [loading, setLoading] = useState(true)
  const [sending, setSending] = useState(false)

  // 签收情况加载（挂载 / 归档变化）：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchContractReceipt(contractId)
        if (!cancelled) setReceipt(r.data)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载签收情况失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contractId, archiveUploadedAt])

  /** 发送签收确认：会真的给员工本人发飞书卡片，先确认 */
  const handleSend = () => {
    confirmAsync(modal, {
      title: `给 ${employeeName} 发送签收确认？`,
      content: '将给员工本人发飞书卡片。员工点开链接查看合同扫描件并手写签名，确认已收到合同文本一份；签署链接 7 天内有效。',
      okText: '发送',
      onOk: async () => {
        setSending(true)
        try {
          const r = await sendContractReceipt(contractId)
          setReceipt(r.data)
          message.success(r.message || '已发送')
        } catch (e) {
          message.error(e instanceof Error ? e.message : '发送签收确认失败')
        } finally {
          setSending(false)
        }
      },
    })
  }

  const current = receipt?.current ?? null
  const canResend = receipt?.status === 'none' || receipt?.status === 'expired' || receipt?.status === 'revoked'
  const device = current?.device_check ? DEVICE_CHECK[current.device_check] : undefined

  return (
    <section className={styles.section} aria-label="合同签收确认">
      <div className={styles.sectionHead}>
        <h3 className={`${styles.sectionTitle} m-0`}>签收确认</h3>
        {loading && <Spin size="small" />}
        {receipt && <ToneTag tone={STATUS_TONE[receipt.status]}>{receipt.status_label}</ToneTag>}
        {canManage && receipt && canResend && (
          <div className={styles.sectionActions}>
            {/* 发不出去时按钮置灰；禁用按钮不收鼠标事件，包一层 span 让悬停提示能出来 */}
            <Tooltip title={receipt.can_send ? undefined : receipt.blocked_reason}>
              <span>
                <Button
                  size="small"
                  icon={<SendOutlined />}
                  loading={sending}
                  disabled={!receipt.can_send}
                  onClick={handleSend}
                >
                  {receipt.status === 'none' ? '发送签收确认' : '重新发送'}
                </Button>
              </span>
            </Tooltip>
          </div>
        )}
      </div>

      {!loading && !receipt && (
        <p className={styles.archiveHint}>签收情况加载失败，请关闭合同详情后重试。</p>
      )}

      {receipt?.status === 'none' && (
        <p className={styles.archiveHint}>
          {receipt.can_send
            ? '员工签完纸质合同后点「发送签收确认」：员工会收到飞书卡片，点开链接查看合同扫描件并手写签名，确认已收到合同。'
            : receipt.blocked_reason}
        </p>
      )}

      {(receipt?.status === 'expired' || receipt?.status === 'revoked') && current && (
        <p className={styles.archiveHint}>
          上次发送于 {fmtTime(current.created_at)}，
          {receipt.status === 'revoked' ? '签署链接已撤销' : '链接已过期'}，员工没有签署。
          {receipt.can_send ? '可以重新发送。' : receipt.blocked_reason}
        </p>
      )}

      {receipt?.status === 'pending' && current && (
        <p className={styles.archiveHint}>
          已发送于 {fmtTime(current.created_at)}，链接 {fmtTime(current.expires_at)} 过期。
          {current.opened_count == null
            ? ''
            : current.opened_count > 0
              ? `员工已打开过链接（最近 ${fmtTime(current.last_opened_at)}）。`
              : '员工还没打开链接。'}
        </p>
      )}

      {receipt?.status === 'signed' && current && (
        <>
          <p className={styles.archiveHint}>
            员工已于 {fmtTime(current.signed_at)} 签名确认已收到合同。
            {device && (
              <>
                {' '}设备校验：<ToneTag tone={device.tone}>{device.label}</ToneTag>
              </>
            )}
          </p>
          {current.has_signature && <SignatureImage contractId={contractId} token={current.token} />}
        </>
      )}

      {receipt && receipt.history.length > 1 && <HistoryTable records={receipt.history} />}
    </section>
  )
}

/** 员工的签名图：透明背景 PNG，按「这份合同 + token」取回；点开可放大 */
function SignatureImage({ contractId, token }: { contractId: string; token: string }) {
  const [url, setUrl] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    let objectUrl: string | null = null
    ;(async () => {
      try {
        const blob = await fetchContractReceiptSignature(contractId, token)
        objectUrl = URL.createObjectURL(blob)
        if (!cancelled) setUrl(objectUrl)
      } catch {
        // 签名图取不到就留空：签收状态不受影响
      }
      if (cancelled && objectUrl) URL.revokeObjectURL(objectUrl)
    })()
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [contractId, token])

  if (!url) return null
  return (
    <div className={styles.scanFrame}>
      <Image src={url} alt="员工签收签名" width={280} />
    </div>
  )
}

/** 重发过的话，历次发送记录都列出来 */
function HistoryTable({ records }: { records: ContractReceiptRecord[] }) {
  const columns: ColumnsType<ContractReceiptRecord> = [
    { title: '发送时间', width: 160, render: (_, r) => <span className={styles.cellNum}>{fmtTime(r.created_at)}</span> },
    {
      title: '状态', width: 108,
      render: (_, r) => <ToneTag tone={RECORD_TONE[r.status]}>{r.status_label}</ToneTag>,
    },
    {
      title: '签署时间', width: 160,
      render: (_, r) => (r.signed_at ? <span className={styles.cellNum}>{fmtTime(r.signed_at)}</span> : <span className={styles.cellMuted}>—</span>),
    },
  ]
  return (
    <Table<ContractReceiptRecord>
      rowKey="token"
      size="small"
      pagination={false}
      columns={columns}
      dataSource={records}
    />
  )
}
