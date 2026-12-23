// 离职证明的状态文案与标签色（台账「证明」列、详情、补开证明抽屉三处同源）。
// 这里只放不依赖界面的映射与拼文案的纯函数，日期格式化由调用方传入。

import type { Tone } from '@/components/hr/labor-contract/ContractCells'
import type { DepartureCertificateRecord, DepartureCertificateStatus, DepartureLedgerRow } from '@/types/hr'

/** 证明状态 → 标签色：未开具是常态用中性色；等员工签是进行中；过期 / 已撤销要重新生成，用警示色；签收完成用完成色 */
export const CERT_STATUS_TONE: Record<DepartureCertificateStatus, Tone> = {
  none: 'neutral',
  issued: 'neutral',
  pending: 'progress',
  signed: 'done',
  expired: 'warning',
  revoked: 'warning',
}

/** 证明状态文案（后端行上带 status_label，这里是取不到时的兜底） */
export const CERT_STATUS_LABEL: Record<DepartureCertificateStatus, string> = {
  none: '未开具',
  issued: '已开具',
  pending: '待签署',
  signed: '已签收',
  expired: '已过期',
  revoked: '已撤销',
}

/** 历次记录里单次发起的状态色 */
export const RECORD_TONE: Record<DepartureCertificateRecord['status'], Tone> = {
  pending: 'progress',
  signed: 'done',
  expired: 'warning',
  revoked: 'warning',
}

/** 签署时的设备校验结论：陌生设备值得人工核实，用风险色 */
export const DEVICE_CHECK: Record<string, { label: string; tone: Tone }> = {
  first_binding: { label: '首次绑定设备', tone: 'progress' },
  matched: { label: '常用设备', tone: 'done' },
  unmatched: { label: '陌生设备', tone: 'risk' },
  unknown: { label: '设备未核对', tone: 'neutral' },
}

/** 签署链接的渠道文案；存量数据里还有停用前的当面手写签名、纸质签收登记、邮件送达 */
export const SIGN_CHANNEL_LABEL: Record<string, string> = {
  online: '在线签字',
  handwriting: '当面手写签名',
  paper: '纸质签收登记',
  mail: '邮件送达',
}

export function signChannelLabel(channel?: string | null): string {
  return (channel && SIGN_CHANNEL_LABEL[channel]) || ''
}

/** 证明入口按状态换说法：没开过 / 过期或已撤销是补开，开过了是看签署情况 */
export function certActionLabel(status?: DepartureCertificateStatus | null): string {
  if (status === 'pending') return '签署链接'
  if (status === 'signed') return '签收情况'
  return '补开证明'
}

/** 台账「证明」列标签下的短注：签了的写签收时间，没签的写开具时间；没有时间就不写 */
export function certNote(
  row: Pick<DepartureLedgerRow, 'cert_status' | 'cert_issued_at' | 'cert_signed_at'>,
  fmt: (iso: string) => string,
): string {
  if (row.cert_status === 'signed') {
    return row.cert_signed_at ? `签收 ${fmt(row.cert_signed_at)}` : ''
  }
  return row.cert_issued_at ? `开具 ${fmt(row.cert_issued_at)}` : ''
}

export interface SignStep {
  title: string
  content: string
  status: 'wait' | 'process' | 'finish' | 'error'
}

/** 签署进度三步：生成证明 → 员工打开链接 → 签名签收。当前停在哪一步，哪一步就是进行中；
 *  过期或已撤销的最后一步标错。打开次数取不到（null）时不断言员工没打开过 */
export function signSteps(
  record: Pick<
    DepartureCertificateRecord,
    'status' | 'created_at' | 'expires_at' | 'signed_at' | 'opened_count' | 'last_opened_at'
  >,
  fmt: (iso: string | null) => string,
): SignStep[] {
  const signed = record.status === 'signed'
  const expired = record.status === 'expired'
  const revoked = record.status === 'revoked'
  const ended = expired || revoked
  const count = record.opened_count
  const opened = signed || (count ?? 0) > 0

  const openedTitle = !opened
    ? revoked ? '未打开链接' : '等待员工打开'
    : count == null ? '已打开链接' : `已打开 ${count} 次`
  const openedStatus: SignStep['status'] = opened ? 'finish' : ended ? 'wait' : 'process'

  let signTitle = '待签收'
  let signContent = ''
  if (signed) {
    signTitle = '已签收'
    signContent = fmt(record.signed_at)
  } else if (ended) {
    signTitle = revoked ? '已撤销' : '已过期'
    signContent = revoked ? '签署链接已撤销' : `${fmt(record.expires_at)} 过期`
  } else {
    signContent = `${fmt(record.expires_at)} 前有效`
  }

  return [
    { title: '已生成证明', content: fmt(record.created_at), status: 'finish' },
    {
      title: openedTitle,
      content: opened && record.last_opened_at ? `最近 ${fmt(record.last_opened_at)}` : '',
      status: openedStatus,
    },
    { title: signTitle, content: signContent, status: signed ? 'finish' : ended ? 'error' : opened ? 'process' : 'wait' },
  ]
}
