'use client'

import { Typography, Tag, Progress, Space, theme } from 'antd'
import { CheckCircleOutlined } from '@ant-design/icons'
import { useRouter } from 'next/navigation'
import dayjs from 'dayjs'
import { TASK_STATUS_META } from '@/types/quality'
import type { QualityDashboard, TestTaskStatus } from '@/types/quality'

/** 质量总览里的任务条目：点整行进入任务详情。 */
export function DashboardTaskItem({ t }: { t: QualityDashboard['today'][number] }) {
  const router = useRouter()
  const { token } = theme.useToken()
  const pct = t.total ? Math.round((t.filled / t.total) * 100) : 0
  return (
    <div style={{ cursor: 'pointer', paddingBlock: 6 }}
      onClick={() => router.push(`/quality/task/${t.task_id}`)}>
      <div style={{ width: '100%' }}>
        <Space wrap size={6}>
          {t.status === 'completed' && <CheckCircleOutlined style={{ color: token.colorSuccess }} />}
          <Typography.Text strong>{t.product_name}</Typography.Text>
          <Typography.Text type="secondary">批号 {t.batch_number}</Typography.Text>
          {t.status === 'in_progress' && t.report_date && t.report_date > dayjs().format('YYYY-MM-DD') ? (
            <Tag color="cyan">待分配</Tag>
          ) : (
            <Tag color={TASK_STATUS_META[t.status as TestTaskStatus]?.color}>{TASK_STATUS_META[t.status as TestTaskStatus]?.label ?? t.status}</Tag>
          )}
          {t.report_date && <Typography.Text type="secondary">出报 {t.report_date}</Typography.Text>}
        </Space>
        <Progress percent={pct} size="small" format={() => `${t.filled}/${t.total}`}
          style={{ marginTop: 2, marginBottom: 0 }} />
      </div>
    </div>
  )
}
