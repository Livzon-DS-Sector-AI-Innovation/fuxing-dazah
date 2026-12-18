import { PrecursorReportBoard } from '@/components/warehouse/precursor'

/** 易制毒出库表：时间段由 URL ?start=&end= 带入（由「生成」写入）。 */
export default async function PrecursorOutboundPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  const params = await searchParams
  return (
    <PrecursorReportBoard
      sheet="outbound"
      startDate={typeof params.start === 'string' ? params.start : undefined}
      endDate={typeof params.end === 'string' ? params.end : undefined}
    />
  )
}
