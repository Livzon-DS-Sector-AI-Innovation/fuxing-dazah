/** 在线签字的签署状态：待签署 / 已签署 / 已过期 / 已撤销（待签署且过了有效期按已过期返回） */
export type SignatureStatus = 'pending' | 'signed' | 'expired' | 'revoked'

/** 一条签字发起记录（「我发起的签字」列表的一行）；字段与后端 app/platform/signature/api.py 一致 */
export interface BusinessSignature {
  /** 签字服务上的查询凭证，同时是列表行的键 */
  token: string
  business_type: string
  /** 业务名称：由发起它的业务模块登记；没登记过的业务原样显示类型键 */
  business_label: string
  /** 签署页顶部的标题 */
  title: string
  signer_name: string
  /** 签署人在业务系统里的标识（如工号）；没传则签字服务不做设备校验 */
  signer_id: string | null
  status: SignatureStatus
  created_at: string | null
  expires_at: string
  signed_at: string | null
  /** 签署链接被打开的次数；null = 还没从签字服务刷新到 */
  opened_count: number | null
  last_opened_at: string | null
  /** 签署时的设备校验结论 */
  device_check: string | null
  /** 签署时的设备快照（签字服务给什么就存什么） */
  device_info: Record<string, unknown> | null
  /** 签名图有没有落库（已签署后为 true） */
  has_signature: boolean
}

export const SIGNATURE_STATUS_LABELS: Record<SignatureStatus, string> = {
  pending: '待签署',
  signed: '已签署',
  expired: '已过期',
  revoked: '已撤销',
}

/** 设备校验结论：first_binding 首次签署的设备绑定到签署人名下；unmatched 陌生设备，值得人工核实 */
export const SIGNATURE_DEVICE_CHECK_LABELS: Record<string, string> = {
  first_binding: '首次绑定设备',
  matched: '常用设备',
  unmatched: '陌生设备',
  unknown: '设备未核对',
}
