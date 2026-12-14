'use client'

import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useRouter } from 'next/navigation'
import { Card, Table, Select, DatePicker, Space, App, Tag, Typography, Button, Switch, theme, Empty } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DownloadOutlined } from '@ant-design/icons'
import { TASK_STATUS_META } from '@/types/quality'
import type { TestTaskStatus, SummaryMatrix, SummaryMatrixRow, SummaryTrend } from '@/types/quality'
import { fetchSummaryMatrix, fetchSummaryProducts, fetchItemTrend, exportSummaryMatrix } from '@/lib/api/quality'
import TrendChart from './TrendChart'
import { unwrap, downloadBlob, getErrMsg } from '@/lib/quality'

const { Text } = Typography
const { RangePicker } = DatePicker


export default function SummaryView() {
  const router = useRouter()
  const { token } = theme.useToken()
  const { message } = App.useApp()
  const [loading, setLoading] = useState(false)
  const [matrix, setMatrix] = useState<SummaryMatrix | null>(null)
  const [products, setProducts] = useState<string[]>([])
  const [selectedProduct, setSelectedProduct] = useState<string | undefined>()
  const [dateRange, setDateRange] = useState<[string, string] | null>(null)
  const [includeInProgress, setIncludeInProgress] = useState(false)

  // 趋势分析：选项目 跨批次数值序列
  const [trendItems, setTrendItems] = useState<string[]>([])
  const [trendMap, setTrendMap] = useState<Record<string, SummaryTrend | null>>({})
  const [trendLoading, setTrendLoading] = useState(false)
  const [trendError, setTrendError] = useState<string | null>(null)
  const [trendReloadKey, setTrendReloadKey] = useState(0)

  useEffect(() => {
    unwrap(fetchSummaryProducts()).then(setProducts).catch(() => message.warning('产品列表加载失败，请刷新重试'))
  }, [message])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const res = await unwrap(fetchSummaryMatrix(
        selectedProduct,
        dateRange?.[0],
        dateRange?.[1],
        includeInProgress,
      ))
      setMatrix(res.data)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '加载汇总失败')
    } finally {
      setLoading(false)
    }
  }, [selectedProduct, dateRange, includeInProgress, message])

  useEffect(() => { (async () => { await load() })() }, [load])

  // 趋势请求序号：追加勾选项目时丢弃上一轮整包响应，防止旧轮次覆盖新选择
  const trendSeqRef = useRef(0)
  useEffect(() => {
    const seq = ++trendSeqRef.current
    ;(async () => {
      if (!trendItems.length) { setTrendMap({}); setTrendError(null); return }
      setTrendLoading(true)
      setTrendError(null)
      const entries = await Promise.all(trendItems.map(async (item) => {
        try {
          const res = await unwrap(fetchItemTrend(item, selectedProduct))
          return [item, res.data] as const
        } catch {
          return [item, null] as const
        }
      }))
      if (seq !== trendSeqRef.current) return
      setTrendMap(Object.fromEntries(entries))
      setTrendLoading(false)
    })()
  }, [trendItems, selectedProduct, trendReloadKey])

  const handleExport = async () => {
    try {
      const blob = await unwrap(exportSummaryMatrix(
        selectedProduct,
        dateRange?.[0],
        dateRange?.[1],
        includeInProgress,
      ))
      downloadBlob(blob, 'QC汇总表.xlsx')
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '导出失败')
    }
  }

  // 矩阵列：SOP 分组二级表头 + 批次信息列固定左侧
  const matrixColumns = useMemo(() => {
    const base = [
      { title: '产品名称', dataIndex: 'product_name', key: 'product_name', width: 220, fixed: 'left' as const, ellipsis: true },
      { title: '批号', dataIndex: 'batch_number', key: 'batch_number', width: 140, fixed: 'left' as const },
      { title: '生产日期', dataIndex: 'production_date', key: 'production_date', width: 110, render: (v: string | null) => v || '-' },
      { title: '状态', dataIndex: 'status', key: 'status', width: 90,
        render: (v: string) => {
          const meta = TASK_STATUS_META[v as TestTaskStatus]
          return meta ? <Tag color={meta.color}>{meta.label}</Tag> : v
        } },
      { title: '判定', dataIndex: 'all_pass', key: 'all_pass', width: 80,
        render: (v: boolean) => <Tag color={v ? 'success' : 'error'}>{v ? '合格' : '不合格'}</Tag> },
    ]
  // 单元格渲染（组件内定义：取主题 token 色值，不合格标红）
  function renderCell(item: string) {
    return function CellRenderer(_: unknown, r: SummaryMatrixRow) {
      const cell = r.cells[item]
      if (!cell) return <Text type="secondary">-</Text>
      return (
        <Text style={{ color: cell.is_pass ? undefined : token.colorError }}>
          {cell.value}{cell.unit}
        </Text>
      )
    }
  }

    const cols = matrix?.columns || []
    const groups: ColumnsType<SummaryMatrixRow> = []
    const bySop = new Map<string, ColumnsType<SummaryMatrixRow>>()
    const order: string[] = []
    for (const c of cols) {
      const key = c.sop_no || ''
      if (!bySop.has(key)) { bySop.set(key, []); order.push(key) }
      bySop.get(key)!.push({ title: c.name, key: c.name, width: 130, render: renderCell(c.name) })
    }
    for (const key of order) {
      const children = bySop.get(key)!
      if (children.length === 1) {
        groups.push(children[0])
      } else {
        groups.push({ title: key || '其他', children })
      }
    }
    return [...base, ...groups]
  }, [matrix, token.colorError])

  return (
    <div>
      <Space style={{ marginBottom: 16 }} wrap>
        <Select
          placeholder="全部产品"
          allowClear
          value={selectedProduct}
          onChange={setSelectedProduct}
          options={products.map(p => ({ value: p, label: p }))}
          style={{ width: 240 }}
        />
        <RangePicker
          onChange={(_, dateStrings) => {
            setDateRange(dateStrings[0] && dateStrings[1] ? dateStrings as [string, string] : null)
          }}
        />
        <Switch
          checked={includeInProgress}
          onChange={setIncludeInProgress}
          checkedChildren="含填报中"
          unCheckedChildren="仅已完成"
        />
        <Button icon={<DownloadOutlined />} onClick={handleExport}>导出 Excel</Button>
      </Space>

      <Card size="small" title={`QC 汇总表（${matrix?.rows.length ?? 0} 个批次，检验项目横向列出，按 SOP 分组）`}>
        <Table
          rowKey="task_id"
          columns={matrixColumns}
          dataSource={matrix?.rows || []}
          loading={loading}
          size="small"
          pagination={false}
          scroll={{ x: 400 + (matrix?.columns.length || 0) * 130, y: 480 }}
          locale={{
            emptyText: !loading ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无汇总数据">
                <Typography.Text type="secondary">选择产品或调整日期范围后自动汇总；新建检验任务完成填报后也会出现在这里。</Typography.Text>
              </Empty>
            ) : ' ',
          }}
          onRow={(r: SummaryMatrixRow) => ({
            style: { cursor: 'pointer' },
            onClick: () => router.push(`/quality/task/${r.task_id}`),
          })}
        />
      </Card>

      <Card size="small" title="趋势分析（支持多项目并列对比，限度参考线）">
        <Space style={{ marginBottom: 12 }} wrap>
          <Select
            mode="multiple"
            placeholder="选择检验项目（可多选并列对比）"
            allowClear
            showSearch
            value={trendItems}
            onChange={setTrendItems}
            options={(matrix?.columns || []).map((c) => ({ value: c.name, label: c.name }))}
            style={{ width: 420 }}
            maxTagCount={4}
          />
          {trendItems.length > 0 && <Button size="small" onClick={() => setTrendReloadKey((k) => k + 1)}>刷新</Button>}
        </Space>
        {trendError && <Text type="danger">{trendError}</Text>}
        {trendLoading ? (
          <Text type="secondary">加载中…</Text>
        ) : trendItems.length === 0 ? (
          <Text type="secondary">请先选择检验项目</Text>
        ) : (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16 }}>
            {trendItems.map((item) => {
              const t = trendMap[item]
              if (!t) return <Text key={item} type="secondary">{item}：加载失败</Text>
              if (t.points.length < 2) return <Text key={item} type="secondary">{item}：数值批次不足 2 批</Text>
              return (
                <div key={item} style={{ width: 480, maxWidth: '100%' }}>
                  <Text strong>{item}</Text>
                  {t.standard_text && <Text type="secondary" style={{ marginLeft: 8 }}>标准：{t.standard_text}</Text>}
                  <TrendChart trend={t} />
                </div>
              )
            })}
          </div>
        )}
      </Card>
    </div>
  )
}
