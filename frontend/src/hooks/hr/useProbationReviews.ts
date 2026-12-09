'use client'

// 转正评估列表数据源：档案页「转正管理」页签的表格与页签角标共用同一份。
// 写状态都在请求返回之后（不在 effect 里同步触发级联渲染），卸载后到达的响应直接丢弃。

import { useCallback, useEffect, useState } from 'react'
import { fetchProbationReviews } from '@/actions/hr'
import type { ProbationReviewItem } from '@/types/hr'

export function useProbationReviews() {
  const [items, setItems] = useState<ProbationReviewItem[]>([])
  const [loading, setLoading] = useState(true)
  const [reloadSeq, setReloadSeq] = useState(0)

  useEffect(() => {
    let cancelled = false
    fetchProbationReviews()
      .then((r) => { if (!cancelled) setItems(r.data || []) })
      .catch(() => { if (!cancelled) setItems([]) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [reloadSeq])

  const reload = useCallback(() => setReloadSeq((s) => s + 1), [])

  return { items, loading, reload }
}
