/**
 * 站内跳转的交叉淡入：名册（含抽屉）→ 完整档案页、以及返回时，用浏览器 View Transitions
 * 把旧画面平滑过渡到新画面，而不是硬切或整页重载。
 *
 * Next 16.2 的路由没有提供过渡挂钩，这里自己桥接：先定格旧画面并发起跳转，
 * 目标页面首屏数据渲染完调 settleNavigation() 后再定格新画面，中间由浏览器做交叉淡入。
 * 不支持的浏览器、或系统开了「减少动态效果」时直接跳。
 */

// 目标页首屏超过这个时间还没好就不再定格旧画面：先过渡到它的加载态，别让人干等
const SETTLE_TIMEOUT_MS = 500

/** 等目标页面收尾的那一笔过渡：调用后浏览器定格新画面 */
let settle: (() => void) | null = null
/** 有一次带过渡的跳转正在进行（含已超时放行、目标页还没报到的情况） */
let inFlight = false
let lastFinished: Promise<void> = Promise.resolve()

const canTransition = () =>
  typeof document !== 'undefined'
  && typeof document.startViewTransition === 'function'
  && !window.matchMedia('(prefers-reduced-motion: reduce)').matches

/** 带修饰键 / 非左键的点击是「新标签页打开」等浏览器行为，不拦截 */
export function isPlainClick(e: { button: number; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean }) {
  return e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey
}

/**
 * 站内跳转并做交叉淡入。step 里发跳转（router.push / router.back）；
 * 目标页面首屏渲染后调 settleNavigation()。
 */
export function navigateWithTransition(step: () => void) {
  if (!canTransition()) { step(); return }
  settle?.() // 上一笔过渡还没收尾就先放行，别叠在一起
  inFlight = true
  const transition = document.startViewTransition(() => new Promise<void>((resolve) => {
    // 目标页迟迟不报到（加载失败、被拦回登录页）也不能把画面卡死
    const timer = window.setTimeout(() => { settle = null; resolve() }, SETTLE_TIMEOUT_MS)
    settle = () => { window.clearTimeout(timer); settle = null; resolve() }
    step()
  }))
  // 过渡被打断（页面切到后台、开发模式编译太慢等）时浏览器会让这几个 promise reject，
  // 画面照常更新；这里不关心结果，接住以免冒成未处理错误
  transition.ready.catch(() => undefined)
  transition.updateCallbackDone.catch(() => undefined)
  lastFinished = transition.finished.catch(() => undefined).then(() => undefined)
}

/**
 * 目标页面首屏数据渲染后调用。返回 true 表示这次进入页面带着过渡
 * （即使过渡已超时放行）——调用方据此在动画结束后把焦点交给新页面
 */
export function settleNavigation(): boolean {
  const hadTransition = inFlight
  inFlight = false
  settle?.()
  return hadTransition
}

/** 过渡动画结束后 resolve（用于把焦点交给新页面）；没有过渡时立即 resolve */
export function afterNavigationTransition(): Promise<void> {
  return lastFinished
}
