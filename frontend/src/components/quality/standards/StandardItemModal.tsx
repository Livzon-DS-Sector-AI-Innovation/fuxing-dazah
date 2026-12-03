'use client'

import { useState } from 'react'
import { Col, Form, Input, InputNumber, Modal, Row, Select } from 'antd'
import type { StandardItem } from '@/types/quality'

interface StandardItemModalProps {
  open: boolean
  /** 要编辑的标准行；null 表示新增 */
  item: StandardItem | null
  onCancel: () => void
  /** 保存；失败时抛错（提示由调用方负责），弹窗保持打开 */
  onSave: (values: Partial<StandardItem>) => Promise<unknown>
}

/** 新增 / 编辑 SOP 标准行。表单预填方式同 StandardDocModal（initialValues + 关闭即销毁）。 */
export function StandardItemModal({ open, item, onCancel, onSave }: StandardItemModalProps) {
  const [form] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const editingId = item?.id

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
      title={editingId ? '编辑标准行' : '添加标准行'}
      open={open}
      onCancel={onCancel}
      onOk={() => { void handleOk() }}
      confirmLoading={saving}
      okText="保存"
      width={640}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" className="mt-4" initialValues={item ?? { operator: '≤' }}>
        <Row gutter={12}>
          <Col span={8}><Form.Item name="seq" label="序号"><InputNumber style={{ width: '100%' }} /></Form.Item></Col>
          <Col span={16}><Form.Item name="item_name" label="子项目名称" rules={[{ required: true, message: '请输入子项目名称' }]}><Input /></Form.Item></Col>
          <Col span={12}><Form.Item name="sop_no" label="SOP号（匹配键）" rules={[{ required: true, message: '请输入 SOP 号' }]}><Input placeholder="SOP.03.5214" /></Form.Item></Col>
          <Col span={12}><Form.Item name="standard_text" label="合格标准原文" rules={[{ required: true, message: '请输入标准' }]}><Input placeholder="≤3.0%" /></Form.Item></Col>
          <Col span={8}>
            <Form.Item name="operator" label="运算符">
              <Select options={[{ value: '≤', label: '≤' }, { value: '≥', label: '≥' }, { value: '<', label: '<' }, { value: '>', label: '>' }, { value: '范围', label: '范围' }]} />
            </Form.Item>
          </Col>
          <Col span={8}><Form.Item name="limit_min" label="下限"><InputNumber style={{ width: '100%' }} /></Form.Item></Col>
          <Col span={8}><Form.Item name="limit_max" label="上限"><InputNumber style={{ width: '100%' }} /></Form.Item></Col>
          <Col span={12}><Form.Item name="method_source" label="方法来源"><Input placeholder="IP / Ph.Eur. / 内部" /></Form.Item></Col>
          <Col span={12}><Form.Item name="remark" label="备注"><Input /></Form.Item></Col>
        </Row>
      </Form>
    </Modal>
  )
}
