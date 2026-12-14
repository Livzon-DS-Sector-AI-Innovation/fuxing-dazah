'use client'

// 岗位表单弹窗：新增空岗位 / 岗位改名。
// 调用方每打开一次换一个 key，表单的初始值只在挂载时取一次，不靠 effect 同步。

import { useState } from 'react'
import { App, Form, Input, Modal } from 'antd'
import { createSopPosition, renameSopPosition } from '@/actions/hr'
import type { SopPosition } from '@/types/hr/sopDirectory'
import DepartmentInput from './DepartmentInput'

interface FormValues {
  department?: string
  name: string
}

interface Props {
  open: boolean
  mode: 'create' | 'rename'
  /** 改名时的岗位 */
  position: SopPosition | null
  defaultDepartment?: string
  departments: string[]
  onClose: () => void
  onSaved: (position: SopPosition) => void
}

export default function PositionFormModal({
  open, mode, position, defaultDepartment, departments, onClose, onSaved,
}: Props) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [saving, setSaving] = useState(false)

  const renaming = mode === 'rename' && position !== null
  // 部门可以直接输入：输了一个已有部门里没有的名称，提醒一句别是写错了
  const department = (Form.useWatch('department', form) ?? '').trim()
  const unknownDepartment = department !== '' && !departments.includes(department)
  const initialValues: FormValues = renaming && position
    ? { department: position.department, name: position.name }
    : { department: defaultDepartment, name: '' }

  const handleSubmit = async () => {
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    setSaving(true)
    const res = renaming && position
      ? await renameSopPosition(position.id, values.name.trim())
      : await createSopPosition({ department: (values.department ?? '').trim(), name: values.name.trim() })
    setSaving(false)
    if (!res.ok) {
      message.error(res.error)
      return
    }
    message.success(res.message)
    onSaved(res.data)
  }

  return (
    <Modal
      open={open}
      title={renaming ? '岗位改名' : '新增岗位'}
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
            <Input value={position?.department} disabled />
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
          label="岗位名称"
          extra="同一部门下岗位名称不能重复。上传目录文件时，岗位取自文件名括号里的「部门简称-岗位-对象」，名称对得上就归到同一个岗位。"
          rules={[
            { required: true, whitespace: true, message: '请输入岗位名称' },
            { max: 128, message: '岗位名称最多 128 个字' },
          ]}
        >
          <Input placeholder="如：发酵生产（二）" maxLength={128} />
        </Form.Item>
      </Form>
    </Modal>
  )
}
