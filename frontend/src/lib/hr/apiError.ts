/**
 * 从后端错误响应体中提取可展示的文案（仅接受字符串）。
 * hr 的服务端请求封装（actions/hr/_helpers.ts）与浏览器上传封装（lib/api/hr/_http.ts）共用，
 * 保证两条通道给用户的提示文案一致。
 */
export async function extractErrorMessage(response: Response): Promise<string> {
  try {
    const err = await response.json()
    if (typeof err?.message === 'string' && err.message) return err.message
    if (typeof err?.detail === 'string' && err.detail) return err.detail
    if (Array.isArray(err?.detail) && err.detail.length > 0) {
      // FastAPI 校验错误：[{ loc: [...], msg }]，带上字段位置便于定位
      return err.detail.map((e: { loc?: unknown[]; msg?: string }) => `${e.loc?.join('.') || ''}: ${e.msg}`).join('; ')
    }
  } catch { /* 非 JSON 响应体 */ }
  return ''
}
