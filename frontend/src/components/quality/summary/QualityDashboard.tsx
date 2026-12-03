'use client'

import { Card, Row, Col, Statistic, Listy, Button, App, Space, Typography, theme } from 'antd'
import { CalendarOutlined, SearchOutlined, LoadingOutlined, CheckCircleOutlined, SunOutlined, WarningOutlined } from '@ant-design/icons'
import { useRouter } from 'next/navigation'
import dayjs from 'dayjs'
import { useQualityQuery } from '@/hooks/quality'
import type { QualityDashboard as QualityDashboardData } from '@/types/quality'
import { getErrMsg } from '@/lib/quality'
import { fetchQualityDashboard, fetchDailyReports, fetchReportRecords, fetchDashboardTrend, fetchDashboardAlerts } from '@/actions/quality'
import { DashboardTaskItem } from './DashboardTaskItem'
import { DashboardAlertBlock } from './DashboardAlertBlock'
import { DashboardTrendBars } from './DashboardTrendBars'

const ENV_TYPE_LABELS: Record<string, string> = {
  settle: '沉降菌', float: '浮游菌', particle: '悬浮粒子', temp_humidity: '温湿度', pressure: '压差',
}
const ENV_FREQ_LABELS: Record<string, string> = { weekly: '每周', monthly: '每月', per_batch: '每批' }
type QualityTaskRow = QualityDashboardData['today'][number]

const LAB_TYPE_LABELS: Record<string, string> = {
  reagent: '试剂', reference_standard: '对照品', titrant: '滴定液', instrument: '仪器校验',
}

// 30 秒轮询；失败不弹提示（否则后端异常时每 30 秒弹一条），手动「刷新」失败才提示
const POLL = { refetchInterval: 30_000, silent: true }

