'use client'

// 系统配置 →「转正与合同到期提醒」：两类定时提醒的接收人、开关、提前天数。
// 配置存后端 system_settings KV（hr_reminder.contract_expiry.* 与旧键
// probation_reminder.open_ids），定时任务每天运行前读取：
// 转正提醒 09:00（提前 7 天固定）、劳动合同到期提醒 09:10（提前天数可配，缺省 50）。
// 接收人按「姓名」保存，发送时由后端解析成 open_id（同名多人不发送）——所以提供「发送测试」
// 让配置的人能确认卡片确实送得到。

import { useEffect, useState } from 'react'
import { App, Button, Form, Spin, Switch } from 'antd'
import { getSystemSettings, updateSystemSettings } from '@/actions/hr'
import { NumberField } from './fields'
import ReceiverSelect from './ReceiverSelect'
import SettingsSection from './SettingsSection'
import { RulePanel, TestButton, useReminderTest } from './RulePanel'
import styles from './settings.module.css'

interface ReminderFormValues {
  /** 存姓名（后端发送时解析为 open_id）；也允许直接粘贴 open_id */
  probation_receivers: string[]
  contract_enabled: boolean
  contract_days_ahead: number | null
  contract_receivers: string[]
}

const DEFAULT_CONTRACT_DAYS_AHEAD = 50
const splitReceivers = (v: string) => v.split(',').map(s => s.trim()).filter(Boolean)

export default function ReminderSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<ReminderFormValues>()
  // 配置取回后再挂载表单并用 initialValues 回填：
  // 加载期间 Form 还没挂载就 setFieldsValue，控制台会报「useForm 实例未连接到任何 Form」
  const [initial, setInitial] = useState<ReminderFormValues | null>(null)
  const [saving, setSaving] = useState(false)
  const { testingKind, test } = useReminderTest()
  // 规则卡片上写的「提前几天」跟着输入框走，改了数字说明不滞后
  const contractDaysAhead = Form.useWatch('contract_days_ahead', form) ?? DEFAULT_CONTRACT_DAYS_AHEAD

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const res = await getSystemSettings()
        if (cancelled) return
        const kv = (res.data || {}) as Record<string, unknown>
        const str = (k: string) => (typeof kv[k] === 'string' ? (kv[k] as string) : '')
        const days = parseInt(str('hr_reminder.contract_expiry.days_ahead'), 10)
        setInitial({
          probation_receivers: splitReceivers(str('probation_reminder.open_ids')),
          contract_enabled: str('hr_reminder.contract_expiry.enabled') !== 'false',
          contract_days_ahead: Number.isFinite(days) && days > 0 ? days : DEFAULT_CONTRACT_DAYS_AHEAD,
          contract_receivers: splitReceivers(str('hr_reminder.contract_expiry.open_ids')),
        })
      } catch (e: unknown) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载提醒配置失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleSave = async (values: ReminderFormValues) => {
    setSaving(true)
    try {
      await updateSystemSettings({
        // 存储格式保持「逗号分隔的姓名/open_id」，与定时任务读取口径一致
        'probation_reminder.open_ids': (values.probation_receivers || []).join(','),
        'hr_reminder.contract_expiry.enabled': values.contract_enabled ? 'true' : 'false',
        // 天数清空了就存缺省值，不让一个空值把提醒窗口变成 0 天
        'hr_reminder.contract_expiry.days_ahead': String(values.contract_days_ahead ?? DEFAULT_CONTRACT_DAYS_AHEAD),
        'hr_reminder.contract_expiry.open_ids': (values.contract_receivers || []).join(','),
      })
      message.success('提醒配置已保存（次日定时任务生效）')
    } catch (e: unknown) {
      message.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <SettingsSection
      title="转正与合同到期提醒"
      description="每天定时通过飞书卡片提醒接收人：哪些员工即将转正、哪些劳动合同即将到期。接收人留空则不推送；保存前可先「发送测试」确认卡片送得到。"
    >
      {!initial ? (
        <div className={`${styles.panel} ${styles.emptyHint}`}>
          <Spin size="small" /> 正在加载提醒配置…
        </div>
      ) : (
        <Form form={form} layout="vertical" initialValues={initial} onFinish={handleSave}>
          <RulePanel title="转正提醒" meta="每天 09:00 · 试用期到期前 7 天">
            <Form.Item
              name="probation_receivers"
              label="接收人"
              extra="同名多人的员工无法按姓名定位，系统不会发送；可改填其 open_id"
            >
              <ReceiverSelect />
            </Form.Item>
            <TestButton
              loading={testingKind === 'probation'}
              onClick={() => void test('probation', '转正提醒', form.getFieldValue('probation_receivers') || [])}
            />
          </RulePanel>

          <RulePanel
            title="劳动合同到期提醒"
            meta={`每天 09:10 · 合同到期前 ${contractDaysAhead} 天起提醒`}
            extra={(
              <Form.Item name="contract_enabled" valuePropName="checked" noStyle>
                <Switch checkedChildren="启用" unCheckedChildren="停用" aria-label="启用劳动合同到期提醒" />
              </Form.Item>
            )}
          >
            <div className={styles.formGrid}>
              <NumberField
                name="contract_days_ahead"
                label="提前提醒天数"
                unit="天"
                ariaLabel="劳动合同提前提醒天数"
                min={1}
                max={365}
                extra="到期日距今天在这个天数以内（含当天到期）的会列进提醒；电子合同档案和员工档案的日期不一致时，取今天以后最早的那个"
              />
              <Form.Item
                name="contract_receivers"
                label="接收人"
                extra="在职人员都会提醒：有电子合同的看档案里最新的一份，没有电子 PDF 劳动合同的按员工档案的「合同期」；续签后录入新合同就不再提醒"
              >
                <ReceiverSelect />
              </Form.Item>
            </div>
            <TestButton
              loading={testingKind === 'contract_expiry'}
              onClick={() => void test('contract_expiry', '劳动合同到期提醒', form.getFieldValue('contract_receivers') || [])}
            />
          </RulePanel>

          <div className={styles.footer}>
            <Button type="primary" htmlType="submit" loading={saving}>保存配置</Button>
          </div>
        </Form>
      )}
    </SettingsSection>
  )
}
