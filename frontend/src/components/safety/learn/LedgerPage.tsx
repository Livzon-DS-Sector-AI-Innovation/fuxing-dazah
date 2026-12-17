'use client'

import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  App,
  Button,
  Card,
  DatePicker,
  Grid,
  Input,
  Pagination,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DownloadOutlined, SearchOutlined } from '@ant-design/icons'
import type { Dayjs } from 'dayjs'
import {
  exportLearnLedger,
  fetchLearnLedger,
  fetchLearnLedgerFilterOptions,
  fetchLearnSnapshots,
  learnSnapshotImageUrl,
  remindLearnAssignment,
  resolveLearnAssignmentAbnormal,
} from '@/lib/api/safety-learn'
import { downloadBlob } from '@/lib/api/safety'
import { usePermission } from '@/hooks/usePermission'
import { confirmResetFaceProfile, LEARN_PRIMARY } from './shared'
import { fmtDate, fmtDateTime } from '@/components/safety/shared'
import { LedgerDetailDrawer } from './LedgerDetailDrawer'
import type { LedgerRow, SnapshotRow } from '@/types/safety'

const STATUS_OPTIONS = [
  { value: 'not_started', label: '未开始' },
  { value: 'in_progress', label: '进行中' },
  { value: 'completed', label: '已完成' },
  { value: 'paused', label: '已暂停' },
  { value: 'abnormal', label: '异常待处理' },
  { value: 'overdue', label: '已逾期' },
  { value: 'required_pending', label: '必修未完成' },
]

const STATUS_LABELS: Record<string, { text: string; color: string }> = {
  not_started: { text: '未开始', color: 'default' },
  in_progress: { text: '进行中', color: 'processing' },
  completed: { text: '已完成', color: 'success' },
  paused: { text: '已暂停', color: 'warning' },
  abnormal: { text: '异常待处理', color: 'error' },
}

const PAUSE_REASONS: Record<string, string> = {
  face_failed: '人脸未通过',
  face_timeout: '人脸超时',
  challenge_timeout: '验证超时',
}

function fmtMinutes(seconds: number): string {
  if (!seconds || seconds <= 0) return '—'
  return `${Math.max(1, Math.round(seconds / 60))} 分钟`
}

/** 日期区间 → 查询参数：起当天 0 点（含）、止次日 0 点（后端 study_to 不含），整天语义。 */
function rangeToParams(range: [Dayjs | null, Dayjs | null] | null): {
  study_from: string | undefined
  study_to: string | undefined
} {
  const [from, to] = range ?? [null, null]
  return {
    study_from: from ? from.startOf('day').toISOString() : undefined,
    study_to: to ? to.add(1, 'day').startOf('day').toISOString() : undefined,
  }
}

function FacePill({ row }: { row: LedgerRow }) {
  if (!row.face_enrolled) return <Tag>未注册底照</Tag>
  if (row.face_issued > 0) {
    const all = row.face_passed === row.face_issued
    const failed = row.face_issued - row.face_passed
    return (
      <Tag color={all ? 'green' : 'red'}>
        {all
          ? `${row.face_passed} / ${row.face_issued} 通过`
          : failed > 0 && row.face_passed === 0
            ? `${failed} 次未通过`
            : `${row.face_passed} / ${row.face_issued} 通过`}
      </Tag>
    )
  }
  return <Tag>—</Tag>
}

function StatusPill({ row }: { row: LedgerRow }) {
  const pill = STATUS_LABELS[row.status] ?? { text: row.status, color: 'default' }
  const pauseReason =
    row.status === 'paused' && row.paused_reason
      ? PAUSE_REASONS[row.paused_reason] ?? row.paused_reason
      : null
  return (
    <Space size={4} wrap>
      <Tag color={pill.color}>
        {pill.text}
        {pauseReason ? `·${pauseReason}` : ''}
      </Tag>
      {row.overdue && row.status !== 'completed' ? <Tag color="red">已逾期</Tag> : null}
    </Space>
  )
}

