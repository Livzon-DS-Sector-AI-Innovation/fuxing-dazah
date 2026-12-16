'use client'

// 系统配置 →「发件邮箱」：系统通知邮件的 SMTP 发信设置 + 授权码获取指南。
// 配置存后端 system_settings（smtp_*），保存后立即被发信任务读取。

import { useEffect, useState } from 'react'
import { SaveOutlined } from '@ant-design/icons'
import { Alert, App, Button, Collapse, Form, Input, Select, Spin } from 'antd'
import { logError } from '@/lib/hr'
import { getSystemSettings, updateSystemSettings } from '@/actions/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

/** 常见邮箱的服务器与端口：选一下自动填入 */
const MAIL_PRESETS = [
  { label: '腾讯企业邮箱', value: 'smtp.exmail.qq.com|587' },
  { label: 'QQ 邮箱', value: 'smtp.qq.com|587' },
  { label: '网易 163 邮箱', value: 'smtp.163.com|465' },
  { label: '网易 126 邮箱', value: 'smtp.126.com|465' },
  { label: '阿里企业邮箱', value: 'smtp.qiye.aliyun.com|465' },
  { label: 'Gmail', value: 'smtp.gmail.com|587' },
  { label: 'Outlook / Hotmail', value: 'smtp-mail.outlook.com|587' },
]

const GUIDE = [
  { name: '腾讯企业邮箱 / QQ 邮箱', path: '登录网页版 → 设置 → 账户 → 开启 SMTP 服务 → 生成授权码' },
  { name: '网易 163 / 126 邮箱', path: '登录网页版 → 设置 → POP3/SMTP/IMAP → 开启 SMTP → 新增授权码' },
  { name: '阿里企业邮箱', path: '管理员在后台开启客户端密码 → 生成授权码' },
  { name: 'Gmail', path: 'Google 账户 → 安全性 → 应用专用密码 → 生成' },
]

interface SmtpFormValues {
  smtp_host: string
  smtp_port: string | number
  smtp_from: string
  smtp_from_name: string
  smtp_user: string
  smtp_password: string
}

export default function SmtpSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<SmtpFormValues>()
  // 配置取回后再挂载表单并用 initialValues 回填
  const [initial, setInitial] = useState<SmtpFormValues | null>(null)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    let cancelled = false
    getSystemSettings()
      .then((d) => {
        if (!cancelled) setInitial((d.data || {}) as unknown as SmtpFormValues)
      })
      .catch((err: unknown) => {
        logError('加载系统设置失败', { error: err instanceof Error ? err.message : String(err) })
        if (!cancelled) message.error('加载系统设置失败，请检查后端服务是否正常运行')
      })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleSave = async () => {
    // 校验失败只走表单行内提示
    let values: SmtpFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      const d = await updateSystemSettings({ ...values })
      message.success(d.message || '已保存')
    } catch (err: unknown) {
      message.error(err instanceof Error ? err.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <SettingsSection
      title="发件邮箱"
      description="系统通知邮件的发信账号。「密码」一栏填邮箱授权码，不是登录密码。"
    >
      {!initial ? (
        <div className={`${styles.panel} ${styles.emptyHint}`}>
          <Spin size="small" /> 正在加载邮件配置…
        </div>
      ) : (
        <div className={styles.panel}>
          <Form form={form} layout="vertical" initialValues={initial} className={styles.formGrid}>
            <Form.Item label="快捷选择" className={styles.formSpan2}>
              <Select
                placeholder="选择常见邮箱，自动填入服务器和端口"
                aria-label="快捷选择常见邮箱"
                allowClear
                onChange={(val) => {
                  if (!val) return
                  const [host, port] = (val as string).split('|')
                  form.setFieldsValue({ smtp_host: host, smtp_port: Number(port) })
                }}
                options={MAIL_PRESETS}
              />
            </Form.Item>
            <Form.Item name="smtp_host" label="SMTP 服务器" rules={[{ required: true, message: '请填写 SMTP 服务器地址' }]}>
              <Input placeholder="smtp.exmail.qq.com" autoComplete="off" />
            </Form.Item>
            <Form.Item name="smtp_port" label="端口">
              <Input placeholder="587" autoComplete="off" />
            </Form.Item>
            <Form.Item name="smtp_from" label="发件邮箱地址" rules={[{ required: true, message: '请填写发件邮箱' }]}>
              <Input placeholder="hr@livzon.cn" autoComplete="off" />
            </Form.Item>
            <Form.Item name="smtp_from_name" label="发件人名称">
              <Input placeholder="丽珠集团福州福兴医药有限公司" autoComplete="off" />
            </Form.Item>
            <Form.Item name="smtp_user" label="用户名" extra="通常和发件邮箱地址相同">
              <Input placeholder="通常和发件邮箱地址相同" autoComplete="off" />
            </Form.Item>
            <Form.Item
              name="smtp_password"
              label="密码 / 授权码"
              tooltip="不是邮箱登录密码，需要在邮箱设置中单独生成；获取方法见下方「授权码获取指南」"
            >
              {/* 授权码全程掩码、不可点开明文查看 */}
              <Input.Password placeholder="邮箱授权码，非登录密码" autoComplete="off" visibilityToggle={false} />
            </Form.Item>
          </Form>

          <div className={`${styles.footer} ${styles.footerFlush}`}>
            <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={() => void handleSave()}>
              保存设置
            </Button>
          </div>
        </div>
      )}

      <Collapse
        className={styles.collapse}
        items={[{
          key: 'guide',
          label: '授权码获取指南',
          children: (
            <>
              <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-[13px] leading-7">
                {GUIDE.map((g) => (
                  <div key={g.name} className="contents">
                    <dt className="font-semibold text-[var(--color-slate)]">{g.name}</dt>
                    <dd className="m-0 text-[var(--color-slate)]">{g.path}</dd>
                  </div>
                ))}
              </dl>
              <Alert
                type="warning"
                showIcon
                style={{ marginTop: 16 }}
                title="重要提示"
                description="「密码」字段填授权码，不是邮箱登录密码。授权码通常是一串 16 位字母，每个邮箱单独生成。"
              />
            </>
          ),
        }]}
      />
    </SettingsSection>
  )
}
