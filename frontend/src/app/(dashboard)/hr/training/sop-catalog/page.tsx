import { Suspense } from 'react'
import { SopDirectoryClient } from '@/components/hr/sop-directory'

export const metadata = { title: 'SOP目录' }

export default function SopCatalogPage() {
  return (
    <Suspense fallback={<div className="h-64" />}>
      <SopDirectoryClient />
    </Suspense>
  )
}
