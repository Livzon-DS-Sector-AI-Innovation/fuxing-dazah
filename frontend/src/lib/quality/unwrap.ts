import type { ActionResult } from '@/types/quality'

/**
 * 客户端调用 quality 模块 Server Action 的统一出口：把结构化返回还原成「成功给 data、失败抛 Error」。
 *
 * action 一律返回 ActionResult 而不是 throw——生产构建下 action 抛出的错误会被脱敏成通用文案，
 * 用户看不到后端给的真实原因。这里抛出的是浏览器侧的 Error，文案原样可见。
 */
export async function unwrap<T>(result: Promise<ActionResult<T>>): Promise<T> {
  const res = await result
  if (res.success) return res.data
  throw new Error(res.error)
}
