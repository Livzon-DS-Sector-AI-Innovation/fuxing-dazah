'use client'

import { useState } from 'react'
import { Alert, App, Button, ConfigProvider, Descriptions, Form, Input, Select, Spin } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { AntdProvider } from '@/components/AntdProvider'
import { fetchCurrentUser, fetchStaffOptions, submitSmokeTest } from '@/lib/api/identity'
import type { SmokeTestPayload, SmokeTestResult } from '@/types/user'
import { IdentityQueryProvider } from './IdentityQueryProvider'

const CARD = 'rounded-[var(--rounded-lg)] border border-[var(--color-hairline)] bg-[var(--color-canvas)] p-5'

/**
 * 移动端访问测试页：确认手机经网关能打开系统、飞书登录有效、能读写后台数据。
 * 这个页面在 (dashboard) 之外，根布局不带任何 Provider，所以 antd 与 React Query 的上下文在这里自己包。
 */
export function MobileSmokePage() {
  return (
    <AntdProvider>
      <App>
        <IdentityQueryProvider>
          <SmokeTestContent />
        </IdentityQueryProvider>
      </App>
    </AntdProvider>
  )
}

function SmokeTestContent() {
  const { message } = App.useApp()
  const [form] = Form.useForm<SmokeTestPayload>()
  const [submitting, setSubmitting] = useState(false)
  const [result, setResult] = useState<SmokeTestResult | null>(null)

  const me = useQuery({ queryKey: ['identity', 'me'], queryFn: fetchCurrentUser })
  const staff = useQuery({
    queryKey: ['identity', 'staff-options'],
    queryFn: fetchStaffOptions,
    staleTime: 5 * 60 * 1000,
  })

  // 没有工号的员工进不了下拉：选项值用的是工号
  const options = (staff.data ?? []).flatMap((s) =>
    s.employee_no
      ? [{ value: s.employee_no, label: `${s.name}（${s.employee_no}）${s.department ? ` · ${s.department}` : ''}` }]
      : [],
  )

  const handleFinish = async (values: SmokeTestPayload) => {
    setSubmitting(true)
    try {
      const data = await submitSmokeTest(values)
      setResult(data)
      message.success('已提交，后台收到了')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '提交失败，请稍后再试')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="mx-auto flex w-full max-w-[480px] flex-col gap-4 px-4 py-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-balance text-[22px] font-semibold leading-[1.3]">移动端访问测试</h1>
        <p className="text-pretty text-[14px] leading-[1.6] text-[var(--color-muted)]">
          这个页面用来确认：手机能打开系统、飞书登录有效、能读写后台数据。
        </p>
      </header>

      <section aria-label="当前登录" className={CARD}>
        {me.isPending && <Spin aria-label="正在取当前登录用户" />}
        {me.isError && (
          <Alert
            type="error"
            showIcon
            title="没能取到当前登录用户"
            description="可能是登录已过期。刷新页面还不行的话，重新从登录页进入。"
            action={
              <Button size="small" autoInsertSpace={false} onClick={() => me.refetch()}>
                重试
              </Button>
            }
          />
        )}
        {me.data && (
          <div className="flex flex-col gap-0.5">
            <span className="text-[16px] font-medium">{me.data.name}</span>
            <span className="text-[14px] text-[var(--color-muted)]">
              {[me.data.employee_no, me.data.department].filter(Boolean).join(' · ')}
            </span>
          </div>
        )}
      </section>

      <section aria-label="提交测试" className={CARD}>
        {/* 手机上输入框字号不到 16px 时，聚焦会让页面自动放大 */}
        <ConfigProvider theme={{ token: { fontSize: 16 } }}>
          {staff.isError && (
            <Alert
              type="error"
              showIcon
              title="员工列表没加载出来"
              description="下拉里暂时没有可选的员工。"
              action={
                <Button size="small" autoInsertSpace={false} onClick={() => staff.refetch()}>
                  重试
                </Button>
              }
              style={{ marginBottom: 16 }}
            />
          )}
          <Form<SmokeTestPayload>
            form={form}
            layout="vertical"
            onFinish={handleFinish}
            onFinishFailed={({ errorFields }) => {
              // 校验没过时把焦点交给第一个出错的字段
              const first = errorFields[0]
              if (first) {
                form.scrollToField(first.name, { focus: true, block: 'center', scrollMode: 'if-needed' })
              }
            }}
          >
            <Form.Item
              name="employee_no"
              label="员工"
              rules={[{ required: true, message: '请选择一位员工' }]}
            >
              <Select
                showSearch={{ optionFilterProp: 'label' }}
                placeholder={staff.isPending ? '正在加载员工…' : '搜索姓名或工号'}
                loading={staff.isPending}
                options={options}
                notFoundContent={staff.isError ? '员工列表没加载出来' : '没有匹配的员工'}
              />
            </Form.Item>
            <Form.Item
              name="note"
              label="备注"
              rules={[
                { required: true, whitespace: true, message: '请填写备注' },
                { max: 200, message: '最多 200 字' },
              ]}
            >
              <Input placeholder="随便写点什么" maxLength={200} allowClear />
            </Form.Item>
            <Button type="primary" block htmlType="submit" loading={submitting}>
              提交测试
            </Button>
          </Form>
        </ConfigProvider>
      </section>

      {result && (
        <section aria-label="提交结果" className={CARD}>
          <h2 className="mb-3 text-[16px] font-medium">后台收到的内容</h2>
          {/* 提交后才插入，读屏软件会把它当作状态变化播报出来 */}
          <div role="status">
            <Descriptions
              column={1}
              size="small"
              items={[
                { key: 'employee_no', label: '员工工号', children: result.received.employee_no },
                { key: 'note', label: '备注', children: <p className="break-words">{result.received.note}</p> },
                { key: 'user', label: '提交人', children: result.user.name },
                { key: 'server_time', label: '服务器时间', children: result.server_time },
              ]}
            />
          </div>
        </section>
      )}
    </main>
  )
}
