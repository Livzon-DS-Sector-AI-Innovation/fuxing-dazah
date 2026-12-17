'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Button, Checkbox, Input, Select, Space, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { PageHeading } from '@/components/shared/PageHeading'
import { fetchSafetyArchives } from '@/lib/api/safety'
import { usePermission } from '@/hooks/usePermission'
import { ARCHIVE_STATUS_OPTIONS, LEVEL_NAMES, LEVEL_OPTIONS, type SafetyArchive } from '@/types/safety'
import { ArchiveStatusPill, PILL, TransitPill, cardStyle, filterBarStyle, fmtDate, fmtDateTime, pageStyle } from './shared'
import { ScanArchivesButton } from './settings/ManualOperationButton'

const PAGE_SIZE = 20

const columns: ColumnsType<SafetyArchive> = [
  { title: '档案编号', dataIndex: 'archive_no', width: 190, render: (value: string) => <span style={{ fontWeight: 600 }}>{value}</span> },
  { title: '姓名', dataIndex: 'name', width: 140 },
  { title: '部门', dataIndex: 'department', width: 180, ellipsis: true },
  { title: '班组', dataIndex: 'team', width: 90, render: (value: string | null) => value ?? '—' },
  { title: '岗位', dataIndex: 'position', width: 130, ellipsis: true },
  { title: '入职日期', dataIndex: 'hire_date', width: 120, render: (value: string) => fmtDate(value) },
  {
    title: '当前级次',
    dataIndex: 'current_level',
    width: 100,
    render: (value: string | null) => (value ? (LEVEL_NAMES as Record<string, string>)[value] ?? value : '—'),
  },
  { title: '总状态', dataIndex: 'overall_status', width: 110, render: (value: string) => <ArchiveStatusPill status={value} /> },
  {
    title: '异常',
    dataIndex: 'issues',
    width: 84,
    render: (issues: SafetyArchive['issues']) => {
      if (!issues || issues.length === 0) return '—'
      return (
        <Tooltip title={issues.map((issue) => issue.message).join('；')}>
          <span style={PILL.error}>{issues.length} 项待补正</span>
        </Tooltip>
      )
    },
  },
  {
    title: '中转表',
    key: 'transit',
    width: 96,
    render: (_value, row) => <TransitPill archive={row} />,
  },
  { title: '建档时间', dataIndex: 'created_at', width: 150, render: (value: string) => fmtDateTime(value) },
]

export function ArchiveListPage() {
  const router = useRouter()
  // 手动扫描建档与后端一样按 safety:archive:manage 控制
  const { hasPermission } = usePermission()
  const canManageArchive = hasPermission('safety:archive:manage')
  // 输入框里的文字与真正用于查询的条件分开：点搜索（或清空）才触发请求
  const [keyword, setKeyword] = useState('')
  const [queryKeyword, setQueryKeyword] = useState('')
  const [departmentInput, setDepartmentInput] = useState('')
  const [department, setDepartment] = useState<string | undefined>()
  const [status, setStatus] = useState<string | undefined>()
  const [level, setLevel] = useState<string | undefined>()
  const [requiredPending, setRequiredPending] = useState(false)
  const [page, setPage] = useState(1)

  // 列表走 React Query；翻页保留上一页数据避免表格闪烁。
  const listQuery = useQuery({
    queryKey: ['safety', 'archives', { keyword: queryKeyword, department, status, level, requiredPending, page }],
    queryFn: () =>
      fetchSafetyArchives({
        keyword: queryKeyword,
        department,
        status,
        level,
        required_pending: requiredPending,
        page,
        page_size: PAGE_SIZE,
      }),
    placeholderData: keepPreviousData,
  })
  const total = listQuery.data?.total ?? 0

  return (
    <div style={pageStyle}>
      <PageHeading
        title="三级培训档案"
        subtitle="新员工入职后自动建立公司级／部门级／班组级三级安全培训档案。档案入档即固定，任何修改都留痕。"
        actions={
          <Button icon={<ReloadOutlined />} onClick={() => listQuery.refetch()} loading={listQuery.isFetching}>
            刷新
          </Button>
        }
      />

      {canManageArchive ? (
        <div style={{ ...cardStyle, background: '#ffffff', padding: 16, marginBottom: 12 }}>
          <ScanArchivesButton compact onDone={() => listQuery.refetch()} />
        </div>
      ) : null}

      <div style={{ ...cardStyle, background: '#ffffff', padding: 16 }}>
        <div style={{ ...filterBarStyle, borderRadius: 12, marginBottom: 12 }}>
          <Input.Search
            allowClear
            style={{ flex: '1 1 240px', minWidth: 220, maxWidth: 320 }}
            placeholder="档案编号、工号或姓名"
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
            onSearch={(value) => { setQueryKeyword(value.trim()); setPage(1) }}
          />
          <Input.Search
            allowClear
            style={{ flex: '1 1 220px', minWidth: 200, maxWidth: 300 }}
            placeholder="部门全名（精确匹配）"
            value={departmentInput}
            onChange={(event) => {
              setDepartmentInput(event.target.value)
              if (event.target.value === '') {
                setDepartment(undefined)
                setPage(1)
              }
            }}
            onSearch={(value) => { setDepartment(value.trim() || undefined); setPage(1) }}
          />
          <Select
            allowClear
            style={{ width: 150 }}
            placeholder="总状态"
            value={status}
            options={ARCHIVE_STATUS_OPTIONS}
            onChange={(value) => { setStatus(value); setPage(1) }}
          />
          <Select
            allowClear
            style={{ width: 140 }}
            placeholder="当前级次"
            value={level}
            options={LEVEL_OPTIONS}
            onChange={(value) => { setLevel(value); setPage(1) }}
          />
          <Checkbox
            checked={requiredPending}
            onChange={(event) => { setRequiredPending(event.target.checked); setPage(1) }}
          >
            线上必修课未完成
          </Checkbox>
        </div>

        {listQuery.error ? (
          <Alert
            type="error"
            showIcon
            title="档案列表加载失败"
            description={listQuery.error.message}
            action={
              <Button size="small" onClick={() => listQuery.refetch()}>
                重试
              </Button>
            }
          />
        ) : (
          <Table<SafetyArchive>
            rowKey="id"
            size="middle"
            columns={columns}
            dataSource={listQuery.data?.items ?? []}
            loading={listQuery.isPending}
            scroll={{ x: 1300 }}
            pagination={{
              current: page,
              pageSize: PAGE_SIZE,
              total,
              showSizeChanger: false,
              showTotal: (count) => `共 ${count} 份档案`,
              onChange: (next) => setPage(next),
            }}
            onRow={(row) => ({ onClick: () => router.push(`/safety/archives/${row.id}`), style: { cursor: 'pointer' } })}
            locale={{ emptyText: '还没有档案：人事台账里出现灰度部门的新员工后，系统每 15 分钟自动建档' }}
          />
        )}
      </div>
      <Space style={{ marginTop: 12, color: 'var(--color-steel)', fontSize: 12 }}>
        点击一行查看档案详情：详情页可重发卡片、更正档案、导出 PDF；部门安全员与培训内容等配置，以及手动扫描／调度／跟进，在「模块设置」页维护。
      </Space>
    </div>
  )
}
