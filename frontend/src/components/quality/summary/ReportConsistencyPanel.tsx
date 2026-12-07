'use client'

import { Typography, theme } from 'antd'
import type { ReportConsistency } from '@/types/quality'

/** 报告单审核弹窗里的一致性校验结果：全部一致显示通过，否则逐类列出不一致项。 */
export function ReportConsistencyPanel({ consistency }: { consistency: ReportConsistency }) {
  const { token } = theme.useToken()
  const calc = consistency.calc_mismatches ?? []
  const peaks = consistency.peak_area_mismatches ?? []
  const clean = consistency.parsed_mismatches.length === 0 && consistency.standard_drifts.length === 0 && calc.length === 0 && peaks.length === 0
  return (
    <div style={{ border: `1px solid ${token.colorWarning}`, borderRadius: 4, padding: 8 }}>
      {clean ? (
        <Typography.Text type="success" style={{ display: 'block' }}>一致性校验通过</Typography.Text>
      ) : (
        <>
          {consistency.parsed_mismatches.length > 0 && (
            <Typography.Text type="warning" style={{ display: 'block' }}>
              填报值与解析记录不一致 {consistency.parsed_mismatches.length} 项：
              {consistency.parsed_mismatches.map((m) => `${m.item_name}（填报 ${m.report_value} / 解析 ${m.parsed_value}）`).join('；')}
            </Typography.Text>
          )}
          {consistency.standard_drifts.length > 0 && (
            <Typography.Text type="warning" style={{ display: 'block' }}>
              任务快照与现行标准不一致 {consistency.standard_drifts.length} 项：
              {consistency.standard_drifts.map((d) => `${d.item_name}（快照 ${d.snapshot_text} / 现行 ${d.current_text}）`).join('；')}
            </Typography.Text>
          )}
          {calc.length > 0 && (
            <Typography.Text type="warning" style={{ display: 'block' }}>
              图谱链路复算不一致 {calc.length} 项：
              {calc.map((m) => `${m.item_name}（填报 ${m.report_value} / 复算 ${m.recomputed_value}）`).join('；')}
              （检验员可能有意修改，仅提示）
            </Typography.Text>
          )}
          {peaks.length > 0 && (
            <Typography.Text type="warning" style={{ display: 'block' }}>
              计算表峰面积与图谱峰表不一致 {peaks.length} 项：
              {peaks.map((m) => `${m.input_key}=${m.input_value}（峰表未找到该值）`).join('；')}
            </Typography.Text>
          )}
        </>
      )}
    </div>
  )
}
