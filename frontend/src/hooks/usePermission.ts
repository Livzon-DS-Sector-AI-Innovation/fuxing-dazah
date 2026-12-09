'use client'

import { useCallback, useEffect, useRef } from 'react'
import { usePermissionStore } from '@/stores/permission'
import { hasAnyPermission } from '@/lib/permissions'
import { getCurrentUser } from '@/actions/auth'

const MAX_RETRIES = 3
const BASE_DELAY_MS = 1000

export function usePermission() {
  const { permissions, roles, dataScopes, isLoaded, loadError, setPermissionData, setLoadError, reset } =
    usePermissionStore()

  // 按快照里的权限判定，不要读 store 的实时状态：服务端渲染和浏览器水合拿到的都是本次请求的初始快照，
  // 两边结果一致。晚于页面外壳水合的 Suspense 块若读实时状态，会读到布局已加载好的权限，和服务端 HTML 对不上。
  // 函数身份要保持稳定：有调用方把它放进依赖数组（如 TopNav 的菜单折叠测量）。
  const hasPermission = useCallback(
    (...codes: string[]) => hasAnyPermission(permissions, codes),
    [permissions],
  )

  const retryCountRef = useRef(0)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  useEffect(() => {
    if (isLoaded || loadError) return

    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null

    const load = async () => {
      try {
        const user = await getCurrentUser()
        if (!mountedRef.current || cancelled) return

        if (user) {
          retryCountRef.current = 0
          setPermissionData({
            permissions: user.permissions ?? [],
            roles: user.roles ?? [],
            dataScopes: user.data_scopes ?? {},
          })
        } else {
          throw new Error('getCurrentUser 返回 null')
        }
      } catch {
        if (!mountedRef.current || cancelled) return
        retryCountRef.current += 1
        if (retryCountRef.current <= MAX_RETRIES) {
          const delay = BASE_DELAY_MS * Math.pow(2, retryCountRef.current - 1)
          timer = setTimeout(load, delay)
        } else {
          setLoadError()
        }
      }
    }

    load()
    return () => {
      cancelled = true
      if (timer !== null) clearTimeout(timer)
    }
  }, [isLoaded, loadError, setPermissionData, setLoadError])

  return { permissions, roles, dataScopes, isLoaded, hasPermission, reset }
}
