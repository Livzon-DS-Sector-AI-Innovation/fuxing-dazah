import { StandardsBrowser } from '@/components/quality/standards/StandardsBrowser'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
export const dynamic = 'force-dynamic'

export default function StandardsPage() {
  return <StandardsBrowser />
}
