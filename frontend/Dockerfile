# ============================================
# 阶段 1：构建
# ============================================
FROM node:22-alpine AS builder

# 将 pnpm 全局 store 固定到 /pnpm，便于用 BuildKit cache mount 复用依赖缓存（免重复下载）
ENV PNPM_HOME="/pnpm"
ENV PATH="$PNPM_HOME:$PATH"

# 启用 pnpm（corepack 自动读取 package.json 中的 packageManager 版本）
RUN corepack enable

# 配置国内镜像源（加速依赖下载）+ 慢网容错：拉长 fetch 超时与重试次数
# （默认 fetch-timeout 60s，慢网下大包如 sharp-libvips 会中途被 TimeoutError 杀掉）
RUN pnpm config set registry https://registry.npmmirror.com && \
    pnpm config set fetch-timeout 600000 && \
    pnpm config set fetch-retries 5

WORKDIR /app

# 先复制依赖文件，利用 Docker 缓存层
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./

# sharp 的二进制包也走国内镜像
ENV SHARP_DIST_BASE_URL=https://npmmirror.com/mirrors/sharp

# 挂载 pnpm store 缓存：依赖清单（pnpm-lock.yaml）未变时跳过下载，直接复用
RUN --mount=type=cache,id=pnpm-store,target=/pnpm/store \
    pnpm install --frozen-lockfile

# 子路径部署时的应用前缀（如集团发布平台的 /apps/<slug>）：next.config 的 basePath 和
# 手写根路径的补前缀（src/lib/base-path.ts）都读它。内网构建留空
ARG NEXT_PUBLIC_BASE_PATH=""
ENV NEXT_PUBLIC_BASE_PATH=${NEXT_PUBLIC_BASE_PATH}

# 浏览器端 API 地址（构建时 bake 进 JS），默认值可通过 docker build --build-arg 覆盖。
# 带前缀部署时默认取前缀本身：相对路径，浏览器按当前站点解析，镜像不绑定入口的主机和端口，
# NodePort 和正式域名用同一份。前端对它只有字符串拼接、没有 new URL()，服务端代码也不读它，所以相对路径可用
ARG NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_BASE_PATH:-http://192.168.133.3:8000}
ENV NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL}
ARG API_BASE_URL=http://192.168.133.3:8000
ENV API_BASE_URL=${API_BASE_URL}

# 生产 sourcemap：默认开启（保持原有行为），排查完可用 --build-arg ENABLE_SOURCEMAPS=false 关闭以加速构建/减小镜像
ARG ENABLE_SOURCEMAPS=true
ENV ENABLE_SOURCEMAPS=${ENABLE_SOURCEMAPS}

# 部署脚本已在本机执行一次 next typegen + tsc --noEmit；镜像构建显式传入 1 时跳过 Next 内置的重复类型检查
ARG NEXT_SKIP_TYPECHECK=0
ENV NEXT_SKIP_TYPECHECK=${NEXT_SKIP_TYPECHECK}

# 复制源码（.env.production 中的值会被 ARG/ENV 覆盖）
COPY . .

# 执行构建（产生 .next/standalone/）
# 挂载 next 编译缓存（Turbopack cache）：改动某页面时只重编该页面，其余复用。
# id 带项目名前缀：next 的 .next/cache 不是内容寻址（含 ISR fetch-cache），
# 与其他 Next 项目共用同名挂载会串缓存
RUN --mount=type=cache,id=dazah-frontend-next-cache,target=/app/.next/cache \
    pnpm build

# ============================================
# 阶段 2：运行
# ============================================
FROM node:22-alpine AS runner

WORKDIR /app

# 安全：用非 root 用户运行
RUN addgroup --system --gid 1001 nodejs && \
    adduser --system --uid 1001 nextjs

# 从构建阶段复制 standalone 产物
COPY --from=builder /app/.next/standalone ./

# standalone 默认在内部找 .next/static，需要把静态资源复制进去
COPY --from=builder /app/.next/static ./.next/static

# public 目录（favicon 等）
COPY --from=builder /app/public ./public

# 切换到非 root 用户
USER nextjs

EXPOSE 3000

# 子路径部署时的应用前缀，要与构建阶段传入的一致（Server Action 里删 cookie 时按它拼 path）
ARG NEXT_PUBLIC_BASE_PATH=""
ENV NEXT_PUBLIC_BASE_PATH=${NEXT_PUBLIC_BASE_PATH}

# API_BASE_URL 是服务端变量，运行时通过 docker run -e 或 docker-compose environment 覆盖
ENV API_BASE_URL=http://192.168.133.3:8000

CMD ["node", "server.js"]
