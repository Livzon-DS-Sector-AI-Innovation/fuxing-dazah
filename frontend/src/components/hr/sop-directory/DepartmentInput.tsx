'use client'

// 部门输入框：从已有部门里选，也允许直接输入（目录第一次导入、部门选项里还没有它时用）。

import { AutoComplete } from 'antd'

interface Props {
  id?: string
  value?: string
  onChange?: (value: string) => void
  options: string[]
  placeholder?: string
  disabled?: boolean
}

export default function DepartmentInput({ id, value, onChange, options, placeholder, disabled }: Props) {
  return (
    <AutoComplete<string>
      id={id}
      value={value}
      onChange={(next) => onChange?.(typeof next === 'string' ? next : '')}
      disabled={disabled}
      placeholder={placeholder ?? '选择或输入部门'}
      options={options.map((name) => ({ value: name }))}
      filterOption={(input, option) =>
        String(option?.value ?? '').toLowerCase().includes(input.trim().toLowerCase())}
      allowClear
      popupMatchSelectWidth={false}
    />
  )
}
