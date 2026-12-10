'use client'

// 「发送测试」的共用逻辑与提醒规则卡片的外壳：
// 发一张测试卡片，把「送得到 / 无法解析 / 发送失败」如实告诉配置的人。
// 转正与合同到期提醒、离职办理两个分区共用。

import { useState, type ReactNode } from 'react'
import { Alert, App, Button } from 'antd'
import { SendOutlined } from '@ant-design/icons'
import { sendReminderTest } from '@/actions/hr'
import styles from './settings.module.css'

export type ReminderTestKind = 'probation' | 'contract_expiry' | 'offboarding_lead' | 'offboarding_clearance_due'

export function useReminderTest() {
  const { message, modal } = App.useApp()
  const [testingKind, setTestingKind] = useState<ReminderTestKind | null>(null)

  const test = async (kind: ReminderTestKind, label: string, receivers: string[]) => {
    if (!receivers.length) {
      message.warning('请先选择这一项的接收人')
      return
    }
    setTestingKind(kind)
    try {
      const res = await sendReminderTest({ kind, receivers })
      const d = res.data
      modal.info({
        title: `「${label}」测试消息已发送`,
        width: 520,
        content: (
          <div className="space-y-2">
            <div>已送达 <b>{d.sent}</b> 位接收人，请对方查看飞书。</div>
            {d.unresolved.length > 0 && (
              <Alert
                type="warning" showIcon
                title={`${d.unresolved.length} 位接收人无法解析，不会收到提醒`}
                description={`无法解析：${d.unresolved.join('、')}。常见原因：同名多人、姓名写错、或对方从未登录过系统。可改为填写其 open_id。`}
              />
            )}
            {d.failed.length > 0 && (
              <Alert
                type="error" showIcon
                title={`${d.failed.length} 位接收人发送失败`}
                description={d.failed.map(f => `${f.receiver}：${f.error}`).join('；')}
              />
            )}
            {d.sent > 0 && d.unresolved.length === 0 && d.failed.length === 0 && (
              <div className="text-[var(--color-steel)]">配置无误，正式提醒会按设定时间自动发送。</div>
            )}
          </div>
        ),
      })
    } catch (e: unknown) {
      message.error(e instanceof Error ? e.message : '发送测试消息失败')
    } finally {
      setTestingKind(null)
    }
  }

  return { testingKind, test }
}

/** 一条提醒规则一张卡片：标题 + 运行时间，右侧可放启用开关 */
export function RulePanel({ title, meta, extra, children }: {
  title: string
  meta: ReactNode
  extra?: ReactNode
  children: ReactNode
}) {
  return (
    <div className={styles.panel}>
      <div className={styles.panelHead}>
        <div className={styles.panelHeadText}>
          <h3 className={styles.panelTitle}>{title}</h3>
          <p className={styles.panelMeta}>{meta}</p>
        </div>
        {extra && <div className={styles.panelActions}>{extra}</div>}
      </div>
      {children}
    </div>
  )
}

/** 紧跟在「接收人」下面的发送测试按钮 */
export function TestButton({ loading, onClick }: { loading: boolean; onClick: () => void }) {
  return (
    <div className={styles.fieldActions}>
      <Button icon={<SendOutlined />} loading={loading} onClick={onClick}>发送测试</Button>
    </div>
  )
}
