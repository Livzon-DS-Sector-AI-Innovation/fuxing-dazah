import type { ActionResult } from '@/types/quality'

/**
 * 调用 quality 模块直连请求函数（lib/api/quality）的统一出口：把结构化返回还原成「成功给 data、失败抛 Error」。
 *
 * 请求函数一律返回 ActionResult 而不是 throw——这是模块的既有契约，hooks/quality 也依赖它。
 * 当初这样定是因为走 Server Action 时抛出的错误会在生产构建里被脱敏成通用文案，用户看不到
 * 后端给的真实原因。这里抛出的是浏览器侧的 Error，文案原样可见。
 */
export async function unwrap<T>(result: Promise<ActionResult<T>>): Promise<T> {
  const res = await result
  if (res.success) return res.data
  throw new Error(res.error)
}
