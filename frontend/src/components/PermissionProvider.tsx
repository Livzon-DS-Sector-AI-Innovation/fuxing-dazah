'use client'

import { useState } from 'react'
import { createPermissionStore, PermissionStoreContext } from '@/stores/permission'

interface PermissionProviderProps {
  children: React.ReactNode
  initialPermissions: string[]
  initialRoles: string[]
  initialDataScopes: Record<string, string>
}

export function PermissionProvider({
  children,
  initialPermissions,
  initialRoles,
  initialDataScopes,
}: PermissionProviderProps) {
  // 每次挂载各建一份 store（在服务端就是每个请求一份），权限状态按请求隔离，不会串到别的请求上。
  // 预取到的权限作为初始状态带进去：服务端渲染和浏览器水合读到的是同一份，判定结果一致；
  // 预取到权限时 isLoaded 直接为已加载，服务端首屏就是正确的过滤结果，也不需要客户端再拉一次。
  // SSR 没预取到权限（空数组）时 store 是未加载状态，交由 usePermission hook 的客户端重试接管。
  const [store] = useState(() =>
    createPermissionStore({
      permissions: initialPermissions,
      roles: initialRoles,
      dataScopes: initialDataScopes,
    }),
  )

  return <PermissionStoreContext.Provider value={store}>{children}</PermissionStoreContext.Provider>
}
