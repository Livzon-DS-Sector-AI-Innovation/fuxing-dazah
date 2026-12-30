import type { Metadata } from 'next'
import { MobileSmokePage } from '@/components/identity'

export const metadata: Metadata = { title: '移动端访问测试' }

// 给集团发布平台上的移动端网关（mobile-gateway）代理用的测试页：
// 不进 dashboard 布局（没有侧边栏），登录墙由 proxy.ts 照常把关
export default function Page() {
  return <MobileSmokePage />
}
