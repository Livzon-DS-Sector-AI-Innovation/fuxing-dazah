import { Suspense } from 'react'
import FactoryTrainingClient from '@/components/hr/FactoryTrainingClient'

export default function FactoryTrainingPage() {
  return (
    <Suspense fallback={<div className="h-64" />}>
      <FactoryTrainingClient />
    </Suspense>
  )
}
