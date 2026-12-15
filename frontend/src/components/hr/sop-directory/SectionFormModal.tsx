'use client'

// 板块表单弹窗：新增空板块 / 板块改名。
// 调用方每打开一次换一个 key，表单的初始值只在挂载时取一次，不靠 effect 同步。

import { useState } from 'react'
import { App, Form, Input, Modal } from 'antd'
import { createSopSection, renameSopSection } from '@/actions/hr'
import type { SopSection } from '@/types/hr/sopDirectory'
import DepartmentInput from './DepartmentInput'

interface FormValues {
  department?: string
  name: string
}

interface Props {
  open: boolean
  mode: 'create' | 'rename'
  /** 改名时的板块 */
  section: SopSection | null
  defaultDepartment?: string
  departments: string[]
  onClose: () => void
  onSaved: (section: SopSection) => void
}

export default function SectionFormModal({
  open, mode, section, defaultDepartment, departments, onClose, onSaved,
}: Props) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [saving, setSaving] = useState(false)

  const renaming = mode === 'rename' && section !== null
  // 部门可以直接输入：输了一个已有部门里没有的名称，提醒一句别是写错了
  const department = (Form.useWatch('department', form) ?? '').trim()
  const unknownDepartment = department !== '' && !departments.includes(department)
  const initialValues: FormValues = renaming && section
    ? { department: section.department, name: section.name }
    : { department: defaultDepartment, name: '' }

  const handleSubmit = async () => {
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    setSaving(true)
    try {
      const res = renaming && section
        ? await renameSopSection(section.id, values.name.trim())
        : await createSopSection({ department: (values.department ?? '').trim(), name: values.name.trim() })
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(res.message)
      onSaved(res.data)
    } catch (err) {
      // review 2nd-7：请求本身没跑成时不卡加载态
      message.error(err instanceof Error ? err.message : '请求失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title={renaming ? '板块改名' : '新增板块'}
      okText={renaming ? '保存' : '新增'}
      cancelText="取消"
      okButtonProps={{ loading: saving }}
      onOk={() => { void handleSubmit() }}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form<FormValues>
        form={form}
        layout="vertical"
        initialValues={initialValues}
        requiredMark={false}
      >
        {renaming ? (
          <Form.Item label="所属部门">
            <Input value={section?.department} disabled />
          </Form.Item>
        ) : (
          <Form.Item
            name="department"
            label="所属部门"
            validateStatus={unknownDepartment ? 'warning' : undefined}
            extra={unknownDepartment
              ? `「${department}」不在已有部门里。请确认名称没有写错；确实是一个新部门的话可以直接用。`
              : '从已有部门里选；目录还没导入过、列表里没有的可以直接输入，之后上传目录文件也选它。'}
            rules={[{ required: true, whitespace: true, message: '请选择或输入部门' }]}
          >
            <DepartmentInput options={departments} />
          </Form.Item>
        )}
        <Form.Item
          name="name"
          label="板块名称"
          extra="板块是 QA 文件目录的收纳单位（管理制度、物料检验…）。上传目录文件时按文件名括号里的「部门简称-板块-对象」自动建，名称对得上就归到同一个板块；同一部门下板块名称不能重复。"
          rules={[
            { required: true, whitespace: true, message: '请输入板块名称' },
            { max: 128, message: '板块名称最多 128 个字' },
          ]}
        >
          <Input placeholder="如：物料检验" maxLength={128} />
        </Form.Item>
      </Form>
    </Modal>
  )
}