/** 学习台账（模拟图⑧）：按人看进度、有效时长与核验结果；异常在这里处理。 */
export function LedgerPage() {
  const screens = Grid.useBreakpoint()
  const isMobile = !screens.md
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('safety:learn:manage')

  const [department, setDepartment] = useState<string | undefined>()
  const [courseId, setCourseId] = useState<string | undefined>()
  const [status, setStatus] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [studyRange, setStudyRange] = useState<[Dayjs | null, Dayjs | null] | null>(null)
  const [query, setQuery] = useState({
    keyword: '',
    department: undefined as string | undefined,
    course_id: undefined as string | undefined,
    status: undefined as string | undefined,
    study_from: undefined as string | undefined,
    study_to: undefined as string | undefined,
  })
  const [page, setPage] = useState(1)
  const [detailId, setDetailId] = useState<string | null>(null)
  // 首帧 useBreakpoint 的 md 还没算出来，先按手机取 10 条；查询与分页器用同一个值，
  // 不会出现「取了 10 条却标 20 条/页」的错位
  const pageSize = isMobile ? 10 : 20

  // 部门/课程下拉用全量选项接口（原来部门只取当前页、课程只取前 100 门）
  const filterOptionsQuery = useQuery({
    queryKey: ['learn', 'ledger', 'filter-options'],
    queryFn: fetchLearnLedgerFilterOptions,
  })

  const listQuery = useQuery({
    queryKey: ['learn', 'ledger', query, page, pageSize],
    queryFn: () =>
      fetchLearnLedger({
        department: query.department,
        course_id: query.course_id,
        status: query.status,
        keyword: query.keyword || undefined,
        study_from: query.study_from,
        study_to: query.study_to,
        page,
        page_size: pageSize,
      }),
  })

  const applyQuery = () => {
    setPage(1)
    setQuery({
      keyword,
      department,
      course_id: courseId,
      status,
      ...rangeToParams(studyRange),
    })
  }

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['learn', 'ledger'] })
  }

  const doRemind = (row: LedgerRow) => {
    remindLearnAssignment(row.id)
      .then(() => {
        message.success('已发送学习提醒')
        invalidate()
      })
      .catch((error: Error) => message.error(error.message))
  }

  const doResolve = (row: LedgerRow) => {
    resolveLearnAssignmentAbnormal(row.id)
      .then(() => {
        message.success('已处理')
        invalidate()
      })
      .catch((error: Error) => message.error(error.message))
  }

  const doResetFace = (row: LedgerRow) => {
    confirmResetFaceProfile(modal, row.employee_name, row.employee_no, () => {
      message.success('已重置底照')
      invalidate()
    }, message.error)
  }

  const doExport = () => {
    exportLearnLedger({
      department: query.department,
      course_id: query.course_id,
      status: query.status,
      keyword: query.keyword || undefined,
      study_from: query.study_from,
      study_to: query.study_to,
    })
      .then((blob) => downloadBlob(blob, '学习台账.xlsx'))
      .catch((error: Error) => message.error(error.message))
  }

  const columns: ColumnsType<LedgerRow> = [
    { title: '姓名', dataIndex: 'employee_name', width: 90 },
    { title: '工号', dataIndex: 'employee_no', width: 110 },
    { title: '部门', dataIndex: 'department', width: 120, render: (v: string | null) => v ?? '—' },
    { title: '课程', dataIndex: 'course_title', width: 180, ellipsis: true },
    {
      title: '进度',
      key: 'progress',
      width: 150,
      render: (_v, row) => (
        <Space size={6}>
          <div style={{ width: 64, height: 6, borderRadius: 9999, background: '#e5e3df', overflow: 'hidden' }}>
            <div style={{ width: `${row.progress_percent}%`, height: 6, background: LEARN_PRIMARY }} />
          </div>
          <span>{row.progress_percent}%</span>
        </Space>
      ),
    },
    { title: '视频有效', dataIndex: 'video_seconds', width: 90, render: fmtMinutes },
    { title: '教材有效', dataIndex: 'doc_seconds', width: 90, render: fmtMinutes },
    { title: '截止', dataIndex: 'deadline_at', width: 90, render: (v: string | null) => fmtDate(v) },
    { title: '人脸核验', key: 'face', width: 110, render: (_v, row) => <FacePill row={row} /> },
    { title: '状态', key: 'status', width: 130, render: (_v, row) => <StatusPill row={row} /> },
    {
      title: '操作',
      key: 'actions',
      width: 170,
      render: (_v, row) => (
        <Space size={4} wrap>
          <Button type="link" size="small" onClick={() => setDetailId(row.id)}>
            记录
          </Button>
          {canManage && row.status === 'abnormal' && (
            <Button type="link" size="small" onClick={() => doResolve(row)}>
              处理
            </Button>
          )}
          {canManage && (row.status === 'not_started' || row.status === 'in_progress') && (
            <Button type="link" size="small" onClick={() => doRemind(row)}>
              催办
            </Button>
          )}
          {canManage && (row.face_issued > 0 || row.face_failed > 0) && (
            <Button type="link" size="small" onClick={() => doResetFace(row)}>
              重置底照
            </Button>
          )}
        </Space>
      ),
    },
  ]

  const filterRow = (
    <Space size={8} wrap>
      <Select
        style={{ width: isMobile ? 120 : 150 }}
        placeholder="部门"
        allowClear
        value={department}
        onChange={setDepartment}
        options={(filterOptionsQuery.data?.departments ?? []).map((dept) => ({
          value: dept,
          label: dept,
        }))}
      />
      <Select
        style={{ width: isMobile ? 140 : 200 }}
        placeholder="课程"
        allowClear
        showSearch
        optionFilterProp="label"
        value={courseId}
        onChange={setCourseId}
        options={(filterOptionsQuery.data?.courses ?? []).map((course) => ({
          value: course.id,
          label: course.title,
        }))}
      />
      <Select
        style={{ width: isMobile ? 120 : 140 }}
        placeholder="状态"
        allowClear
        value={status}
        onChange={setStatus}
        options={STATUS_OPTIONS}
      />
      <DatePicker.RangePicker
        style={{ width: isMobile ? 250 : 260, height: 44 }}
        value={studyRange}
        onChange={(values) => setStudyRange(values)}
        allowClear
        placeholder={['最后学习从', '最后学习到']}
      />
      <Input
        style={{ width: isMobile ? 160 : 200, height: 44 }}
        placeholder="姓名 / 工号"
        prefix={<SearchOutlined />}
        value={keyword}
        onChange={(event) => setKeyword(event.target.value)}
        onPressEnter={applyQuery}
      />
      <Button type="primary" onClick={applyQuery} style={{ height: 44 }}>
        查询
      </Button>
    </Space>
  )

  return (
    <Tabs
      defaultActiveKey="ledger"
      items={[
        {
          key: 'ledger',
          label: '学习台账',
          children: (
            <div>
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'flex-start',
                  gap: 12,
                  flexWrap: 'wrap',
                  marginBottom: 12,
                }}
              >
                <div>
                  <div style={{ fontSize: 18, fontWeight: 600 }}>学习台账</div>
                  <div style={{ fontSize: 12, color: 'var(--color-steel)' }}>
                    按人看进度、有效时长与核验结果；异常在这里处理
                  </div>
                </div>
                <Button icon={<DownloadOutlined />} style={{ height: 40 }} onClick={doExport}>
                  导出 Excel
                </Button>
              </div>
              {filterRow}
              {isMobile ? (
                <>
                  <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {(listQuery.data?.items ?? []).map((row) => (
                      <Card key={row.id} size="small" style={{ borderRadius: 12 }} hoverable onClick={() => setDetailId(row.id)}>
                        <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                          <span style={{ fontWeight: 600 }}>{row.employee_name}</span>
                          <StatusPill row={row} />
                        </div>
                        <div style={{ fontSize: 12, color: 'var(--color-steel)', marginTop: 4 }}>
                          {row.employee_no} · {row.department ?? '—'}
                        </div>
                        <div style={{ marginTop: 6 }}>{row.course_title}</div>
                        <div style={{ fontSize: 12, color: 'var(--color-steel)', marginTop: 4 }}>
                          进度 {row.progress_percent}% · 视频有效 {fmtMinutes(row.video_seconds)} ·{' '}
                          {row.face_issued > 0 ? `人脸 ${row.face_passed}/${row.face_issued}` : '未核验'}
                        </div>
                      </Card>
                    ))}
                  </div>
                  {/* 手机端简洁分页（触控热区放大到 44px） */}
                  {(listQuery.data?.total ?? 0) > pageSize && (
                    <div style={{ marginTop: 12, display: 'flex', justifyContent: 'center' }}>
                      <Pagination
                        className="ledger-mobile-pagination"
                        simple
                        current={page}
                        pageSize={pageSize}
                        total={listQuery.data?.total ?? 0}
                        onChange={setPage}
                      />
                    </div>
                  )}
                </>
              ) : (
                <Table<LedgerRow>
                  style={{ marginTop: 12 }}
                  rowKey="id"
                  size="small"
                  loading={listQuery.isLoading}
                  columns={columns}
                  dataSource={listQuery.data?.items ?? []}
                  scroll={{ x: 1240 }}
                  pagination={{
                    current: page,
                    pageSize,
                    total: listQuery.data?.total ?? 0,
                    onChange: setPage,
                    showTotal: (total) => `共 ${total} 条`,
                  }}
                  rowClassName={(row) => (row.status === 'abnormal' ? 'ledger-row-abnormal' : '')}
                />
              )}
              <style>{`
                .ledger-row-abnormal > td { background: #fde0ec !important; }
                .ledger-mobile-pagination .ant-pagination-prev .ant-pagination-item-link,
                .ledger-mobile-pagination .ant-pagination-next .ant-pagination-item-link {
                  min-width: 44px;
                  height: 44px;
                  display: inline-flex;
                  align-items: center;
                  justify-content: center;
                }
                .ledger-mobile-pagination .ant-pagination-simple-pager {
                  height: 44px;
                  line-height: 44px;
                  padding: 0 12px;
                }
              `}</style>
              <LedgerDetailDrawer
                open={detailId !== null}
                assignmentId={detailId}
                canManage={canManage}
                onClose={() => setDetailId(null)}
                onChanged={invalidate}
              />
            </div>
          ),
        },
        {
          key: 'snapshots',
          label: '抓拍审计',
          children: <SnapshotAuditPanel />,
        },
      ]}
    />
  )
}

