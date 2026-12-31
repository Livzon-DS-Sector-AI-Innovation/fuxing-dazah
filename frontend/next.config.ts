import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: 'standalone',
  // 子路径部署（集团发布平台的 /apps/<slug>）时由构建参数注入；内网构建留空，行为不变。
  // 手写根路径的补前缀见 src/lib/base-path.ts，与这里取同一个构建参数
  basePath: process.env.NEXT_PUBLIC_BASE_PATH || '',
  turbopack: {
    root: __dirname,
  },
  reactCompiler: true,
  // 部署脚本已先执行一次 next typegen + tsc --noEmit；镜像构建显式传入该变量时跳过 Next 内置的重复类型检查
  typescript: {
    ignoreBuildErrors: process.env.NEXT_SKIP_TYPECHECK === '1',
  },
  // dev 模式跨源白名单：只认精确 hostname 和 *.domain 前缀通配，写 '*' 不生效（曾导致 LAN IP 访问时 hydration 失败、antd 运行时样式缺失）
  // 本机局域网 IP 若变化（DHCP），需同步更新
  allowedDevOrigins: ['127.0.0.1', '192.168.100.7'],

  // 内部部署阶段：默认启用 sourcemap 方便定位错误；用 ENABLE_SOURCEMAPS=false 可关闭以加速构建/减小镜像
  productionBrowserSourceMaps: process.env.ENABLE_SOURCEMAPS !== 'false',

  // 记录 fetch 请求详情，方便排查后端接口问题
  logging: {
    fetches: {
      fullUrl: true,
    },
  },

  experimental: {
    // Server Action 请求体大小限制：与后端工具箱上传上限（api.py MAX_UPLOAD_BYTES=100MB）保持一致，
    // 否则 10-100MB 的文档上传会被 Next.js 在到达后端前以 413 拒绝。
    // 默认仅 1MB，不足以传输手机拍照图片（通常 3-8MB）
    serverActions: {
      bodySizeLimit: '200mb',
    },
    proxyClientMaxBodySize: '200mb',
  },

  // 开发环境代理 API 请求到后端，避免跨端口 cookie 问题
  async rewrites() {
    return [
      {
        source: '/api/:path*',
        destination: 'http://localhost:8000/api/:path*',
      },
    ]
  },

};

export default nextConfig;
