import { createContext, useContext } from 'react'
import { useStore } from 'zustand'
import { createStore } from 'zustand/vanilla'
import type { StoreApi } from 'zustand/vanilla'

/** layout 在服务端预取到的本次请求的权限，随页面数据原样带到浏览器。 */
export interface InitialPermissionData {
  permissions: string[]
  roles: string[]
  dataScopes: Record<string, string>
}

const NO_INITIAL_DATA: InitialPermissionData = { permissions: [], roles: [], dataScopes: {} }

interface PermissionState {
  permissions: Set<string>
  roles: string[]
  dataScopes: Record<string, string>
  isLoaded: boolean
  loadError: boolean
  setPermissionData: (data: {
    permissions: string[]
    roles: string[]
    dataScopes: Record<string, string>
  }) => void
  setLoadError: () => void
  reset: () => void
}

function samePermissions(current: Set<string>, next: string[]): boolean {
  return current.size === next.length && next.every((code) => current.has(code))
}

/**
 * 建一份权限 store。PermissionProvider 每次挂载各建一份——在服务端就是每个请求一份，权限状态因此按请求隔离。
 * （以前是模块级单例：Node 进程里所有请求共用同一个，一个请求的权限会串到同时进行的其它请求上。）
 *
 * 预取到的权限直接作为初始状态带进来：服务端渲染和浏览器水合读到的都是这份初始快照，判定结果必然一致。
 * 预取到权限时 isLoaded 一开始就是 true，服务端首屏就按已加载渲染、浏览器水合也不会再拉一次；
 * 没预取到（空数组）才保持未加载，交由 usePermission 的客户端加载接管。
 */
export function createPermissionStore(
  initial: InitialPermissionData = NO_INITIAL_DATA,
): StoreApi<PermissionState> {
  return createStore<PermissionState>()((set) => ({
    permissions: new Set(initial.permissions),
    roles: initial.roles,
    dataScopes: initial.dataScopes,
    isLoaded: initial.permissions.length > 0,
    loadError: false,

    setPermissionData: (data) =>
      set((prev) => ({
        // 权限内容没变就沿用原来的 Set：页面上每个用到权限的组件都会各自加载一次并走到这里，
        // 每次都换新对象的话，依赖 permissions 身份的 memo / effect 会跟着全部重算
        permissions: samePermissions(prev.permissions, data.permissions)
          ? prev.permissions
          : new Set(data.permissions),
        roles: data.roles,
        dataScopes: data.dataScopes,
        isLoaded: true,
        loadError: false,
      })),

    // 加载失败（重试耗尽）后也视为已加载：以空权限生效侧边栏/TopNav 过滤，
    // 权限受限菜单 fail-closed，避免整会话静默 fail-open
    setLoadError: () => set({ loadError: true, isLoaded: true }),

    reset: () =>
      set({
        permissions: new Set(),
        roles: [],
        dataScopes: {},
        isLoaded: false,
        loadError: false,
      }),
  }))
}

export const PermissionStoreContext = createContext<StoreApi<PermissionState> | null>(null)

// 外层没有 PermissionProvider 时用的兜底；服务端对它只读不写，读到的是空权限
const fallbackStore = createPermissionStore()

function wholeState(state: PermissionState): PermissionState {
  return state
}

/**
 * 取本次请求的权限 store 的状态，用法同 zustand 的 bound store：
 * usePermissionStore() 取整份状态，usePermissionStore((s) => s.permissions) 取切片。
 */
export function usePermissionStore<U = PermissionState>(
  selector: (state: PermissionState) => U = wholeState as (state: PermissionState) => U,
): U {
  const store = useContext(PermissionStoreContext) ?? fallbackStore
  return useStore(store, selector)
}
