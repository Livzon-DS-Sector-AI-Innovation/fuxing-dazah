import type { DailyReportItem, MonthlyReportSummary } from '@/types/quality'

// xlsx 包比较大（几百 KB），报告单流水只有两个导出函数用到：用到时才加载，不进首屏包。
// 导入失败（如弱网拆不到分包）由调用方提示。
async function writeSheet(rows: Record<string, unknown>[], sheetName: string, filename: string) {
  const XLSX = await import('xlsx')
  const wb = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(rows), sheetName)
  XLSX.writeFile(wb, filename)
}

/** 按日导出报告单流水。 */
export function exportDailyReportsXlsx(rows: DailyReportItem[], filename: string) {
  return writeSheet(
    rows.map((r) => ({
      '流水号': r.serial_no,
      '产品名称': r.product_name,
      '批号': r.batch_number,
      '模板': r.template_path,
      '时间': r.created_at,
    })),
    '报告单流水',
    filename,
  )
}

/** 按月导出报告单流水（每天的全部流水明细，带日期列）。 */
export function exportMonthlyReportsXlsx(monthly: MonthlyReportSummary, filename: string) {
  return writeSheet(
    monthly.days.flatMap((d) =>
      d.items.map((r) => ({
        '日期': d.date,
        '流水号': r.serial_no,
        '产品名称': r.product_name,
        '批号': r.batch_number,
        '模板': r.template_path,
        '时间': r.created_at,
      })),
    ),
    '月度流水',
    filename,
  )
}
