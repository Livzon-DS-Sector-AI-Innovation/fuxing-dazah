/**
 * 复制文本到剪贴板，返回是否成功（失败时由调用方提示，不静默）。
 *
 * 本系统走公司内网的 http 地址访问，不是安全上下文，`navigator.clipboard` 在那里
 * 不存在（localhost / https 才有）。所以优先用 Async Clipboard，拿不到或被拒绝时
 * 退回 `execCommand('copy')`——它要求在点击事件的调用栈里同步执行，这里没有 await
 * 介于其间的异步跳转才能成立。
 */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // 权限被拒、文档失焦等：走下面的兜底
  }
  return legacyCopy(text)
}

/**
 * `execCommand('copy')` 兜底：把文字放进一个隐藏的 span，用文档选区选中它再复制。
 *
 * 不用「临时输入框」：输入框要先拿到焦点才选得中，而弹窗 / 抽屉开着时有焦点陷阱，
 * 挂在外面的元素一拿到焦点就被拉回去、选区随之丢失——命令照样返回 true，却什么都没复制
 * （2026-12-23 离职证明抽屉里「复制链接」实测：提示已复制，剪贴板没变）。
 * 选区不依赖焦点，不受陷阱影响。
 */
function legacyCopy(text: string): boolean {
  const selection = document.getSelection()
  if (!selection) return false
  const span = document.createElement('span')
  span.textContent = text
  // white-space:pre：否则换行和连续空格会被排版折叠，复制出来的就不是原文
  span.style.cssText = 'position:fixed;top:0;left:0;opacity:0;white-space:pre'
  document.body.append(span)
  // 用户原本的选区先存起来，复制完还原
  const previous: Range[] = []
  for (let i = 0; i < selection.rangeCount; i++) previous.push(selection.getRangeAt(i).cloneRange())
  try {
    const range = document.createRange()
    range.selectNodeContents(span)
    selection.removeAllRanges()
    selection.addRange(range)
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    span.remove()
    selection.removeAllRanges()
    for (const range of previous) selection.addRange(range)
  }
}
