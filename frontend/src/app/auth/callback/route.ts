import { cookies } from 'next/headers'
import { NextResponse } from 'next/server'
import type { NextRequest } from 'next/server'
import { safeNextPath } from '@/lib/safe-next'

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
    return NextResponse.redirect(new URL(`/login?error=${error}`, origin))
  }

  if (!token) {
    return NextResponse.redirect(new URL('/login?error=no_token', origin))
  }

  const cookieStore = await cookies()
  const isHttps = request.nextUrl.protocol === 'https:'
  cookieStore.set('auth_token', token, {
    httpOnly: true,
    secure: isHttps,
    sameSite: 'lax',
    path: '/',
    maxAge: 60 * 60 * 24 * 7,
  })

  // 登录后回跳原页（L2-02）：后端 state 带回来的 next 再校验一遍（第三道），
  // 不带或不安全时回默认工作台
  const next = safeNextPath(request.nextUrl.searchParams.get('next'))
  return NextResponse.redirect(new URL(next ?? '/welcome', origin))
}
