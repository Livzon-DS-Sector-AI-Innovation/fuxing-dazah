// 配置表单里两种复合字段的共用写法。
// Form.Item 只会把 value / onChange 注入给它的直接子元素：中间隔了一层布局元素时，
// 真正的控件必须包在带 name 的 noStyle 子项里，否则控件显示为空、也提交不上去。

import type { ReactNode } from 'react'
import { Form, InputNumber, Switch } from 'antd'
import styles from './settings.module.css'

interface NumberFieldProps {
  name: string
  label: string
  /** 输入框右侧的行内单位（antd 6 已弃用 InputNumber 的 addonAfter） */
  unit: string
  ariaLabel: string
  min?: number
  max?: number
  tooltip?: ReactNode
  extra?: ReactNode
}

export function NumberField({ name, label, unit, ariaLabel, min, max, tooltip, extra }: NumberFieldProps) {
  return (
    <Form.Item label={label} tooltip={tooltip} extra={extra}>
      <div className={styles.numberWithUnit}>
        <Form.Item name={name} noStyle>
          <InputNumber min={min} max={max} aria-label={ariaLabel} />
        </Form.Item>
        <span className={styles.numberUnit}>{unit}</span>
      </div>
    </Form.Item>
  )
}

interface SwitchRowProps {
  name: string
  label: string
  /** 开关下方的补充说明 */
  desc?: ReactNode
}

/** 「开关 + 名称 + 说明」一行，代替标签在上、开关在下的竖排 */
export function SwitchRow({ name, label, desc }: SwitchRowProps) {
  return (
    <Form.Item>
      <div className={styles.switchRow}>
        <Form.Item name={name} valuePropName="checked" noStyle>
          <Switch checkedChildren="开" unCheckedChildren="关" aria-label={label} />
        </Form.Item>
        <div className={styles.switchRowText}>
          <div className={styles.switchRowTitle}>{label}</div>
          {desc && <div className={styles.switchRowDesc}>{desc}</div>}
        </div>
      </div>
    </Form.Item>
  )
}
