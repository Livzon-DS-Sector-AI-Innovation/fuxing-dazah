'use client'

// 更正证件登记信息的弹窗：证件名称 / 号码 / 发证日期 / 有效期 / 长期有效 / 备注都能改（扫描件本身不换）。
// 自带表单实例、随目标证件挂载（调用方按证件 id 给 key）：每次打开都是一份干净的表单，读的是这份证件的值。
// 台账行的「更正」和证件详情抽屉共用。

import { useState } from 'react'
import { App, DatePicker, Form, Input, Modal, Space, Switch } from 'antd'
import type { Dayjs } from 'dayjs'
import dayjs from 'dayjs'
import { CERTIFICATE_CATEGORY_LABELS, type CertificateUploadInput, type EmployeeCertificate } from '@/types/hr'
import { updateEmployeeCertificate } from '@/actions/hr'
import styles from './certificates.module.css'

interface FormValues {
  certificate_name?: string
  certificate_no?: string
  issue_date?: Dayjs
  expiry_date?: Dayjs
  is_permanent?: boolean
  remark?: string
}

export default function CertificateEditModal({ certificate, employeeName, onClose, onSaved }: {
  certificate: EmployeeCertificate
  /** 用在弹窗标题里：改的是谁的哪一类证件 */
  employeeName?: string
  onClose: () => void
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [saving, setSaving] = useState(false)

  const label = CERTIFICATE_CATEGORY_LABELS[certificate.category] || certificate.category

  // 证号接口返回的是打码后的值，不回填：留空 = 保持不变
  const initialValues: FormValues = {
    certificate_name: certificate.certificate_name ?? undefined,
    issue_date: certificate.issue_date ? dayjs(certificate.issue_date) : undefined,
    expiry_date: !certificate.is_permanent && certificate.expiry_date
      ? dayjs(certificate.expiry_date)
      : undefined,
    is_permanent: certificate.is_permanent,
    remark: certificate.remark ?? undefined,
  }

  const submit = async () => {
    let v: FormValues
    try { v = await form.validateFields() } catch { return }
    setSaving(true)
    try {
      await updateEmployeeCertificate(certificate.id, {
        certificate_name: v.certificate_name?.trim() || null,
        certificate_no: v.certificate_no?.trim() || undefined,
        // 日期 / 名称 / 备注清空要显式传 null：undefined 序列化时被丢弃，后端按「不更新」处理
        issue_date: v.issue_date ? v.issue_date.format('YYYY-MM-DD') : null,
        expiry_date: v.is_permanent || !v.expiry_date ? null : v.expiry_date.format('YYYY-MM-DD'),
        is_permanent: !!v.is_permanent,
        remark: v.remark?.trim() || null,
      // action 的入参类型沿用上传入参（没有 null），这里收口一次类型断言
      } as unknown as Partial<CertificateUploadInput>)
      message.success('已更正')
      onSaved()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '更正失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title={`更正证件信息 — ${employeeName ? `${employeeName}的` : ''}${label}（第 ${certificate.version_no} 版）`}
      okText="保存"
      onOk={() => { void submit() }}
      confirmLoading={saving}
      onCancel={onClose}
      destroyOnHidden
      // 表单里可能有填了一半的内容：点遮罩不关
      mask={{ closable: false }}
    >
      <Form<FormValues> form={form} layout="vertical" initialValues={initialValues}>
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <Form.Item name="certificate_name" label="证件名称">
            <Input maxLength={128} placeholder="如：居民身份证、低压电工证" />
          </Form.Item>
          <Form.Item
            name="certificate_no"
            label="证件号码"
            extra="留空保持不变（显示时打码）"
          >
            <Input maxLength={64} placeholder="留空保持不变" />
          </Form.Item>
          <Form.Item name="issue_date" label="发证日期">
            <DatePicker className="w-full" />
          </Form.Item>
          {/* 「长期有效」变化时要重新求值 disabled：直接读 getFieldValue 不会随表单值变化重渲染 */}
          <Form.Item noStyle shouldUpdate={(prev, cur) => prev.is_permanent !== cur.is_permanent}>
            {({ getFieldValue }) => (
              <Form.Item name="expiry_date" label="有效期至">
                <DatePicker className="w-full" disabled={!!getFieldValue('is_permanent')} />
              </Form.Item>
            )}
          </Form.Item>
        </div>
        {/* 开关和文字同一行：纵向表单里 Form.Item 的标签会另起一行，这里把「长期有效」写在开关旁边 */}
        <Form.Item style={{ marginBottom: 20 }}>
          <Space size={8}>
            <Form.Item name="is_permanent" valuePropName="checked" noStyle>
              <Switch
                aria-label="长期有效"
                onChange={(checked) => {
                  if (checked) form.setFieldValue('expiry_date', undefined)
                }}
              />
            </Form.Item>
            <span>长期有效</span>
          </Space>
          <div className={styles.fieldHint}>身份证等没有到期日的证件打开它；打开后「有效期至」不再填写</div>
        </Form.Item>
        <Form.Item name="remark" label="备注" style={{ marginBottom: 0 }}>
          <Input.TextArea rows={2} maxLength={512} />
        </Form.Item>
      </Form>
    </Modal>
  )
}
