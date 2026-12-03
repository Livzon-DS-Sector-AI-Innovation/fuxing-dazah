import { PageHeading } from '@/components/shared/PageHeading'
import { LcRecordDetail } from '@/components/quality/lc/LcRecordDetail'

// 页头保持按请求渲染
export const dynamic = 'force-dynamic'

export default async function RecordDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  return (
    <>
      <PageHeading title="液相解析记录" subtitle="报告单在检验任务填报完成并复核通过后生成（含全部检验项目），本页仅展示解析留痕。" />
      <LcRecordDetail id={id} />
    </>
  )
}
