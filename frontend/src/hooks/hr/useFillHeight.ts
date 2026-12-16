'use client'

// 量「填满剩余高度」的容器实际有多高，供 antd Table 的 scroll.y 用：
// 页头、页签、工具栏、分页固定在原位，只有数据行在容器内滚动。
// 初始高度只靠 ResizeObserver 的首次回调拿（observe 之后一定会触发一次），
// 不在 effect 里同步 setState——react-hooks/set-state-in-effect 是 error 级规则。

import { useEffect, useRef, useState } from 'react'

/**
 * @param fixedSelector 容器内不滚动的那一块（表头），它的高度从可用高度里扣掉
 * @returns ref 挂在容器上；height 为数据区可用高度，未量到时为 0
 */
export function useFillHeight<T extends HTMLElement>(fixedSelector?: string) {
  const ref = useRef<T>(null)
  const [height, setHeight] = useState(0)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const observer = new ResizeObserver(() => {
      const fixed = fixedSelector ? el.querySelector(fixedSelector) : null
      const fixedHeight = fixed ? fixed.getBoundingClientRect().height : 0
      setHeight(Math.max(0, Math.round(el.clientHeight - fixedHeight)))
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [fixedSelector])

  return { ref, height }
}
