'use client'

import { useState } from 'react'
import { Col, Form, Input, Modal, Row } from 'antd'
import type { StandardDocument } from '@/types/quality'

interface StandardDocModalProps {
  open: boolean
  /** 要编辑的文档；null 表示新建 */
  doc: StandardDocument | null
  /** 新建时默认带入当前选中的产品 */
  defaultProductName?: string
  defaultProductCode?: string
  onCancel: () => void
  /** 保存；失败时抛错（提示由调用方负责），弹窗保持打开 */
  onSave: (values: Partial<StandardDocument>) => Promise<unknown>
}

/**
 * 新建 / 编辑标准文档。表单用 initialValues + 关闭即销毁：弹窗第一次打开前表单还没挂载，
 * 用 setFieldsValue 预填会丢（此前首次点「编辑文档」看到的是空表单）。
 */
export function StandardDocModal({ open, doc, defaultProductName, defaultProductCode, onCancel, onSave }: StandardDocModalProps) {
  const [form] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const editingId = doc?.id

  const handleOk = async () => {
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    setSaving(true)
    try {
      await onSave(values)
    } catch {
      // 失败提示由调用方弹出，弹窗保持打开
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title={editingId ? '编辑标准文档' : '新建标准文档'}
      open={open}
      onCancel={onCancel}
      onOk={() => { void handleOk() }}
      confirmLoading={saving}
      okText="保存"
      width={600}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" className="mt-4"
        initialValues={doc ?? { product_name: defaultProductName, product_code: defaultProductCode }}>
        <Row gutter={12}>
          <Col span={12}><Form.Item name="file_no" label="文件编号" rules={[{ required: true, message: '请输入文件编号' }]}><Input placeholder="SOP.02.3292.003" /></Form.Item></Col>
          <Col span={12}><Form.Item name="product_name" label="产品名称" rules={[{ required: true, message: '请输入产品名称' }]}><Input /></Form.Item></Col>
          <Col span={8}><Form.Item name="product_code" label="产品代码"><Input placeholder="HAS" /></Form.Item></Col>
          <Col span={8}><Form.Item name="product_internal_code" label="产品代码"><Input placeholder="30205" /></Form.Item></Col>
          <Col span={8}><Form.Item name="version" label="版本"><Input placeholder="003" /></Form.Item></Col>
          <Col span={8}><Form.Item name="specification" label="规格"><Input placeholder="5kg/听" /></Form.Item></Col>
          <Col span={8}><Form.Item name="valid_years" label="有效期"><Input placeholder="36个月" /></Form.Item></Col>
          <Col span={8}><Form.Item name="effective_date" label="生效日期"><Input placeholder="2026年07月27日" /></Form.Item></Col>
        </Row>
      </Form>
    </Modal>
  )
}
