import { PrecursorReportBoard } from '@/components/warehouse/precursor'

/** 易制毒平衡表（月度平衡表 + 各物品现存量汇总）：时间段由 URL ?start=&end= 带入。 */
export default async function PrecursorBalancePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const params = await searchParams
  return (
    <PrecursorReportBoard
      sheet="balance"
      startDate={typeof params.start === 'string' ? params.start : undefined}
      endDate={typeof params.end === 'string' ? params.end : undefined}
    />
  )
}
