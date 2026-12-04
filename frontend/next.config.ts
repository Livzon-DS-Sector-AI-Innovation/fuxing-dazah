import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: 'standalone',
  turbopack: {
    root: __dirname,
  },
  reactCompiler: true,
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
      // 与证件批量导入 ZIP 上限（certificate_batch_import.py MAX_ZIP_SIZE=200MB）对齐，
      // 否则 100–200MB 的 ZIP 会被 Next 在到达后端前以英文报错拒绝且被生产构建脱敏
      bodySizeLimit: '200mb',
    },
    // proxy.ts 命中的每个带请求体的请求，Next 都会先把请求体完整克隆一份再交给下游（与 proxy 里
    // 读不读 body 无关）。克隆缓冲默认只有 10MB，超出部分直接丢弃——被截断的 multipart 到不了
    // 上面的 bodySizeLimit 检查，直接报「Unexpected end of form」。必须与 bodySizeLimit 同步放大。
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
