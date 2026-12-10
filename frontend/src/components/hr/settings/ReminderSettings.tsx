'use client'

// 系统配置 →「转正提醒」：定时提醒的接收人。
// 配置存后端 system_settings KV（probation_reminder.open_ids），定时任务每天运行前读取：
// 转正提醒 09:00（提前 7 天固定）。
// 接收人按「姓名」保存，发送时由后端解析成 open_id（同名多人不发送）——所以提供「发送测试」
// 让配置的人能确认卡片确实送得到。

import { useEffect, useState } from 'react'
import { App, Button, Form, Spin } from 'antd'
import { getSystemSettings, updateSystemSettings } from '@/actions/hr'
import ReceiverSelect from './ReceiverSelect'
import SettingsSection from './SettingsSection'
import { RulePanel, TestButton, useReminderTest } from './RulePanel'
import styles from './settings.module.css'

interface ReminderFormValues {
  /** 存姓名（后端发送时解析为 open_id）；也允许直接粘贴 open_id */
  probation_receivers: string[]
}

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
        setInitial({ probation_receivers: splitReceivers(str('probation_reminder.open_ids')) })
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
      title="转正提醒"
      description="每天定时通过飞书卡片提醒接收人：哪些员工即将转正。接收人留空则不推送；保存前可先「发送测试」确认卡片送得到。劳动合同到期不再推送提醒，只在劳动合同档案的列表里提示。"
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

          <div className={styles.footer}>
            <Button type="primary" htmlType="submit" loading={saving}>保存配置</Button>
          </div>
        </Form>
      )}
    </SettingsSection>
  )
}
