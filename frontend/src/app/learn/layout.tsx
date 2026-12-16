import type { ReactNode } from 'react'
import type { CSSProperties } from 'react'
import type { Viewport } from 'next'
import { LearnProviders } from '@/components/safety/learn/worker/LearnProviders'
import { LearnTabBar } from '@/components/safety/learn/worker/LearnTabBar'

// viewport 必须从 Server Component 导出（app/learn/viewport.ts 不是 Next 的文件约定，
// L2 验收 P2-7：构建产物里搜不到 viewport-fit）。
export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
  viewportFit: 'cover',
}

const shellStyle: CSSProperties = {
  minHeight: '100dvh',
  background: '#f6f5f4',
  display: 'flex',
  flexDirection: 'column',
  touchAction: 'manipulation',
}

/** 工人端壳：手机优先、独立布局（不进后台 AppShell）；100dvh＋底部安全区。 */
export default function LearnLayout({ children }: { children: ReactNode }) {
  return (
    <LearnProviders>
      <div style={shellStyle}>
        <main style={{ flex: 1, paddingBottom: 'calc(env(safe-area-inset-bottom) + 12px)' }}>
          {children}
        </main>
        <LearnTabBar />
      </div>
    </LearnProviders>
  )
}
