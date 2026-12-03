'use client'

import { useState, useEffect, useCallback } from 'react'
import { Table, Tag, Input, Space, Button, App, Popconfirm, Empty, Typography } from 'antd'
import { SearchOutlined, DeleteOutlined, EyeOutlined, ExperimentOutlined } from '@ant-design/icons'
import { useRouter, useSearchParams } from 'next/navigation'
import { useHasPermission } from '@/hooks/quality'
import type { InspectionRecordListItem } from '@/types/quality'
import { fetchInspectionRecords, deleteInspectionRecord } from '@/actions/quality'
import { unwrap } from '@/lib/quality'

export default function LcHistoryList() {
  const router = useRouter()
  const { message } = App.useApp()
  const canDelete = useHasPermission('quality:lc:upload')
  const [loading, setLoading] = useState(false)
  const [data, setData] = useState<InspectionRecordListItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  // 深链 ?batch_number=（任务详情「检验记录」跳转带批号）首帧读入
  const searchParams = useSearchParams()
  // 输入草稿与已提交查询分离：只有点「搜索」/回车才发请求（此前每敲一键发一次）
  const [productDraft, setProductDraft] = useState('')
  const [batchDraft, setBatchDraft] = useState(() => searchParams.get('batch_number') || '')
  const [productSearch, setProductSearch] = useState('')
  const [batchSearch, setBatchSearch] = useState(
    () => searchParams.get('batch_number') || ''
  )

  const load = useCallback(async (p: number) => {
    setLoading(true)
    try {
      const res = await unwrap(fetchInspectionRecords(
        productSearch || undefined,
        batchSearch || undefined,
        p,
      ))
      setData(res.data)
      setTotal(res.meta.total)
    } catch {
      message.error('加载失败')
    } finally {
      setLoading(false)
    }
  }, [productSearch, batchSearch, message])

  useEffect(() => { (async () => { await load(page) })() }, [page, load])

  const handleDelete = async (id: string) => {
    try {
      await unwrap(deleteInspectionRecord(id))
      message.success('已删除')
      load(page)
    } catch {
      message.error('删除失败')
    }
  }

  const columns = [
    { title: '产品名称', dataIndex: 'product_name', key: 'product_name', width: 180 },
    { title: '批号', dataIndex: 'batch_number', key: 'batch_number', width: 120 },
    { title: '标准', dataIndex: 'standard_type', key: 'standard_type', width: 70,
      render: (v: string) => v ? <Tag color="blue">{v}</Tag> : '-' },
    {
      title: '判定', dataIndex: 'all_pass', key: 'all_pass', width: 80,
      render: (v: boolean) => v
        ? <Tag color="success">合格</Tag>
        : <Tag color="error">不合格</Tag>,
    },
    {
      title: '来源', dataIndex: 'source', key: 'source', width: 100,
      render: (v: string) => v === 'calc_form'
        ? <Tag color="blue">在线计算表</Tag>
        : <Tag color="green">Excel 解析</Tag>,
    },
    { title: '文件名', dataIndex: 'excel_filename', key: 'excel_filename', ellipsis: true },
    {
      title: '上传时间', dataIndex: 'created_at', key: 'created_at', width: 170,
      render: (v: string) => v ? new Date(v).toLocaleString('zh-CN') : '-',
    },
    {
      title: '操作', key: 'actions', width: 120,
      render: (_: unknown, r: InspectionRecordListItem) => (
        <Space>
          <Button size="small" icon={<EyeOutlined />}
            onClick={() => router.push(`/quality/history/${r.id}`)}>
            详情
          </Button>
          {canDelete && (
          <Popconfirm
            title={`确认删除检验记录 ${r.batch_number}？`}
            description="删除后不可恢复"
            okText="确认删除"
            cancelText="取消"
            okButtonProps={{ danger: true }}
            onConfirm={() => handleDelete(r.id)}
          >
            <Button size="small" danger icon={<DeleteOutlined />} />
          </Popconfirm>
          )}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Input placeholder="产品名称" allowClear value={productDraft}
          onChange={e => setProductDraft(e.target.value)}
          onPressEnter={() => { setProductSearch(productDraft); setPage(1) }}
          style={{ width: 150 }} prefix={<SearchOutlined />} />
        <Input placeholder="批号" allowClear value={batchDraft}
          onChange={e => setBatchDraft(e.target.value)}
          onPressEnter={() => { setBatchSearch(batchDraft); setPage(1) }}
          style={{ width: 150 }} prefix={<ExperimentOutlined />} />
        <Button type="primary" onClick={() => { setProductSearch(productDraft); setBatchSearch(batchDraft); setPage(1) }}>搜索</Button>
      </Space>

      <Table scroll={{ x: 960 }}
        columns={columns}
        dataSource={data.map(r => ({ ...r, key: r.id }))}
        loading={loading}
        pagination={{ current: page, pageSize: 20, total, onChange: (p) => setPage(p) }}
        size="small"
        locale={{
          emptyText: !loading ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无液相解析记录">
              <Typography.Text type="secondary">到「液相解析」页上传计算表，解析结果自动落这里；也可在任务详情上传计算表填入。</Typography.Text>
            </Empty>
          ) : ' ',
        }}
      />
    </div>
  )
}
