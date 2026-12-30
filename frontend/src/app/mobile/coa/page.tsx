import type { Metadata, Viewport } from 'next'
import { MobileCoaPage } from '@/components/qa'

// 经集团移动端网关暴露到外网的填报页：不进 dashboard 布局（没有侧边栏），登录墙由 proxy.ts 照常把关；
// 读写只走 lib/api 直连，不用 Server Action（网关对页面地址只放行 GET）。
export const metadata: Metadata = {
  title: 'COA 填报',
  robots: { index: false, follow: false },
}

// 铺到屏幕边缘：吸底栏按安全区留位（iPhone 的 Home 指示条）；
// 页面固定浅色，原生日期控件与滚动条不跟随系统深色模式
export const viewport: Viewport = {
  viewportFit: 'cover',
  themeColor: '#0a1530',
  colorScheme: 'light',
}

export default function Page() {
  return <MobileCoaPage />
}
