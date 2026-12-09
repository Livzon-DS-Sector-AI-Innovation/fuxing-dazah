'use client'

// 系统配置 →「转正与合同到期提醒」：两类定时提醒的接收人、开关、提前天数。
// 配置存后端 system_settings KV（hr_reminder.contract_expiry.* 与旧键
// probation_reminder.open_ids），定时任务每天运行前读取：
// 转正提醒 09:00（提前 7 天固定）、合同到期提醒 09:10（提前天数可配）。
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

const DEFAULT_DAYS_AHEAD = 30
const splitReceivers = (v: string) => v.split(',').map(s => s.trim()).filter(Boolean)

export default function ReminderSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<ReminderFormValues>()
  // 配置取回后再挂载表单并用 initialValues 回填：
  // 加载期间 Form 还没挂载就 setFieldsValue，控制台会报「useForm 实例未连接到任何 Form」
  const [initial, setInitial] = useState<ReminderFormValues | null>(null)
  const [saving, setSaving] = useState(false)
  const { testingKind, test } = useReminderTest()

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
          contract_days_ahead: Number.isFinite(days) && days > 0 ? days : DEFAULT_DAYS_AHEAD,
          contract_receivers: splitReceivers(str('hr_reminder.contract_expiry.open_ids')),
        })
      } catch (e: unknown) {
        message.error(e instanceof Error ? e.message : '加载提醒配置失败')
      }
    })()
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleSave = async (values: ReminderFormValues) => {
    setSaving(true)
    try {
      await updateSystemSettings({
        // 存储格式保持「逗号分隔的姓名/open_id」，与定时任务读取口径一致
        'probation_reminder.open_ids': (values.probation_receivers || []).join(','),
        'hr_reminder.contract_expiry.enabled': values.contract_enabled ? 'true' : 'false',
        'hr_reminder.contract_expiry.days_ahead': String(values.contract_days_ahead ?? DEFAULT_DAYS_AHEAD),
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
      description="每天定时通过飞书卡片提醒接收人：哪些员工即将转正、哪些合同即将到期。接收人留空则不推送；保存前可先「发送测试」确认卡片送得到。"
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
            title="合同到期提醒"
            meta="每天 09:10"
            extra={(
              <Form.Item name="contract_enabled" valuePropName="checked" noStyle>
                <Switch checkedChildren="启用" unCheckedChildren="停用" aria-label="启用合同到期提醒" />
              </Form.Item>
            )}
          >
            <div className={styles.formGrid}>
              <NumberField
                name="contract_days_ahead"
                label="提前提醒天数"
                unit="天"
                ariaLabel="提前提醒天数"
                min={1}
                max={365}
                extra="合同结束日期距今天数在该窗口内（含已过期未续签）时提醒"
              />
              <Form.Item name="contract_receivers" label="接收人">
                <ReceiverSelect />
              </Form.Item>
            </div>
            <TestButton
              loading={testingKind === 'contract'}
              onClick={() => void test('contract', '合同到期提醒', form.getFieldValue('contract_receivers') || [])}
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
