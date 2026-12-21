import type { ReactNode } from 'react'
import { LearnQueryProvider } from '@/components/safety'

/**
 * 学习中心：工人端页面挂在后台壳里（菜单「学习中心」），路径保持 /learn/...——
 * 路由组不进 URL，飞书学习任务卡与跟进提醒里的深链不用改。
 */
export default function LearnLayout({ children }: { children: ReactNode }) {
  return <LearnQueryProvider>{children}</LearnQueryProvider>
}
