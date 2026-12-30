/**
 * 应用挂载的路径前缀，与 next.config.ts 的 basePath 取自同一个构建参数：
 * 内网构建为空串，集团发布平台的子路径版为 /apps/<slug>。
 *
 * next/link、router.push、next/navigation 的 redirect() 会自动带前缀；
 * 手写的站点根路径（window.location、NextResponse.redirect、cookie 的 path）要用 withBasePath 补上。
 */
export const APP_BASE_PATH = process.env.NEXT_PUBLIC_BASE_PATH ?? ''

export function withBasePath(path: string): string {
  return `${APP_BASE_PATH}${path}`
}
