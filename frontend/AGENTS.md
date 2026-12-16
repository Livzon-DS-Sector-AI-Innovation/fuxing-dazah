阅读目录下AGENTS.local.md

# 项目说明

原料药厂管理系统，Next.js 16 App Router，TypeScript。
后端为独立的 Python FastAPI 服务，地址见 .env.local 的 API_BASE_URL。
UI或组件样式务必遵守：@DESIGN.md
你使用的技术和函数调用的方式可能有些过时，请使用context7获取最新技术文档。
使用antd组件和配置时，使用context7查询最新参数文档。

## 技术栈
使用pnpm做包管理工具

- Next.js 16 + React 19 + TypeScript + Tailwind CSS
- 组件库：Ant Design V6（antd）
- 状态管理：Zustand（stores/ 目录）
- 服务端数据请求：直接 fetch（Server Component 内）
- 客户端数据请求：React Query（@tanstack/react-query）
- 表单：Ant Design Form（rules 校验）

## 目录职责

- app/(dashboard)/<模块>/     路由页面，只做数据获取和布局组装
- components/<模块>/          该模块所有 UI 组件
- components/shared/          公共组件，不要擅自修改，如需新增找架构负责人
- actions/<模块>.ts           该模块的 Server Actions 写操作（存量模式）
- stores/<模块>.ts            该模块客户端状态
- types/<模块>.ts             该模块 TypeScript 类型
- lib/                        基础设施，只允许修改自己负责模块的部分

## actions、stores、types 目录说明

内容多时按职责拆子目录，通过 index.ts 统一导出。
引用时始终从 index.ts 层导入，不进入子文件内部。

例：
✓ import { createBatch } from '@/actions/production'
✗ import { createBatch } from '@/actions/production/batch'

## Server vs Client 组件规则

page.tsx 默认是 Server Component，不加 'use client'。
只有以下情况才加 'use client'：
- 用了 useState / useEffect / 事件处理器
- 用了浏览器 API
- 用了 Zustand store

Client 组件放在 components/<模块>/ 里，page.tsx 只负责拿数据然后传给 Client 组件。

