import { cookies } from 'next/headers'
import { NextResponse } from 'next/server'
import type { NextRequest } from 'next/server'
import { withBasePath } from '@/lib/base-path'

/**
 * 从请求头中获取用户实际访问的地址（而非 Docker 容器内部 hostname）。
 * 优先读取反向代理转发的 X-Forwarded-Host，否则使用浏览器发送的 Host 头。
 */
function getOrigin(request: NextRequest): string {
  const forwardedHost = request.headers.get('x-forwarded-host')
  const forwardedProto = request.headers.get('x-forwarded-proto')
  const host = forwardedHost || request.headers.get('host')
  const protocol = forwardedProto || request.nextUrl.protocol.replace(':', '')
  return `${protocol}://${host}`
}

export async function GET(request: NextRequest) {
  const token = request.nextUrl.searchParams.get('token')
  const error = request.nextUrl.searchParams.get('error')
  const origin = getOrigin(request)

  if (error) {
    return NextResponse.redirect(new URL(withBasePath(`/login?error=${error}`), origin))
  }

  if (!token) {
    return NextResponse.redirect(new URL(withBasePath('/login?error=no_token'), origin))
  }

  const cookieStore = await cookies()
  const isHttps = request.nextUrl.protocol === 'https:'
  cookieStore.set('auth_token', token, {
    httpOnly: true,
    secure: isHttps,
    sameSite: 'lax',
    // 子路径部署时限定到入口前缀：入口域名下挂着多个应用，path=/ 会把令牌发给同域名的其它应用。
    // 内网构建时前缀为空，仍是 /。登出（actions/auth.ts）必须用同一个 path 才删得掉
    path: withBasePath('/'),
    maxAge: 60 * 60 * 24 * 7,
  })

  return NextResponse.redirect(new URL(withBasePath('/welcome'), origin))
}
