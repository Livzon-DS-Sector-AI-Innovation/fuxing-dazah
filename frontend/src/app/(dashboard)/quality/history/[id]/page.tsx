'use client'

import { useEffect, useState, use } from 'react'
import { Spin, App, Button, Space, Card, Descriptions, Table, Typography, Tag } from 'antd'
import { ArrowLeftOutlined } from '@ant-design/icons'
import { useRouter } from 'next/navigation'
import { LcReportView } from '@/components/quality'
import type { InspectionRecordDetail } from '@/types/quality'
import { fetchInspectionRecord } from '@/actions/quality'
import { unwrap } from '@/lib/quality'

export default function RecordDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params)
  const router = useRouter()
  const { message } = App.useApp()
  // 结果连同所属 id 一起存：同路由切换 id 时，旧 id 的结果自动视为「加载中」
  //（此前 loading 只会从 true 变 false，换 id 后会先显示上一条记录）
  const [state, setState] = useState<{ id: string; detail: InspectionRecordDetail | null } | null>(null)

  useEffect(() => {
    let cancelled = false
    unwrap(fetchInspectionRecord(id))
      .then((detail) => { if (!cancelled) setState({ id, detail }) })
      .catch(() => {
        if (cancelled) return
        message.error('加载失败')
        setState({ id, detail: null })
      })
    return () => { cancelled = true }
  }, [id, message])

  const loading = state?.id !== id
  const detail = loading ? null : state.detail

  if (loading) return <Spin size="large" style={{ marginTop: 100 }} />

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Button icon={<ArrowLeftOutlined />} onClick={() => router.back()}>返回</Button>
      </Space>
      <Typography.Paragraph type="secondary">
        报告单在检验任务填报完成并复核通过后生成（含全部检验项目），本页仅展示解析留痕。
      </Typography.Paragraph>
      {detail && detail.source === 'calc_form' && detail.raw_data && (
        <Card size="small" title={<span>在线计算表提交快照 <Tag color="blue">calc_form</Tag></span>} style={{ marginBottom: 16 }}>
          <Descriptions size="small" column={3} style={{ marginBottom: 8 }}>
            <Descriptions.Item label="表号">{String((detail.raw_data as Record<string, unknown>).table_no ?? '-')}</Descriptions.Item>
            <Descriptions.Item label="检验日期">{String((detail.raw_data as Record<string, unknown>).record_date ?? '-')}</Descriptions.Item>
            <Descriptions.Item label="批号">{detail.batch_number}</Descriptions.Item>
          </Descriptions>
          {Boolean(detail.raw_data.computed) && typeof detail.raw_data.computed === 'object' && (
            <Table
              rowKey="std_name" size="small" pagination={false}
              dataSource={(detail.raw_data.computed as { items?: { label: string; value: number | null; nd?: boolean; detail?: string }[] }).items ?? []}
              columns={[
                { title: '项目', dataIndex: 'label', width: 180 },
                { title: '计算结果', dataIndex: 'value', width: 120, render: (v: number | null, r: { nd?: boolean }) => v != null ? <Typography.Text strong>{v.toFixed(4)}{r.nd ? '（未检出）' : ''}</Typography.Text> : '-' },
                { title: '明细', dataIndex: 'detail', ellipsis: true },
              ]}
            />
          )}
        </Card>
      )}
      {detail && <LcReportView report={detail.report} />}
    </div>
  )
}
