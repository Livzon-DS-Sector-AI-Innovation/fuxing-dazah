import { useCallback, useState } from 'react'

/**
 * 抽屉的「开着」和「显示哪一份」分开存。
 *
 * 只用一个 target（null = 关）的话有两个毛病：
 * - 关闭动画那零点几秒里 target 已经是 null，标题闪成通用名、内容瞬间清空；
 * - 抽屉里「点过的选项」没法定义属于哪一次打开——上一次点过的类别会带进下一次打开。
 *
 * 分开存之后：关闭期间继续显示刚才那一份；seq 每打开一次 +1，抽屉里的临时选择按 seq 归属。
 */
export function useDrawerTarget<T>() {
  // 最后一次打开的那一份：关闭后不清空（关闭动画期间还要显示），从没打开过是 null
  const [target, setTarget] = useState<T | null>(null)
  const [open, setOpen] = useState(false)
  const [seq, setSeq] = useState(0)

  const openWith = useCallback((next: T) => {
    setTarget(next)
    setSeq((n) => n + 1)
    setOpen(true)
  }, [])

  const close = useCallback(() => setOpen(false), [])

  return { target, open, seq, openWith, close }
}
