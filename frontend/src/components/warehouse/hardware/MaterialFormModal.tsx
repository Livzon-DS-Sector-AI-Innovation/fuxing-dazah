'use client'

import { App, Col, Form, Input, InputNumber, Modal, Row, Select } from 'antd'
import { useState } from 'react'

import {
  createHardwareMaterialClient,
  updateHardwareMaterialClient,
} from '@/lib/api/warehouse/hardware'
import type {
  HardwareManagedClass,
  HardwareMaterialRecord,
} from '@/types/warehouse-hardware'

export const HARDWARE_CATEGORY_OPTIONS = [
  '金属管道',
  '金属管件',
  '金属阀门',
  '食品级垫片',
  '金属轴承',
  'UPVC管件',
  'ABS管件',
  '仪器仪表',
  '化玻试剂',
  '劳保用品',
  '耗材',
  '其他',
] as const

interface MaterialFormValues {
  name: string
  spec?: string
  unit: string
  category: string
  code?: string
  location_no?: string
  managed_class: HardwareManagedClass
  direct_dept?: string
  max_stock?: number | null
  lead_time_days?: number | null
  remark?: string
}

function cleanOpt(val: string | undefined): string | null {
  const trimmed = (val ?? '').trim()
  return trimmed ? trimmed : null
}

/**
 * 五金库物料新增 / 编辑弹窗。
 * 每次打开以 key 区分新建/编辑，直接通过 Form initialValues 初始化，不在 effect 内同步 setState。
 */
export function MaterialFormModal({
  open,
  material,
  onClose,
  onDone,
}: {
  open: boolean
  material: HardwareMaterialRecord | null
  onClose: () => void
  onDone: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<MaterialFormValues>()
  const [saving, setSaving] = useState(false)
  const managedClass = Form.useWatch('managed_class', form) ?? material?.managed_class ?? 'stocked'

  const isEdit = !!material

  const initialValues: MaterialFormValues = material
    ? {
        name: material.name,
        spec: material.spec ?? '',
        unit: material.unit,
        category: material.category,
        code: material.code ?? '',
        location_no: material.location_no ?? '',
        managed_class: material.managed_class,
        direct_dept: material.direct_dept ?? '',
        max_stock: material.max_stock != null ? Number(material.max_stock) : null,
        lead_time_days: material.lead_time_days ?? null,
        remark: material.remark ?? '',
      }
    : {
        name: '',
        spec: '',
        unit: '个',
        category: '金属管件',
        code: '',
        location_no: '',
        managed_class: 'stocked',
        direct_dept: '',
        max_stock: null,
        lead_time_days: null,
        remark: '',
      }

  const handleSubmit = async () => {
    let values: MaterialFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      const payload = {
        name: values.name.trim(),
        spec: cleanOpt(values.spec),
        unit: values.unit.trim(),
        category: values.category,
        code: cleanOpt(values.code),
        location_no: cleanOpt(values.location_no),
        managed_class: values.managed_class,
        direct_dept: values.managed_class === 'direct' ? cleanOpt(values.direct_dept) : null,
        max_stock: values.max_stock ?? null,
        lead_time_days: values.lead_time_days ?? null,
        remark: cleanOpt(values.remark),
      }
      if (isEdit && material) {
        await updateHardwareMaterialClient(material.id, payload)
        message.success('物料已更新，正在实时同步至飞书多维表')
      } else {
        await createHardwareMaterialClient(payload)
        message.success('物料已新增，符合镜像条件将实时同步至飞书多维表')
      }
      onDone()
      onClose()
    } catch (e) {
      message.error(e instanceof Error ? e.message : isEdit ? '更新物料失败' : '新增物料失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title={isEdit ? `编辑物料 · ${material?.name ?? ''}` : '新增五金库物料'}
      width={620}
      destroyOnHidden
      confirmLoading={saving}
      okText={isEdit ? '保存并同步' : '新增并同步'}
      cancelText="取消"
      onCancel={onClose}
      onOk={handleSubmit}
    >
      <Form<MaterialFormValues>
        key={material?.id ?? 'create'}
        form={form}
        layout="vertical"
        initialValues={initialValues}
      >
        <Row gutter={12}>
          <Col span={14}>
            <Form.Item
              name="name"
              label="物资名称"
              rules={[{ required: true, whitespace: true, message: '请输入物资名称' }]}
            >
              <Input maxLength={200} placeholder="如 304不锈钢弯头" />
            </Form.Item>
          </Col>
          <Col span={10}>
            <Form.Item
              name="category"
              label="类别"
              rules={[{ required: true, message: '请选择类别' }]}
            >
              <Select
                showSearch
                options={HARDWARE_CATEGORY_OPTIONS.map((c) => ({ value: c, label: c }))}
              />
            </Form.Item>
          </Col>
        </Row>

        <Row gutter={12}>
          <Col span={14}>
            <Form.Item name="spec" label="规格型号">
              <Input maxLength={200} placeholder="如 DN25 PN16（可选）" />
            </Form.Item>
          </Col>
          <Col span={10}>
            <Form.Item
              name="unit"
              label="计量单位"
              rules={[{ required: true, whitespace: true, message: '请输入计量单位' }]}
            >
              <Input maxLength={20} placeholder="如 个 / 套 / 根 / 米" />
            </Form.Item>
          </Col>
        </Row>

        <Row gutter={12}>
          <Col span={12}>
            <Form.Item
              name="code"
              label="物料编码"
              extra="修改或清空后实时同步至飞书多维表「编码」列"
            >
              <Input maxLength={50} allowClear placeholder="采购 ERP 编码（可留空）" />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item
              name="location_no"
              label="位号"
              extra="共用类且填写位号时实时镜像同步至飞书；清空则从飞书移除"
            >
              <Input maxLength={100} allowClear placeholder="如 G-3、B-2" />
            </Form.Item>
          </Col>
        </Row>

        <Row gutter={12}>
          <Col span={managedClass === 'direct' ? 12 : 24}>
            <Form.Item
              name="managed_class"
              label="管理类型"
              rules={[{ required: true, message: '请选择管理类型' }]}
            >
              <Select
                options={[
                  { value: 'stocked', label: '共用类（占库存，同步飞书镜像）' },
                  { value: 'direct', label: '车间单独需求（直发，不进飞书镜像）' },
                ]}
              />
            </Form.Item>
          </Col>
          {managedClass === 'direct' && (
            <Col span={12}>
              <Form.Item name="direct_dept" label="专属使用部门">
                <Input maxLength={100} allowClear placeholder="如 提炼一期" />
              </Form.Item>
            </Col>
          )}
        </Row>

        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="max_stock" label="库存上限">
              <InputNumber min={0} precision={3} style={{ width: '100%' }} placeholder="可选" />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="lead_time_days" label="采购周期（天）">
              <InputNumber min={0} precision={0} style={{ width: '100%' }} placeholder="可选" />
            </Form.Item>
          </Col>
        </Row>

        <Form.Item name="remark" label="备注">
          <Input.TextArea rows={2} maxLength={500} placeholder="可选备注说明" />
        </Form.Item>
      </Form>
    </Modal>
  )
}
