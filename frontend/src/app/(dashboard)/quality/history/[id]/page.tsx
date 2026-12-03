import { PageHeading } from '@/components/shared/PageHeading'
import { LcRecordDetail } from '@/components/quality/lc/LcRecordDetail'

// 保持按请求渲染：页面里有按当前日期渲染的内容，构建期静态化会与浏览器水合结果不一致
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