正确写法：
\`\`\`tsx
// app/(dashboard)/production/page.tsx（Server Component）
export default async function Page() {
  const data = await fetch(`${process.env.API_BASE_URL}/production/batches`, {
    headers: { Authorization: `Bearer ${await getServerToken()}` },
    next: { revalidate: 60 }
  }).then(r => r.json())
  
  return <BatchTable initialData={data} />  // BatchTable 是 Client 组件
}
\`\`\`

## 模块边界规则（重要）

不允许跨模块直接 import 组件内部文件。
如果需要用其他模块的东西，只能从该模块的 index.ts 导入。

禁止：
\`\`\`ts
import { BatchForm } from '@/components/production/BatchForm'  // 进入了模块内部
\`\`\`

允许：
\`\`\`ts
import { BatchTable } from '@/components/production'  // 通过 index.ts
\`\`\`

## 环境变量规则

Next.js 只有 `NEXT_PUBLIC_` 前缀的变量会打包到客户端 bundle 中，没有前缀的变量仅在服务端可用。

| 场景 | 使用变量 | 说明 |
|------|---------|------|
| Server Component（page.tsx） | `process.env.API_BASE_URL` | 服务端可用，无需前缀 |
| Server Actions（actions/） | `process.env.API_BASE_URL` | 服务端可用，无需前缀 |
| Client Component（'use client'） | `process.env.NEXT_PUBLIC_API_BASE_URL` | **必须**用 NEXT_PUBLIC_ 前缀，否则浏览器中为 undefined |
| lib/api/ 中被 Client Component 引用 | `process.env.NEXT_PUBLIC_API_BASE_URL` | 同上，只要可能被客户端组件调用就必须用前缀 |

`.env.local` 中两个变量需保持一致：
```
API_BASE_URL=http://localhost:8000
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
```

## useEffect 中禁止同步 setState

**反模式：在 effect 里同步调用 setState 将 props 复制到 state。**

```tsx
// ❌ 坏：effect 里同步 setState → 触发 cascading render
useEffect(() => {
  if (open && props.productId) {
    setSelectedId(props.productId)     // props → state 拷贝
    setStages(props.stages ?? [])      // 同上
  }
}, [open, props.productId, props.stages])
```

流程：`setOpen(true)` → 渲染#1 → effect 触发 → `setSelectedId` + `setStages` → 渲染#2。一次操作两次渲染。

**三类常见场景及修正：**

| 场景 | 反模式 | 修正 |
|------|--------|------|
| 弹窗/表单初始化 | effect 监听 `open`，设初始 state | 在打开事件处理器里一次性设好，React 18 自动批处理 |
| 派生计算 | `useEffect` 监听 A/B，算出 C 写入 state | 渲染期间直接计算：`const c = a + b`，昂贵的用 `useMemo` |
| props 变化重置 state | effect 监听 props，重新 setState | 给组件加 `key={props.id}`，变化时自动卸载重建 |

```tsx
// ✅ 好：初始化逻辑放在事件处理器
const handleOpen = () => {
  setSelectedId(props.productId ?? undefined)
  setStages(props.stages ?? [])
  form.setFieldsValue({ ... })
  setOpen(true)
}
// effect 删掉，不需要了
```

**判断标准：effect 里的 setState 是不是在"同步响应某个 props/state 变化"？如果是，大概率应该改成派生计算或事件处理器初始化。**

## 数据请求与写操作

两种并存模式：

1. **客户端直连（主力模式）**：`lib/api/<模块>.ts` 用 `lib/http-client.ts` 的 `apiGet/apiPost/apiPut/apiDelete` 统一携带 token 调用后端，读和写（POST/PUT/DELETE）都走这条路，配合 React Query（模块级 QueryProvider + useQuery）使用。equipment、qa、meter、inspection 等模块采用此模式，新页面优先走这条路。

   **文件类请求（FormData 上传 / 二进制下载）不能走 `apiPost`**：它会把 body `JSON.stringify` 并强制 `Content-Type: application/json`，文件会静默变空且请求照样发出。按 `lib/api/qa/coa.ts` 的写法在模块内用原生 `fetch` + `credentials: 'include'`，不手设 Content-Type（multipart 边界由 fetch 自动生成）。

2. **Server Actions（存量模式）**：`actions/<模块>.ts` 服务端代理调用后端后 `revalidatePath`。注意 `'use server'` 里 throw 的错误消息在生产构建会被脱敏成 digest 文案（本地测不出），必须结构化返回 `{ success, data } | { success, error }`。

**新增 Server Action 的判据（存量模块新增代码同样适用）**，只满足以下之一才写进 `actions/`：

- 会话/cookie 相关：需要读写 httpOnly cookie、调用 redirect（如 auth.ts 登录登出）
- 需要服务端保密的凭据（不能下发浏览器的 secret）
- 写操作完成后确实需要 revalidatePath 刷新 Server Component 初始数据

其余一律走 lib/api 直连。两条硬禁令：

- **文件上传/大 body 禁止新增 action**：Server Action 请求体默认上限 1MB，目前全靠 next.config.ts `experimental.serverActions.bodySizeLimit` / `proxyClientMaxBodySize` 兜底，不要再扩大依赖面
- **读操作禁止新增 action**：享受不到 React Query 的缓存/去重/轮询，且 Server Action 在客户端逐个串行派发（Promise.all 也不并行）

```ts
// lib/api/<模块>.ts —— 客户端直连示例
import { apiPost } from '@/lib/http-client'

export async function createWorkOrder(data: CreateWorkOrderInput): Promise<WorkOrder> {
  return apiPost(`${API_BASE_URL}/api/v1/equipment/work-orders`, data)
}
```

## 提交代码
使用git将代码push到远程仓库前，必须先使用pnpm build命令保证无任何错误。

## 不允许修改的文件

以下文件只有架构负责人可以修改，如有需求提 PR 说明原因：
- src/proxy.ts
- src/app/layout.tsx
- src/components/shared/ 下所有文件
- src/hooks/usePermission.ts

## 命名规范

- 组件文件：PascalCase（BatchTable.tsx）
- 非组件文件：camelCase（useBatch.ts、batchApi.ts）
- 类型名：PascalCase（BatchStatus、CreateBatchInput）
- Server Action 函数：动词开头（createBatch、updateBatch、submitApproval）
- API 请求函数放在 lib/api/<模块>.ts，函数名以 fetch 开头（fetchBatches、fetchBatchById）

## 新增页面的步骤

1. 在 app/(dashboard)/<模块>/ 下新建目录和 page.tsx
2. page.tsx 里 fetch 数据，传给 components/<模块>/ 里的组件
3. 组件写在 components/<模块>/ 里，需要交互的加 'use client'
4. 数据请求（含写操作）一律写在 lib/api/<模块>.ts；只有满足上方「新增 Server Action 判据」才写 actions/<模块>.ts（存量模块也不再沿用 action 模式堆新代码）
5. 类型定义更新到 types/<模块>.ts
6. 新增的对外组件记得在 components/<模块>/index.ts 里导出

