'use client'

// 新员工信息收集任务列表数据源：档案页「信息收集」页签的表格与页签角标共用同一份。
// 写状态都在请求返回之后，卸载后到达的响应直接丢弃。

import { useCallback, useEffect, useState } from 'react'
import { fetchInfoCollections } from '@/actions/hr'
import type { EmployeeInfoCollectionItem } from '@/types/hr'

export function useInfoCollections() {
  const [items, setItems] = useState<EmployeeInfoCollectionItem[]>([])
  const [loading, setLoading] = useState(true)
  const [reloadSeq, setReloadSeq] = useState(0)

  useEffect(() => {
    let cancelled = false
    fetchInfoCollections()
      .then((r) => { if (!cancelled) setItems(r.data || []) })
      .catch(() => { if (!cancelled) setItems([]) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [reloadSeq])

  const reload = useCallback(() => setReloadSeq((s) => s + 1), [])

  return { items, loading, reload }
}
