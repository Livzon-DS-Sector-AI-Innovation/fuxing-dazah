'use client'

// 员工筛选面板下拉选项（各可枚举字段的现有取值聚合，后端提供）。

import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchEmployeeFilterOptionsAction } from '@/actions/hr'
import type { EmployeeFilterOptions } from '@/types/hr'

export function useHrFilterOptions(options?: {
  /** 服务端已随 HTML 下发的筛选选项（档案页首屏），不再重复请求 */
  initialData?: EmployeeFilterOptions
}) {
  const [filterOptions, setFilterOptions] = useState<EmployeeFilterOptions>(options?.initialData ?? {})
  const skipInitialFetch = useRef(options?.initialData != null)

  const load = useCallback(async () => {
    try {
      setFilterOptions(await fetchEmployeeFilterOptionsAction())
    } catch {
      // 选项加载失败不阻断列表，只是下拉暂无可选项
    }
  }, [])

  useEffect(() => {
    // 首屏数据已由服务端带下来，挂载后这一次不用再查
    if (skipInitialFetch.current) {
      skipInitialFetch.current = false
      return
    }
    load()
  }, [load])

  return { filterOptions, refresh: load }
}
