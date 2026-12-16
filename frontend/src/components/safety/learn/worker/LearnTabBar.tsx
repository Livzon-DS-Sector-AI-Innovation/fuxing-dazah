'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { LEARN_PRIMARY } from '../shared'

const TABS = [
  { href: '/learn', label: '学习' },
  { href: '/learn/records', label: '学习记录' },
]

/** 底部双页签（模拟图①⑥，L2 验收 P1-3）；小节学习页与探针页不显示。 */
export function LearnTabBar() {
  const pathname = usePathname()
  if (pathname.includes('/lessons/') || pathname.startsWith('/learn/probe')) return null
  if (pathname.startsWith('/learn/enroll')) return null
  return (
    <nav
      style={{
        display: 'flex',
        borderTop: '1px solid #e5e3df',
        background: '#fff',
        paddingBottom: 'env(safe-area-inset-bottom)',
      }}
    >
      {TABS.map((tab) => {
        const active =
          tab.href === '/learn'
            ? pathname === '/learn' || pathname.startsWith('/learn/assignments')
            : pathname.startsWith(tab.href)
        return (
          <Link
            key={tab.href}
            href={tab.href}
            style={{
              flex: 1,
              height: 52,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: active ? LEARN_PRIMARY : '#787671',
              fontSize: 13,
              fontWeight: active ? 600 : 400,
              textDecoration: 'none',
            }}
          >
            {tab.label}
          </Link>
        )
      })}
    </nav>
  )
}