/** 质量总览：今日出报、待复核、在途批次与提醒中心，每 30 秒自动刷新。 */
export function QualityDashboard() {
  const router = useRouter()
  const { token } = theme.useToken()
  const { message } = App.useApp()
  const dashboard = useQualityQuery(['quality', 'dashboard'], () => fetchQualityDashboard(), POLL)
  const reports = useQualityQuery(['quality', 'dashboard', 'daily-reports'], () => fetchDailyReports(), POLL)
  const pendingAudit = useQualityQuery(['quality', 'dashboard', 'pending-audit'], () => fetchReportRecords(undefined, undefined, 1, 'pending'), POLL)
  const trend = useQualityQuery(['quality', 'dashboard', 'trend'], () => fetchDashboardTrend(7), POLL)
  const alerts = useQualityQuery(['quality', 'dashboard', 'alerts'], () => fetchDashboardAlerts(), POLL)

  const data = dashboard.data?.data
  const dailyReports = reports.data?.data ?? []
  const pendingAuditCount = pendingAudit.data?.meta.total ?? 0
  const alertData = alerts.data?.data

  const today = dayjs().format('YYYY-MM-DD')
  const tomorrow = dayjs().add(1, 'day').format('YYYY-MM-DD')

  const refresh = async () => {
    // 已经处于失败状态时再刷新失败，不算一次「新的失败」，hook 不会弹提示，这里补一条
    const wasError = dashboard.isError
    const res = await dashboard.refetch()
    if (res.isError && wasError) message.error(getErrMsg(res.error) || '加载总览失败')
  }

  const taskCard = (title: string, rows: QualityTaskRow[] | undefined, empty: string, link: string) => (
    <Card size="small" title={title}
      extra={<Button size="small" type="link" onClick={() => router.push(link)}>全部</Button>}>
      {rows?.length
        ? <Listy items={rows} rowKey={(t) => t.task_id} itemRender={(t) => <DashboardTaskItem t={t} />} />
        : <Typography.Text type="secondary">{empty}</Typography.Text>}
    </Card>
  )

  return (
    <div className="space-y-4">
      <Row gutter={16}>
        <Col xs={12} sm={12} md={6}>
          <Card size="small" hoverable loading={pendingAudit.isLoading}
            onClick={() => router.push('/quality/report?audit_status=pending')}>
            <Statistic title="待初审报告单" value={pendingAuditCount}
              styles={{ content: { color: pendingAuditCount > 0 ? token.colorWarning : undefined } }}
              suffix="份" />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size="small" hoverable loading={dashboard.isLoading}
            onClick={() => router.push(`/quality/task?report_date=${today}`)}>
            <Statistic title="今日出报" value={data?.today.length ?? 0} prefix={<CalendarOutlined />} />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size="small" hoverable loading={dashboard.isLoading}
            onClick={() => router.push('/quality/task?status=pending_review')}>
            <Statistic title="待复核" value={data?.pending_review_count ?? 0}
              prefix={<SearchOutlined />}
              styles={{ content: { color: (data?.pending_review_count ?? 0) > 0 ? token.colorWarning : undefined } }} />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size="small" hoverable loading={dashboard.isLoading}
            onClick={() => router.push('/quality/task?status=in_progress')}>
            <Statistic title="在途（填报中）" value={data?.in_progress_count ?? 0} prefix={<LoadingOutlined />} />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size="small" hoverable loading={dashboard.isLoading}
            onClick={() => router.push(`/quality/task?report_date=${tomorrow}`)}>
            <Statistic title="明日出报" value={data?.tomorrow_count ?? 0} prefix={<SunOutlined />} />
          </Card>
        </Col>
      </Row>

      <DashboardTrendBars trend={trend.data?.data ?? []} />

      <Row gutter={16}>
        <Col xs={24} md={8}>
          {taskCard('今日出报任务', data?.today, '今日无出报任务', '/quality/task')}
        </Col>
        <Col xs={24} md={8}>
          {taskCard('待复核（需两名复核人通过）', data?.pending_review, '暂无待复核任务', '/quality/task?status=pending_review')}
        </Col>
        <Col xs={24} md={8}>
          {taskCard('最近完成任务', data?.recent_completed, '暂无完成任务', '/quality/task')}
        </Col>
      </Row>

      <Card size="small" title="今日报告单（流水号+产品+批号）"
        extra={<Button size="small" type="link" onClick={() => router.push('/quality/report')}>报告单页</Button>}>
        {dailyReports.length
          ? (
            <Listy
              items={dailyReports}
              rowKey={(r) => `${r.serial_no}-${r.batch_number}`}
              itemRender={(r) => (
                <Space wrap size={8} style={{ paddingBlock: 4 }}>
                  <Typography.Text strong>{r.serial_no}</Typography.Text>
                  <Typography.Text>{r.product_name}</Typography.Text>
                  <Typography.Text type="secondary">批号 {r.batch_number}</Typography.Text>
                  <Typography.Text type="secondary">{r.created_at}</Typography.Text>
                </Space>
              )}
            />
          )
          : <Typography.Text type="secondary">今日暂无生成报告单</Typography.Text>}
      </Card>

      <Card size="small" title={<Space><WarningOutlined style={{ color: token.colorWarning }} />提醒中心</Space>}
        extra={<Space>
          <Button size="small" type="link" onClick={() => router.push('/quality/env')}>环境监测</Button>
          <Button size="small" type="link" onClick={() => router.push('/quality/retained')}>留样台账</Button>
        </Space>}>
        {alertData ? (
          <Space orientation="vertical" style={{ width: '100%' }} size={2}>
            <DashboardAlertBlock
              label="环境超行动限未处理" danger
              empty="无未处理超限"
              items={alertData.env_action_open.map((r) =>
                `${r.room} ${r.point_no} ${r.record_date} 结果 ${r.result_value}（行动限 ${r.action_limit}）——请标记处理`)}
            />
            <DashboardAlertBlock
              label="环境监测欠账（应测未测）"
              empty="周/月频次点位均已检测"
              items={alertData.env_missed.map((m) =>
                `${m.room} ${m.point_no}（${ENV_TYPE_LABELS[m.monitor_type] ?? m.monitor_type}｜${ENV_FREQ_LABELS[m.frequency] ?? m.frequency}）${m.last_date ? `上次检测 ${m.last_date}` : '尚无检测记录'}`)}
            />
            <DashboardAlertBlock
              label="留样销毁到期"
              empty="无到期留样"
              items={alertData.retained.map((r) =>
                `${r.sample_name} 批号 ${r.batch_no}：到期 ${r.destroy_due_date}${r.expired ? '（已过期未销毁）' : '（30 天内）'}${r.location ? `｜位置 ${r.location}` : ''}`)}
            />
            <DashboardAlertBlock
              label="试剂/仪器效期"
              empty="无临期或过期"
              items={alertData.lab.map((a) =>
                `${LAB_TYPE_LABELS[a.item_type] ?? a.item_type} ${a.name}：有效期 ${a.expiry_date}${a.expired ? '（已过期，禁止使用）' : '（30 天内）'}`)}
            />
            <DashboardAlertBlock
              label="今日请检计划"
              empty="今日无待请检计划"
              items={alertData.today_plans.map((p) =>
                `${p.department} ${p.product_name}${p.batch_no ? `（批号 ${p.batch_no}）` : ''} 计划 ${p.plan_time.slice(11)}`)}
            />
          </Space>
        ) : alerts.isError ? (
          <Typography.Text type="secondary">预警信息暂不可用，页面会自动重试</Typography.Text>
        ) : (
          <Typography.Text type="secondary">加载中…</Typography.Text>
        )}
      </Card>

      <Space wrap>
        <Button type="primary" onClick={() => router.push('/quality/task')}>检验填报</Button>
        <Button onClick={() => router.push('/quality/summary')}>汇总统计</Button>
        <Button onClick={() => router.push('/quality/standards')}>产品标准</Button>
        <Button icon={<CheckCircleOutlined />} onClick={() => { void refresh() }}>刷新</Button>
      </Space>
    </div>
  )
}