/** 抓拍审计（L4-04）：列表 read、开图 manage＋留痕。 */
function SnapshotAuditPanel() {
  const { message } = App.useApp()
  const [keyword, setKeyword] = useState('')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const list = useQuery({
    queryKey: ['learn', 'snapshots', query, page],
    queryFn: () => fetchLearnSnapshots({ keyword: query || undefined, page, page_size: 20 }),
  })
  const columns: ColumnsType<SnapshotRow> = [
    { title: '时间', dataIndex: 'created_at', width: 160, render: fmtDateTime },
    { title: '姓名', dataIndex: 'employee_name', width: 100 },
    { title: '工号', dataIndex: 'employee_no', width: 120 },
    { title: '类型', dataIndex: 'kind', width: 80, render: (v: string) => (v === 'enroll' ? '注册' : '核验') },
    {
      title: '结果',
      dataIndex: 'result',
      width: 110,
      render: (v: string) => (
        <Tag color={v === 'passed' ? 'green' : v === 'failed' ? 'red' : 'orange'}>
          {v === 'passed' ? '通过' : v === 'failed' ? '未通过' : '活体不过'}
        </Tag>
      ),
    },
    { title: '相似度', dataIndex: 'score', width: 90, render: (v: number | null) => (v == null ? '—' : v.toFixed(1)) },
    {
      title: '图片',
      key: 'image',
      render: (_v, row) =>
        row.has_image ? (
          <Button
            type="link"
            size="small"
            onClick={() => {
              // window.open 被弹窗拦截器挡下时返回 null：给个提示而不是无声无息
              const win = window.open(learnSnapshotImageUrl(row.id), '_blank')
              if (!win) message.error('浏览器拦截了新窗口，请允许弹窗后重试')
            }}
          >
            查看
          </Button>
        ) : (
          '—'
        ),
    },
  ]
  return (
    <div>
      <Space size={8} wrap style={{ marginBottom: 12 }}>
        <Input
          style={{ width: 220, height: 44 }}
          placeholder="姓名 / 工号"
          value={keyword}
          onChange={(event) => setKeyword(event.target.value)}
          onPressEnter={() => {
            setPage(1)
            setQuery(keyword)
          }}
        />
        <Button
          type="primary"
          style={{ height: 44 }}
          onClick={() => {
            setPage(1)
            setQuery(keyword)
          }}
        >
          查询
        </Button>
      </Space>
      <Table<SnapshotRow>
        rowKey="id"
        size="small"
        loading={list.isLoading}
        columns={columns}
        dataSource={list.data?.items ?? []}
        scroll={{ x: 760 }}
        pagination={{
          current: page,
          pageSize: 20,
          total: list.data?.total ?? 0,
          onChange: setPage,
        }}
      />
    </div>
  )
}
