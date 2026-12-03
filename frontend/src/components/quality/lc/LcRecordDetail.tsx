'use client'

import { Button, Card, Descriptions, Space, Spin, Table, Tag, Typography } from 'antd'
import { ArrowLeftOutlined } from '@ant-design/icons'
import { useRouter } from 'next/navigation'
import { useQualityQuery } from '@/hooks/quality'
import { fetchInspectionRecord } from '@/actions/quality'
import LcReportView from './LcReportView'

/** 液相解析记录详情：展示解析留痕，以及在线计算表提交时的快照。 */
export function LcRecordDetail({ id }: { id: string }) {
  const router = useRouter()
  // key 带 id：同一路由切换记录时重新取数，不显示上一条
  const query = useQualityQuery(['quality', 'lc-records', id], () => fetchInspectionRecord(id))

  if (query.isLoading) return <Spin size="large" style={{ marginTop: 100 }} />
  const detail = query.data

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Button icon={<ArrowLeftOutlined />} onClick={() => router.back()}>返回</Button>
      </Space>
      {detail && detail.source === 'calc_form' && detail.raw_data && (
        <Card size="small" title={<span>在线计算表提交快照 <Tag color="blue">calc_form</Tag></span>} style={{ marginBottom: 16 }}>
          <Descriptions size="small" column={3} style={{ marginBottom: 8 }}
            items={[
              { key: 'table_no', label: '表号', children: String((detail.raw_data as Record<string, unknown>).table_no ?? '-') },
              { key: 'record_date', label: '检验日期', children: String((detail.raw_data as Record<string, unknown>).record_date ?? '-') },
              { key: 'batch', label: '批号', children: detail.batch_number },
            ]}
          />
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
