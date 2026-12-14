'use client'

import { useState } from 'react'
import { Table, Input, Space, App, Button, Select, Tag, Typography } from 'antd'
import { DownloadOutlined, SearchOutlined, EyeOutlined } from '@ant-design/icons'
import { useRouter, useSearchParams } from 'next/navigation'
import { REPORT_AUDIT_META } from '@/types/quality'
import type { ReportAuditStatus, ReportRecord } from '@/types/quality'
import { fetchReportRecords, downloadReportFile } from '@/lib/api/quality'
import { useHasPermission, useQualityQuery } from '@/hooks/quality'
import { unwrap, downloadBlob, getErrMsg } from '@/lib/quality'
import CoaPreviewModal from './CoaPreviewModal'
import { ReportAuditModal } from './ReportAuditModal'

/** 报告单台账：筛选、在线预览、下载，以及待初审报告单的审核。 */
export function ReportRegistry() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const { message } = App.useApp()
  const canAudit = useHasPermission('quality:report:audit')
  const [auditTarget, setAuditTarget] = useState<ReportRecord | null>(null)
  const [page, setPage] = useState(1)
  // 输入草稿与已提交查询分离：只有点「搜索」/回车才发请求（此前每敲一键发一次）
  const [searchDraft, setSearchDraft] = useState('')
  const [search, setSearch] = useState('')
  const [batchDraft, setBatchDraft] = useState('')
  const [batchSearch, setBatchSearch] = useState('')
  const [auditFilter, setAuditFilter] = useState<string | undefined>(
    () => searchParams.get('audit_status') || undefined
  )
  const [previewId, setPreviewId] = useState<string | null>(null)
  const [previewTitle, setPreviewTitle] = useState('')

  const query = useQualityQuery(
    ['quality', 'reports', search, batchSearch, auditFilter, page],
    () => fetchReportRecords(search || undefined, batchSearch || undefined, page, auditFilter),
    { keepPreviousData: true },
  )
  const data = query.data?.data ?? []
  const total = query.data?.meta.total ?? 0

  const handleDownload = async (r: ReportRecord) => {
    try {
      const blob = await unwrap(downloadReportFile(r.id))
      downloadBlob(blob, `COA-${r.batch_number}.docx`)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '下载失败')
    }
  }

  const columns = [
    { title: '流水号', dataIndex: 'serial_no', key: 'serial_no', width: 110,
      render: (v: string | null) => v || '-' },
    { title: '审核', dataIndex: 'audit_status', key: 'audit_status', width: 90,
      render: (v: ReportAuditStatus) => {
        const meta = REPORT_AUDIT_META[v] ?? { color: 'default', label: v }
        return <Tag color={meta.color}>{meta.label}</Tag>
      } },
    { title: '产品', dataIndex: 'product_name', key: 'product_name', width: 150 },
    { title: '批号', dataIndex: 'batch_number', key: 'batch_number', width: 120 },
    { title: '模板', dataIndex: 'template_path', key: 'template_path', ellipsis: true },
    { title: '文件大小', dataIndex: 'file_size', key: 'file_size', width: 100,
      render: (v: number) => v ? `${(v / 1024).toFixed(1)} KB` : '-' },
    { title: '生成时间', dataIndex: 'created_at', key: 'created_at', width: 170,
      render: (v: string) => v ? new Date(v).toLocaleString('zh-CN') : '-' },
    { title: '操作', key: 'actions', width: 210,
      render: (_: unknown, r: ReportRecord) => (
        <Space size={4}>
          {canAudit && r.task_status !== null && r.audit_status === 'pending' && (
            <Button size="small" type="primary" onClick={() => setAuditTarget(r)}>审核</Button>
          )}
          <Button size="small" icon={<EyeOutlined />}
            onClick={() => { setPreviewId(r.id); setPreviewTitle(`报告单预览（批号 ${r.batch_number}）`) }}
            disabled={!r.file_path}>
            预览
          </Button>
          <Button size="small" icon={<DownloadOutlined />}
            onClick={() => { void handleDownload(r) }} disabled={!r.file_path}>
            下载
          </Button>
          {r.test_task_id && r.task_status !== null && (
            <Button size="small" type="link"
              onClick={() => router.push(`/quality/task/${r.test_task_id}`)}>
              查看任务
            </Button>
          )}
          {r.test_task_id && r.task_status === null && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>任务已删除</Typography.Text>
          )}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Input placeholder="搜索产品名称" allowClear value={searchDraft}
          onChange={(e) => setSearchDraft(e.target.value)}
          onPressEnter={() => { setSearch(searchDraft); setPage(1) }}
          style={{ width: 200 }} prefix={<SearchOutlined />} />
        <Select
          placeholder="审核状态"
          allowClear
          style={{ width: 120 }}
          value={auditFilter}
          onChange={(v) => { setAuditFilter(v); setPage(1) }}
          options={[
            { label: '待初审', value: 'pending' },
            { label: '已通过', value: 'approved' },
            { label: '已退回', value: 'rejected' },
          ]}
        />
        <Input placeholder="批号" allowClear value={batchDraft}
          onChange={(e) => setBatchDraft(e.target.value)}
          onPressEnter={() => { setBatchSearch(batchDraft); setPage(1) }}
          style={{ width: 160 }} />
        <Button type="primary" onClick={() => { setSearch(searchDraft); setBatchSearch(batchDraft); setPage(1) }}>搜索</Button>
      </Space>

      <Table columns={columns} scroll={{ x: 960 }}
        dataSource={data}
        rowKey="id"
        // 首次加载才遮罩：翻页时 isFetching 会把 keepPreviousData 的旧数据也蒙上，每页闪一次
        loading={query.isLoading}
        pagination={{ current: page, pageSize: 20, total, onChange: (p) => setPage(p) }}
        size="small" />

      <ReportAuditModal
        key={auditTarget?.id ?? 'closed'}
        report={auditTarget}
        onClose={() => setAuditTarget(null)}
        onPreview={(r) => { setPreviewId(r.id); setPreviewTitle(`报告单预览（批号 ${r.batch_number}）`) }}
      />

      <CoaPreviewModal
        open={!!previewId}
        reportId={previewId}
        title={previewTitle}
        onClose={() => setPreviewId(null)}
      />
    </div>
  )
}
