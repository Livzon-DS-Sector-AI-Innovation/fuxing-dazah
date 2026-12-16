'use client'

import { useEffect } from 'react'
import { useRouter } from 'next/navigation'
import { usePermission } from '@/hooks/usePermission'

/**
 * /qa/apr 根路由：按权限跳第一个读得动的子页，而不是无条件进数据录入
 * （只读用户直达 /qa/apr 时不应落在一个满是只读痕迹的录入页）。
 * 权限码与 menu-config 保持同口径；权限加载完成前保持空白一帧。
 *
 * 跳转放在 effect 里：render 期间调用 redirect() 会在并发渲染下抛错，
 * 触发「Rendered more hooks than during the previous render」并整页崩掉。
 */
export default function QaAprPage() {
  const router = useRouter()
  const { hasPermission, isLoaded } = usePermission()

  useEffect(() => {
    if (!isLoaded) return
    if (hasPermission('qa:apr:manage')) {
      router.replace('/qa/apr/config')
    } else if (hasPermission('qa:apr:enter')) {
      router.replace('/qa/apr/entry')
    } else {
      // 只读/导出/锁定用户也去汇总页，让页面自身给出明确的错误/空态
      router.replace('/qa/apr/summary')
    }
  }, [hasPermission, isLoaded, router])

  return null
}
