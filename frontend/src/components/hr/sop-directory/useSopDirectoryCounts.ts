'use client'

// SOP 目录四个页签的数量（显示在页签标签上）：页面打开、页面里每次写操作之后各取一次。
// 板块 / 岗位接口一次给全量，直接数长度；SOP 目录 / 过时文件库是分页接口，只取 1 条看 total。
// 哪一路失败就只少那个页签的数字，不影响页面。

import { useEffect, useState } from 'react'
import {
  fetchSopDocuments,
  fetchSopObsolete,
  fetchSopPositions,
  fetchSopSections,
} from '@/lib/api/hr/sopDirectory'

export interface SopDirectoryCounts {
  sections?: number
  positions?: number
  documents?: number
  obsolete?: number
}

export function useSopDirectoryCounts(refreshSeq: number): SopDirectoryCounts {
  const [counts, setCounts] = useState<SopDirectoryCounts>({})

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const [sections, positions, documents, obsolete] = await Promise.allSettled([
        fetchSopSections({}),
        fetchSopPositions({}),
        fetchSopDocuments({ page: 1, page_size: 1 }),
        fetchSopObsolete({ page: 1, page_size: 1 }),
      ])
      if (cancelled) return
      setCounts({
        sections: sections.status === 'fulfilled' ? sections.value.data.length : undefined,
        positions: positions.status === 'fulfilled' ? positions.value.data.length : undefined,
        documents: documents.status === 'fulfilled' ? documents.value.meta.total : undefined,
        obsolete: obsolete.status === 'fulfilled' ? obsolete.value.meta.total : undefined,
      })
    })()
    return () => { cancelled = true }
  }, [refreshSeq])

  return counts
}
