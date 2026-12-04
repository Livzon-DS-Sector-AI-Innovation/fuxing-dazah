'use client'

import { useState } from 'react'
import { Card, Table, DatePicker, Space, Button, App, Segmented, Input, Tag, Typography } from 'antd'
import { PrinterOutlined, SearchOutlined, DownloadOutlined, FileExcelOutlined, EyeOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { REPORT_AUDIT_META } from '@/types/quality'
import type { DailyReportItem, MonthlyReportSummary, ReportAuditStatus } from '@/types/quality'
import { fetchDailyReports, fetchMonthlyReports, downloadReportFile } from '@/actions/quality'
import { useHasPermission, useQualityQuery } from '@/hooks/quality'
import { unwrap, downloadBlob, getErrMsg, exportDailyReportsXlsx, exportMonthlyReportsXlsx } from '@/lib/quality'
import CoaPreviewModal from './CoaPreviewModal'

type ViewMode = 'day' | 'month'

/** 报告单流水：按日或按月查询流水号，支持打印存档与 Excel 导出。 */
export function SerialRegistry() {
  const canView = useHasPermission('quality:report:read')
  const { message } = App.useApp()
  const [viewMode, setViewMode] = useState<ViewMode>('day')
  const [date, setDate] = useState(dayjs())
  const [month, setMonth] = useState(dayjs())
  const [previewId, setPreviewId] = useState<string | null>(null)
  const [previewTitle, setPreviewTitle] = useState('')
  // 产品筛选（草稿/提交两态：点搜索才生效）
  const [productDraft, setProductDraft] = useState('')
  const [productSearch, setProductSearch] = useState('')

  const dayKey = date.format('YYYY-MM-DD')
  const monthKey = month.format('YYYY-MM')
  const product = productSearch || undefined
  const dayQuery = useQualityQuery(
    ['quality', 'report-serial', 'day', dayKey, product],
    () => fetchDailyReports(dayKey, product),
    { enabled: viewMode === 'day' },
  )
  const monthQuery = useQualityQuery(
    ['quality', 'report-serial', 'month', monthKey, product],
    () => fetchMonthlyReports(monthKey, product),
    { enabled: viewMode === 'month' },
  )
  const loading = viewMode === 'day' ? dayQuery.isFetching : monthQuery.isFetching
  const data = dayQuery.data?.data ?? []
  const monthly = monthQuery.data?.data

  const openPreview = (r: DailyReportItem) => {
    setPreviewId(r.report_id)
    setPreviewTitle(`报告单预览（${r.serial_no}｜批号 ${r.batch_number}）`)
  }

  const handleDownload = async (r: DailyReportItem) => {
    try {
      const blob = await unwrap(downloadReportFile(r.report_id))
      downloadBlob(blob, `COA-${r.batch_number}.docx`)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '下载失败')
    }
  }

  const handleExport = async () => {
    if (!data.length) {
      message.warning('当日暂无流水记录可导出')
      return
    }
    try {
      await exportDailyReportsXlsx(data, `报告单流水-${date.format('YYYYMMDD')}.xlsx`)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '导出失败')
    }
  }

  const handleExportMonth = async () => {
    if (!monthly || !monthly.total) {
      message.warning('当月暂无流水记录可导出')
      return
    }
    try {
      await exportMonthlyReportsXlsx(monthly, `报告单流水-${monthly.month}.xlsx`)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '导出失败')
    }
  }

  const itemColumns = [
    { title: '流水号', dataIndex: 'serial_no', key: 'serial_no', width: 110 },
    { title: '审核', dataIndex: 'audit_status', key: 'audit_status', width: 80,
      render: (v: ReportAuditStatus) => {
        const meta = REPORT_AUDIT_META[v] ?? { color: 'default', label: v }
        return <Tag color={meta.color}>{meta.label}</Tag>
      } },
    { title: '产品名称', dataIndex: 'product_name', key: 'product_name', ellipsis: true },
    { title: '批号', dataIndex: 'batch_number', key: 'batch_number', width: 140 },
    { title: '模板', dataIndex: 'template_path', key: 'template_path', width: 140, ellipsis: true },
    { title: '时间', dataIndex: 'created_at', key: 'created_at', width: 90 },
    {
      title: '操作', key: 'actions', width: 160,
      render: (_: unknown, r: DailyReportItem) => (
        <Space size={4}>
          <Button size="small" icon={<EyeOutlined />} onClick={() => openPreview(r)}>预览</Button>
          <Button size="small" icon={<DownloadOutlined />} onClick={() => { void handleDownload(r) }}>下载</Button>
        </Space>
      ),
    },
  ]

  const monthColumns = [
    { title: '日期', dataIndex: 'date', key: 'date', width: 130 },
    { title: '份数', dataIndex: 'count', key: 'count', width: 80 },
    {
      title: '流水号范围', key: 'serial_range', ellipsis: true,
      render: (_: unknown, d: MonthlyReportSummary['days'][number]) => {
        const serials = d.items.map((i) => i.serial_no).filter((s) => s !== '-')
        if (!serials.length) return '-'
        const sorted = [...serials].sort()
        return sorted.length === 1 ? sorted[0] : `${sorted[0]} ~ ${sorted[sorted.length - 1]}`
      },
    },
  ]

  if (!canView) {
    return <Typography.Paragraph type="secondary">没有查看报告单流水的权限</Typography.Paragraph>
  }

  return (
    <div className="space-y-4">
      <style>{`
        @media print {
          body * { visibility: hidden; }
          #serial-print-area, #serial-print-area * { visibility: visible; }
          #serial-print-area { position: absolute; left: 0; top: 0; width: 100%; }
          #serial-print-area table { width: 100%; border-collapse: collapse; font-size: 13px; }
          #serial-print-area th, #serial-print-area td { border: 1px solid #333; padding: 6px 10px; text-align: left; }
        }
      `}</style>

      <Space style={{ marginBottom: 16 }} wrap>
        <Segmented
          value={viewMode}
          onChange={(v) => setViewMode(v as ViewMode)}
          options={[{ label: '按日', value: 'day' }, { label: '按月', value: 'month' }]}
        />
        {viewMode === 'day' ? (
          <DatePicker value={date} onChange={(d) => d && setDate(d)} allowClear={false} />
        ) : (
          <DatePicker
            picker="month"
            value={month}
            onChange={(d) => d && setMonth(d)}
            allowClear={false}
          />
        )}
        <Input
          placeholder="产品名称筛选（可选）"
          allowClear
          value={productDraft}
          onChange={(e) => setProductDraft(e.target.value)}
          onPressEnter={() => setProductSearch(productDraft)}
          style={{ width: 180 }}
        />
        <Button type="primary" icon={<SearchOutlined />} onClick={() => setProductSearch(productDraft)}>查询</Button>
        {viewMode === 'day' ? (
          <>
            <Button icon={<FileExcelOutlined />} onClick={() => { void handleExport() }}>导出 Excel</Button>
            <Button icon={<PrinterOutlined />} onClick={() => window.print()}>打印</Button>
          </>
        ) : (
          <Button icon={<FileExcelOutlined />} onClick={() => { void handleExportMonth() }}>导出当月 Excel</Button>
        )}
      </Space>

      {/* 打印区：纯表格版式（打印模板接入后替换为模板样式）。
          注意：不能再用 inline display:none（会压过 @media print 规则导致打印空白），
          改为 Tailwind 的 hidden + print:block。 */}
      <div id="serial-print-area" className="hidden print:block">
        <h2 style={{ textAlign: 'center' }}>{date.format('YYYY-MM-DD')} 报告单流水</h2>
        <table>
          <thead>
            <tr><th>流水号</th><th>产品名称</th><th>批号</th><th>模板</th><th>时间</th></tr>
          </thead>
          <tbody>
            {data.map((r) => (
              <tr key={r.report_id}>
                <td>{r.serial_no}</td>
                <td>{r.product_name}</td>
                <td>{r.batch_number}</td>
                <td>{r.template_path}</td>
                <td>{r.created_at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {viewMode === 'day' ? (
        <Card size="small" title={`${date.format('YYYY-MM-DD')} 报告单流水（${data.length} 份）`}>
          <Table
            rowKey="report_id"
            scroll={{ x: 800 }}
            columns={itemColumns}
            dataSource={data}
            loading={loading}
            size="small"
            pagination={false}
          />
        </Card>
      ) : (
        <Card size="small" title={`${monthly?.month || month.format('YYYY-MM')} 月度流水汇总（共 ${monthly?.total ?? 0} 份，${monthly?.days.length ?? 0} 个出报日）`}>
          <Table
            rowKey="date"
            columns={monthColumns}
            dataSource={monthly?.days || []}
            loading={loading}
            size="small"
            pagination={false}
            expandable={{
              expandedRowRender: (d) => (
                <Table
                  rowKey="report_id"
                  scroll={{ x: 800 }}
                  columns={itemColumns}
                  dataSource={d.items}
                  size="small"
                  pagination={false}
                />
              ),
            }}
          />
        </Card>
      )}

      <CoaPreviewModal
        open={!!previewId}
        reportId={previewId}
        title={previewTitle}
        onClose={() => setPreviewId(null)}
      />
    </div>
  )
}
