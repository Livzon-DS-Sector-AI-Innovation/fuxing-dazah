'use client'

// 姓名首字头像：名册、转正、信息收集三张表里同一个人颜色一致，靠姓名哈希取色，
// 不依赖工号（部分历史数据没有工号）。色板取 DESIGN.md 的过渡色，与培训人员分类胶囊同源。

import { Avatar } from 'antd'
import { CLASSIFICATION_CHIP_PALETTE } from '@/lib/hr'

// 末位是中性灰（给残留标签用的），头像不用它
const PALETTE = CLASSIFICATION_CHIP_PALETTE.slice(0, 5)

function hashOf(text: string): number {
  let h = 0
  for (let i = 0; i < text.length; i += 1) h = (h * 31 + text.charCodeAt(i)) >>> 0
  return h
}

interface EmployeeAvatarProps {
  name?: string | null
  size?: number
}

export default function EmployeeAvatar({ name, size = 24 }: EmployeeAvatarProps) {
  const label = (name || '').trim().charAt(0) || '?'
  const tone = PALETTE[hashOf((name || '').trim()) % PALETTE.length]
  return (
    <Avatar
      size={size}
      alt=""
      style={{
        backgroundColor: tone.bg,
        color: tone.text,
        fontSize: Math.round(size / 2),
        fontWeight: 600,
        flex: 'none',
      }}
    >
      {label}
    </Avatar>
  )
}
