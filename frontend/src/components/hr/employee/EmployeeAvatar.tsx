'use client'

// 员工头像：有飞书头像（通讯录同步的账号表按工号带出）显示照片，没有或加载失败时
// 回落到姓名首字。名册、转正、信息收集、合同台账里同一个人颜色一致，靠姓名哈希取色，
// 不依赖工号（部分历史数据没有工号）。色板取 DESIGN.md 的过渡色，与培训人员分类胶囊同源。

import { useState } from 'react'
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
  /** 飞书头像地址；为空或加载失败时回落到姓名首字 */
  avatarUrl?: string | null
}

export default function EmployeeAvatar({ name, size = 24, avatarUrl }: EmployeeAvatarProps) {
  const label = (name || '').trim().charAt(0) || '?'
  const tone = PALETTE[hashOf((name || '').trim()) % PALETTE.length]
  // 只记「加载失败的那个地址」：换了头像（地址变了）要重新尝试，不能一直当失败
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const photoUrl = avatarUrl && avatarUrl !== failedUrl ? avatarUrl : null
  return (
    <Avatar
      size={size}
      alt=""
      src={photoUrl ? (
        // 飞书 CDN 上的外部地址，不适用 next/image；一页几十行，滚动到附近才取图
        // eslint-disable-next-line @next/next/no-img-element
        <img src={photoUrl} alt="" loading="lazy" decoding="async" onError={() => setFailedUrl(photoUrl)} />
      ) : undefined}
      style={{
        backgroundColor: photoUrl ? 'transparent' : tone.bg,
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
