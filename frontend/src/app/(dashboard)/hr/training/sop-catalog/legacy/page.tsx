import { Suspense } from 'react'
import Link from 'next/link'
import { SopCatalogManager } from '@/components/hr/sop-catalog'

export const metadata = { title: 'SOP目录（旧版）' }

// 旧版 SOP 目录：重制后的 SOP目录（岗位管理目录 / SOP目录 / 过时文件库）在上一级路径；
// 「新员工入职培训」的培训内容目前仍从这里的旧表取，所以整页保留。
export default function LegacySopCatalogPage() {
  return (
    <Suspense fallback={<div className="h-64" />}>
      <SopCatalogManager
        title="SOP目录（旧版）"
        description="维护各部门、各岗位需要培训的 SOP 文件；「新员工入职培训」的培训内容从这里取"
        notice={(
          <div className="rounded-[var(--rounded-lg)] border border-[var(--color-hairline)] bg-[var(--color-surface-soft)] px-4 py-3 text-[13px] leading-relaxed text-[var(--color-charcoal)]">
            这是旧版 SOP 目录。「新员工入职培训」的培训内容目前仍从这里取；重制后的
            <Link
              href="/hr/training/sop-catalog"
              className="mx-1 font-medium text-[var(--color-link-blue)] underline underline-offset-2"
            >
              SOP目录
            </Link>
            （上传 GMP 文件目录、岗位管理目录、过时文件库）另行维护，两边暂不互通。
          </div>
        )}
      />
    </Suspense>
  )
}
