import type { Metadata, Viewport } from 'next'
import { MobileHomePage } from '@/components/mobile'

// 移动端导航页：所有移动端页面的统一入口，入口 /apps/<前缀> 由网关的过渡页落到这里。
// 和 COA 填报页一样不进 dashboard 布局，登录墙由 proxy.ts 照常把关；页面地址在网关只放 GET。
export const metadata: Metadata = {
  title: '工作台',
  robots: { index: false, follow: false },
}

// 铺到屏幕边缘：刊头按安全区留位（iPhone 的状态栏 / 刘海）；
// 页面是浅色实验记录纸底，原生控件与滚动条固定浅色、不跟随系统深色模式
export const viewport: Viewport = {
  viewportFit: 'cover',
  themeColor: '#f3f5f1',
  colorScheme: 'light',
}

export default function Page() {
  return <MobileHomePage />
}
