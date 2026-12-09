'use client'

// 部门列表数据源。此前档案页容器/异动弹窗/员工表单三处各写一遍加载逻辑。

import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchDepartmentsAction } from '@/actions/hr'
import type { Department } from '@/types/hr'

/**
 * @param options.pageSize 单页条数（异动弹窗等仅取名池时调大）
 * @param options.enabled  false 时不请求（弹窗类组件打开才加载）
 * @param options.initialData 服务端已随 HTML 下发的部门表（档案页首屏），不再重复请求
 */
export function useHrDepartments(options?: { pageSize?: number; enabled?: boolean; initialData?: Department[] }) {
  const { pageSize = 100, enabled = true, initialData } = options ?? {}

  const [departments, setDepartments] = useState<Department[]>(initialData ?? [])
  // 首屏数据已就绪时跳过挂载后的那次请求（refresh() 仍然照常重新拉）
  const skipInitialFetch = useRef(initialData != null)

  const load = useCallback(async () => {
    try {
      const res = await fetchDepartmentsAction({ page_size: pageSize })
      setDepartments(res.data)
    } catch {
      setDepartments([])
    }
  }, [pageSize])

  useEffect(() => {
    if (!enabled) return
    // 首屏数据已由服务端带下来，挂载后这一次不用再查
    if (skipInitialFetch.current) {
      skipInitialFetch.current = false
      return
    }
    load()
  }, [enabled, load])

  return { departments, refresh: load }
}
