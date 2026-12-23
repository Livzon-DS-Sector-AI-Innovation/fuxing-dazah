'use client'

// 离职详情抽屉：点台账的行打开。六组事实清单（浅底、标签在上值在下）取代此前五张带边框的表格，
// 整栏在抽屉里滚动，底部的「补开证明 / 签署情况」始终在手边。

import type { ReactNode } from 'react'
import { Button, Drawer } from 'antd'
import dayjs from 'dayjs'
import type { DepartureLedgerRow } from '@/types/hr'
import { ToneTag } from '@/components/hr/labor-contract/ContractCells'
import shared from '@/components/hr/labor-contract/laborContract.module.css'
import {
  CERT_STATUS_LABEL, CERT_STATUS_TONE, certActionLabel, signChannelLabel,
} from './certificateMeta'

function fmtTime(value?: string | null): string {
  // 按本地时区格式化：后端给的是带 +00:00 的 UTC 时间串，直接截取会差 8 小时
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'
}

/** 详情里的一项：空值统一显示「—」（与劳动合同各页一致）；长内容占两格或整行 */
function Fact({ label, value, span }: { label: string; value: ReactNode; span?: 'wide' | 'full' }) {
  const spanClass = span === 'full' ? shared.factFull : span === 'wide' ? shared.factWide : ''
  const text = value === null || value === undefined || value === ''
  return (
    <div className={`${shared.fact} ${spanClass}`}>
      <dt className={shared.factLabel}>{label}</dt>
      <dd className={`${shared.factValue} m-0`}>{text ? '—' : value}</dd>
    </div>
  )
}

function Facts({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className={shared.section} aria-label={title}>
      <h3 className={`${shared.sectionTitle} m-0`}>{title}</h3>
      <dl className={shared.facts}>{children}</dl>
    </section>
  )
}

export default function DepartureDetailDrawer({ open, row, onClose, onCertificate }: {
  open: boolean
  /** 要看详情的台账行；关着的时候可以为空 */
  row: DepartureLedgerRow | null
  onClose: () => void
  /** 底部按钮：从详情接着去补开证明 / 看签署情况 */
  onCertificate: (row: DepartureLedgerRow) => void
}) {
  return (
    <Drawer
      open={open}
      onClose={onClose}
      size={720}
      destroyOnHidden
      title={row && (
        <div className={shared.drawerTitle}>
          <div className={shared.drawerTitleText}>
            <span className={shared.drawerMeta}>离职详情</span>
            <span className={shared.drawerName}>{row.name}</span>
            <span className={shared.drawerMeta}>
              工号 {row.employee_number || '—'}，{row.department || '—'}{row.position ? ` / ${row.position}` : ''}
            </span>
          </div>
        </div>
      )}
      footer={row && (
        <div className="flex justify-end">
          <Button type="primary" onClick={() => onCertificate(row)}>
            {certActionLabel(row.cert_status)}
          </Button>
        </div>
      )}
    >
      {open && row && (
        <div className={shared.drawerBody}>
          <Facts title="基本信息">
            <Fact label="工号" value={row.employee_number} />
            <Fact label="部门" value={row.department} />
            <Fact label="岗位" value={row.position} />
            <Fact label="职务" value={row.duty} />
            <Fact label="职级" value={[row.rank, row.rank_category].filter(Boolean).join(' / ')} />
            <Fact label="性别" value={row.gender} />
            <Fact label="员工性质" value={row.employee_category} />
            <Fact label="统计类别" value={row.status_category} />
          </Facts>

          <Facts title="日期与司龄">
            <Fact label="入职日期" value={row.livo_entry_date} />
            <Fact label="离职日期" value={row.offboarding_date} />
            <Fact label="离职时司龄" value={row.company_tenure_at_leave} />
            <Fact label="参加工作时间" value={row.work_start_date} />
            <Fact label="合同期限" value={row.contract_type} />
            <Fact label="合同起止" value={[row.contract_start_date, row.contract_end_date].filter(Boolean).join(' ~ ')} />
          </Facts>

          <Facts title="离职信息">
            <Fact label="离职类型" value={row.offboarding_type} />
            <Fact
              label="离职原因"
              span="wide"
              value={Array.isArray(row.offboarding_reason) ? row.offboarding_reason.join('、') : row.offboarding_reason}
            />
            <Fact label="任命与岗位调动" value={row.transfer_history} span="full" />
            <Fact label="证书" value={row.certificates} span="full" />
          </Facts>

          <Facts title="证明与签收">
            <Fact
              label="证明状态"
              value={<ToneTag tone={CERT_STATUS_TONE[row.cert_status ?? 'none']}>{row.cert_status_label || CERT_STATUS_LABEL[row.cert_status ?? 'none']}</ToneTag>}
            />
            <Fact label="开具时间" value={fmtTime(row.cert_issued_at)} />
            <Fact label="签收时间" value={fmtTime(row.cert_signed_at)} />
            <Fact label="签收人" value={row.cert_sign_name} />
            {/* 停用线上签字前登记的存量数据没有渠道字段：按有没有签名图区分当面手写 / 纸质登记 */}
            <Fact
              label="签收方式"
              value={signChannelLabel(row.cert_sign_channel) || (row.cert_signed
                ? (row.has_sign_image ? '当面手写签名' : '纸质签收登记')
                : '')}
            />
          </Facts>

          <Facts title="教育背景">
            <Fact label="学历" value={row.education} />
            <Fact label="学位类型" value={row.degree_type} />
            <Fact label="毕业院校" value={row.school} />
            <Fact label="专业" value={row.major} />
            <Fact label="全日制" value={row.classification} />
          </Facts>

          <Facts title="个人与联系（敏感字段按权限脱敏）">
            <Fact label="身份证号" value={row.id_card} />
            <Fact label="身份证有效期" value={row.id_card_expiry} />
            <Fact label="联系电话" value={row.phone} />
            <Fact label="籍贯" value={row.native_place} />
            <Fact label="民族" value={row.ethnicity} />
            <Fact label="户口类型" value={row.household_type} />
            <Fact label="婚姻状况" value={row.marital_status} />
            <Fact label="政治面貌" value={row.political_status} />
            <Fact label="银行卡号" value={row.bank_account} />
            <Fact label="居住地址" value={row.residence_address} span="full" />
            <Fact
              label="紧急联系人"
              span="full"
              value={[
                row.emergency_contact_name,
                row.emergency_contact_relation,
                row.emergency_contact_phone,
              ].filter(Boolean).join(' / ')}
            />
          </Facts>
        </div>
      )}
    </Drawer>
  )
}
