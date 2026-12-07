'use client'

import type { ReactNode } from 'react'
import { Segmented, theme } from 'antd'

// 「全部」在受控值里是 undefined，用一个不会与业务取值冲突的哨兵代表它
const ALL = '__all__'

interface SegmentOption<V extends string> {
  /** undefined 表示「全部」 */
  value: V | undefined
  label: ReactNode
  /** 显示在文案右侧的计数；拿不到就不传 */
  count?: number
}

interface SegmentedFilterProps<V extends string> {
  value: V | undefined
  options: SegmentOption<V>[]
  onChange: (value: V | undefined) => void
}

/**
 * 带计数的分段筛选，用于状态这类取值固定的字段。
 * 选项的排列顺序就是业务上的流转顺序（如 已赋码 › 在库待验 › 合格 › 已领出），放在卡片标题右侧。
 */
export function SegmentedFilter<V extends string>({ value, options, onChange }: SegmentedFilterProps<V>) {
  const { token } = theme.useToken()
  return (
    <Segmented
      value={value ?? ALL}
      onChange={(v) => {
        const picked = v as V | typeof ALL
        onChange(picked === ALL ? undefined : picked)
      }}
      options={options.map((o) => ({
        value: o.value ?? ALL,
        label: (
          <span>
            {o.label}
            {o.count != null && (
              <span style={{ marginLeft: 6, fontSize: 12, color: token.colorTextTertiary }}>{o.count}</span>
            )}
          </span>
        ),
      }))}
    />
  )
}
