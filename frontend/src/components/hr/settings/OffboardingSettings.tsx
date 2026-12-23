'use client'

// 系统配置 →「离职办理」：只剩「证明与送达」里的签字确认文案——员工在离职证明签署页上看到、
// 签字确认的那句话。存后端 system_settings 的 hr_offboarding.sign_statement，发起签署时读取；
// 留空用后端的默认文案。读写走通用的 /hr/system-settings KV 接口。

import { useEffect, useState } from 'react'
import { App, Button, Form, Input, Spin } from 'antd'
import { getSystemSettings, updateSystemSettings } from '@/actions/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

const KEYS = { signStatement: 'hr_offboarding.sign_statement' } as const

/** 与后端 settings.STATEMENT_PLACEHOLDERS 同一份：文案里可用的占位符，发起签署时换成这个人的信息 */
const PLACEHOLDERS = ['{姓名}', '{工号}', '{离职日期}']
/** 与后端 DEFAULT_SIGN_STATEMENT 一致：输入框的占位提示就是它 */
const DEFAULT_STATEMENT =
  '本人{姓名}（工号 {工号}）已收到公司出具的《解除劳动关系证明》（离职日期 {离职日期}），特此签字确认。'
/** 示例值：让配置的人直观看到占位符替换后的样子 */
const SAMPLE: Record<string, string> = {
  '{姓名}': '张梅梅',
  '{工号}': '10086',
  '{离职日期}': '2026年12月20日',
}

interface FormValues {
  sign_statement: string
}

/** 和后端一样逐个占位符替换：文案里写了别的花括号照样能显示，不会因为一个键对不上整句报错 */
function fillPlaceholders(template: string): string {
  return PLACEHOLDERS.reduce((text, key) => text.split(key).join(SAMPLE[key]), template)
}

export default function OffboardingSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  // 配置取回后再挂载表单并用 initialValues 回填：
  // 加载期间 Form 还没挂载就 setFieldsValue，控制台会报「useForm 实例未连接到任何 Form」
  const [initial, setInitial] = useState<FormValues | null>(null)
  const [saving, setSaving] = useState(false)
  // 示例跟着输入框走，改了文案示例不滞后
  const statement = Form.useWatch('sign_statement', form)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const res = await getSystemSettings()
        if (cancelled) return
        const kv = (res.data || {}) as Record<string, unknown>
        const stored = kv[KEYS.signStatement]
        setInitial({ sign_statement: typeof stored === 'string' ? stored : '' })
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载离职管理配置失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const save = async (values: FormValues) => {
    setSaving(true)
    try {
      // 存空白 = 恢复默认文案
      await updateSystemSettings({ [KEYS.signStatement]: values.sign_statement.trim() })
      message.success('已保存')
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const sampleText = fillPlaceholders((statement ?? '').trim() || DEFAULT_STATEMENT)

  return (
    <SettingsSection
      title="离职办理"
      description="离职证明的签收确认：员工在签署页上看到、签字确认的那句话。"
    >
      {!initial ? (
        <div className={`${styles.panel} ${styles.emptyHint}`}>
          <Spin size="small" /> 正在加载配置…
        </div>
      ) : (
        <Form<FormValues> form={form} layout="vertical" initialValues={initial} onFinish={(values) => void save(values)}>
          <div className={styles.panel}>
            <h3 className={styles.groupTitle}>证明与送达</h3>
            <Form.Item
              name="sign_statement"
              label="签字确认文案"
              extra={(
                <span className={styles.placeholderHint}>
                  可用占位符
                  {PLACEHOLDERS.map((key) => (
                    <code key={key} className={styles.placeholder}>{key}</code>
                  ))}
                  ，发起签署时换成这个人的信息；留空用默认文案。
                </span>
              )}
            >
              <Input.TextArea
                rows={3}
                maxLength={500}
                showCount
                placeholder={DEFAULT_STATEMENT}
                aria-label="签字确认文案"
              />
            </Form.Item>
            <p className={styles.sample}>
              <span className={styles.sampleLabel}>示例</span>
              {sampleText}
            </p>
          </div>

          <div className={styles.footer}>
            <Button type="primary" htmlType="submit" loading={saving}>保存配置</Button>
          </div>
        </Form>
      )}
    </SettingsSection>
  )
}
