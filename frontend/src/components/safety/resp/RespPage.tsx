'use client'

import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  App,
  Button,
  Card,
  Image,
  Input,
  Modal,
  Pagination,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Upload,
} from 'antd'
import { DownloadOutlined, SearchOutlined, UploadOutlined } from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import {
  createRespTask,
  downloadRespArchive,
  exportRespTask,
  fetchRespLedger,
  fetchRespSignatureImage,
  fetchRespStats,
  fetchRespTasks,
  fetchRespTemplates,
  remindRespTask,
  returnRespSignature,
  updateRespTemplateStatus,
  uploadRespTemplate,
} from '@/lib/api/safety-resp'
import { downloadBlob } from '@/lib/api/safety'
import { usePermission } from '@/hooks/usePermission'
import { fmtDateTime } from '@/components/safety/shared'
import type { RespLedgerItem, RespTask, RespTaskCreated, RespTemplate } from '@/types/safety'

const STATUS_LABELS: Record<string, { text: string; color: string }> = {
  待建行: { text: '待建行', color: 'default' },
  待签: { text: '待签', color: 'processing' },
  已取证: { text: '已签署', color: 'success' },
  已固化: { text: '已归档', color: 'success' },
  不一致: { text: '异常待处理', color: 'error' },
  已作废: { text: '已作废', color: 'default' },
}

const YEAR_NOW = new Date().getFullYear()

function statusTag(status: RespLedgerItem['status']) {
  const conf = STATUS_LABELS[status] ?? { text: status, color: 'default' }
  return <Tag color={conf.color}>{conf.text}</Tag>
}

export function RespPage() {
  const { hasPermission } = usePermission()
  const canManage = hasPermission('safety:resp:manage')
  const queryClient = useQueryClient()

  // ── 统计 ──
  const statsQuery = useQuery({ queryKey: ['resp', 'stats'], queryFn: () => fetchRespStats() })

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Card size="small">
        <Space size="large" wrap>
          <Statistic title="应签（未作废）" value={statsQuery.data?.total ?? 0} />
          <Statistic title="已签署" value={statsQuery.data?.signed ?? 0} />
          <Statistic title="未签" value={statsQuery.data?.unsigned ?? 0} />
          <Statistic title="异常待处理" value={statsQuery.data?.inconsistent ?? 0} />
          <Statistic title="已归档" value={statsQuery.data?.frozen ?? 0} />
          <Statistic
            title="签署率"
            value={Math.round((statsQuery.data?.sign_rate ?? 0) * 10000) / 100}
            suffix="%"
          />
        </Space>
      </Card>
      {canManage && <TemplatesCard onDone={() => queryClient.invalidateQueries({ queryKey: ['resp'] })} />}
      {canManage && <TasksCard onDone={() => queryClient.invalidateQueries({ queryKey: ['resp'] })} />}
      <LedgerCard canManage={canManage} />
    </Space>
  )
}

// ── 模板管理 ──

function TemplatesCard({ onDone }: { onDone: () => void }) {
  const { message } = App.useApp()
  const templatesQuery = useQuery({ queryKey: ['resp', 'templates'], queryFn: fetchRespTemplates })
  const [uploadOpen, setUploadOpen] = useState(false)

  const columns: ColumnsType<RespTemplate> = [
    { title: '模板名', dataIndex: 'name' },
    { title: '版本', dataIndex: 'version', width: 70 },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (s: string) =>
        s === 'active' ? <Tag color="success">启用中</Tag> : <Tag>已停用</Tag>,
    },
    {
      title: 'SHA-256',
      dataIndex: 'sha256',
      width: 180,
      render: (v: string) => <span style={{ fontFamily: 'monospace' }}>{v.slice(0, 16)}…</span>,
    },
    { title: '上传时间', dataIndex: 'created_at', width: 160, render: (v: string) => fmtDateTime(v) },
    {
      title: '操作',
      width: 100,
      render: (_, row) =>
        row.status === 'active' ? (
          <Button
            size="small"
            onClick={async () => {
              await updateRespTemplateStatus(row.id, 'retired')
              message.success('已停用')
              onDone()
            }}
          >
            停用
          </Button>
        ) : (
          <Button
            size="small"
            onClick={async () => {
              await updateRespTemplateStatus(row.id, 'active')
              message.success('已启用')
              onDone()
            }}
          >
            启用
          </Button>
        ),
    },
  ]

  return (
    <Card
      size="small"
      title="责任书模板"
      extra={
        <Button type="primary" icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>
          上传新版本
        </Button>
      }
    >
      <Table
        size="small"
        rowKey="id"
        columns={columns}
        dataSource={templatesQuery.data ?? []}
        loading={templatesQuery.isLoading}
        pagination={false}
      />
      <UploadTemplateModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        onDone={() => {
          setUploadOpen(false)
          message.success('模板已上传')
          onDone()
        }}
      />
    </Card>
  )
}

function UploadTemplateModal({
  open,
  onClose,
  onDone,
}: {
  open: boolean
  onClose: () => void
  onDone: () => void
}) {
  const { message } = App.useApp()
  const [name, setName] = useState('')
  const [remark, setRemark] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)

  return (
    <Modal
      title="上传责任书模板（PDF；同名自动升版本）"
      open={open}
      onCancel={onClose}
      confirmLoading={busy}
      onOk={async () => {
        if (!name.trim() || !file) {
          message.warning('请填模板名并选择 PDF 文件')
          return
        }
        setBusy(true)
        try {
          await uploadRespTemplate(name.trim(), file, remark.trim() || undefined)
          onDone()
        } catch (err) {
          message.error(err instanceof Error ? err.message : '上传失败')
        } finally {
          setBusy(false)
        }
      }}
    >
      <Space direction="vertical" style={{ width: '100%' }} size="middle">
        <Input placeholder="模板名（如：安全生产责任书·一线操作岗）" value={name} onChange={(e) => setName(e.target.value)} />
        <Input placeholder="备注（可选）" value={remark} onChange={(e) => setRemark(e.target.value)} />
        <Upload
          maxCount={1}
          accept=".pdf"
          beforeUpload={(file) => {
            setFile(file)
            return false
          }}
          onRemove={() => setFile(null)}
        >
          <Button icon={<UploadOutlined />}>选择 PDF 文件</Button>
        </Upload>
      </Space>
    </Modal>
  )
}

// ── 任务 ──

function TasksCard({ onDone }: { onDone: () => void }) {
  const { message } = App.useApp()
  const tasksQuery = useQuery({ queryKey: ['resp', 'tasks'], queryFn: fetchRespTasks })
  const templatesQuery = useQuery({ queryKey: ['resp', 'templates'], queryFn: fetchRespTemplates })
  const [createOpen, setCreateOpen] = useState(false)

  const remind = async (row: RespTask) => {
    try {
      const result = await remindRespTask(row.id)
      message.success(
        result.queued ? `已为 ${result.queued} 名未签者重发签署卡` : '没有需要催签的记录',
      )
      onDone()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '催签失败')
    }
  }

  const exportZip = async (row: RespTask) => {
    try {
      const blob = await exportRespTask(row.id)
      downloadBlob(blob, `${row.title}.zip`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出失败')
    }
  }

  const columns: ColumnsType<RespTask> = [
    { title: '任务', dataIndex: 'title' },
    { title: '年度', dataIndex: 'year', width: 80 },
    {
      title: '类型',
      dataIndex: 'kind',
      width: 90,
      render: (k: string) => (k === 'annual' ? '年度批量' : '入职补签'),
    },
    {
      title: '应签/已签/已归档',
      width: 140,
      render: (_, row) => `${row.total_count} / ${row.signed_count} / ${row.frozen_count}`,
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (s: string) =>
        s === 'in_progress' ? <Tag color="processing">进行中</Tag> : s === 'completed' ? <Tag color="success">已完成</Tag> : <Tag>已关闭</Tag>,
    },
    { title: '发起时间', dataIndex: 'created_at', width: 160, render: (v: string) => fmtDateTime(v) },
    {
      title: '操作',
      width: 150,
      render: (_, row) => (
        <Space size="small">
          {row.status === 'in_progress' && (
            <Button size="small" onClick={() => remind(row)}>
              催签
            </Button>
          )}
          <Button size="small" icon={<DownloadOutlined />} onClick={() => exportZip(row)}>
            导出
          </Button>
        </Space>
      ),
    },
  ]

  return (
    <Card
      size="small"
      title="签署任务"
      extra={
        <Button type="primary" onClick={() => setCreateOpen(true)}>
          发起年度签署
        </Button>
      }
    >
      <Table size="small" rowKey="id" columns={columns} dataSource={tasksQuery.data ?? []} loading={tasksQuery.isLoading} pagination={false} />
      <CreateTaskModal
        open={createOpen}
        templates={templatesQuery.data ?? []}
        onClose={() => setCreateOpen(false)}
        onDone={(created) => {
          setCreateOpen(false)
          message.success(
            `已生成 ${created.created_count} 条签署记录` +
              (created.skipped_unresolved ? `，${created.skipped_unresolved} 人因无飞书账号被跳过` : ''),
          )
          onDone()
        }}
      />
    </Card>
  )
}

function CreateTaskModal({
  open,
  templates,
  onClose,
  onDone,
}: {
  open: boolean
  templates: RespTemplate[]
  onClose: () => void
  onDone: (created: RespTaskCreated) => void
}) {
  const { message } = App.useApp()
  const active = useMemo(() => templates.filter((t) => t.status === 'active'), [templates])
  const [title, setTitle] = useState(`${YEAR_NOW} 年度安全生产责任书签订`)
  const [year, setYear] = useState<number>(YEAR_NOW + 1 > 2026 ? YEAR_NOW : YEAR_NOW)
  const [templateId, setTemplateId] = useState<string>('')
  const [scopeKind, setScopeKind] = useState<'all' | 'departments'>('all')
  const [departments, setDepartments] = useState('')
  const [busy, setBusy] = useState(false)

  return (
    <Modal
      title="发起年度签署任务"
      open={open}
      onCancel={onClose}
      confirmLoading={busy}
      onOk={async () => {
        if (!title.trim() || !templateId) {
          message.warning('请填任务名并选择启用中的模板')
          return
        }
        setBusy(true)
        try {
          const created = await createRespTask({
            title: title.trim(),
            year,
            template_id: templateId,
            scope_kind: scopeKind,
            departments:
              scopeKind === 'departments'
                ? departments.split(/[,，\n]/).map((s) => s.trim()).filter(Boolean)
                : [],
          })
          onDone(created)
        } catch (err) {
          message.error(err instanceof Error ? err.message : '发起失败')
        } finally {
          setBusy(false)
        }
      }}
    >
      <Space direction="vertical" style={{ width: '100%' }} size="middle">
        <Input placeholder="任务名" value={title} onChange={(e) => setTitle(e.target.value)} />
        <Space>
          <Input
            style={{ width: 120 }}
            type="number"
            prefix="年度"
            value={year}
            onChange={(e) => setYear(Number(e.target.value) || YEAR_NOW)}
          />
          <Select
            style={{ width: 320 }}
            placeholder="选择启用中的模板"
            value={templateId || undefined}
            onChange={(v) => setTemplateId(v)}
            options={active.map((t) => ({ value: t.id, label: `${t.name} v${t.version}` }))}
          />
        </Space>
        <Space>
          <Select
            style={{ width: 160 }}
            value={scopeKind}
            onChange={(v) => setScopeKind(v)}
            options={[
              { value: 'all', label: '全员' },
              { value: 'departments', label: '按部门' },
            ]}
          />
          {scopeKind === 'departments' && (
            <Input.TextArea
              style={{ width: 360 }}
              rows={2}
              placeholder="部门名，逗号或换行分隔（与 HR 部门名一致）"
              value={departments}
              onChange={(e) => setDepartments(e.target.value)}
            />
          )}
        </Space>
      </Space>
    </Modal>
  )
}

// ── 台账 ──

function LedgerCard({ canManage }: { canManage: boolean }) {
  const { message } = App.useApp()
  const [taskId, setTaskId] = useState<string | undefined>()
  const [status, setStatus] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [previewId, setPreviewId] = useState<string | null>(null)
  const [previewSrc, setPreviewSrc] = useState<string | null>(null)
  const [returnTarget, setReturnTarget] = useState<RespLedgerItem | null>(null)
  const pageSize = 20

  const tasksQuery = useQuery({ queryKey: ['resp', 'tasks'], queryFn: fetchRespTasks })
  const ledgerQuery = useQuery({
    queryKey: ['resp', 'ledger', taskId, status, keyword, page],
    queryFn: () => fetchRespLedger({ task_id: taskId, status, keyword, page, page_size: pageSize }),
  })

  const columns: ColumnsType<RespLedgerItem> = [
    { title: '责任书编号', dataIndex: 'resp_no', width: 150 },
    { title: '姓名', dataIndex: 'employee_name', width: 100 },
    { title: '工号', dataIndex: 'employee_no', width: 110 },
    { title: '部门', dataIndex: 'department' },
    { title: '状态', dataIndex: 'status', width: 110, render: (s) => statusTag(s) },
    {
      title: '签署时间',
      dataIndex: 'signed_at',
      width: 160,
      render: (v: string | null) => (v ? fmtDateTime(v) : '—'),
    },
    { title: '退回', dataIndex: 'return_count', width: 60 },
    {
      title: '归档件',
      width: 90,
      render: (_, row) =>
        row.status === '已固化' && canManage ? (
          <Button
            size="small"
            icon={<DownloadOutlined />}
            onClick={async () => {
              try {
                const blob = await downloadRespArchive(row.id)
                downloadBlob(blob, `${row.resp_no}.pdf`)
              } catch (err) {
                message.error(err instanceof Error ? err.message : '下载失败')
              }
            }}
          >
            下载
          </Button>
        ) : (
          '—'
        ),
    },
    {
      title: '签字审核',
      width: 150,
      render: (_, row) =>
        row.status === '已取证' ? (
          <Space size="small">
            <Button
              size="small"
              onClick={async () => {
                try {
                  const blob = await fetchRespSignatureImage(row.id)
                  if (previewSrc) URL.revokeObjectURL(previewSrc)
                  setPreviewSrc(URL.createObjectURL(blob))
                  setPreviewId(row.id)
                } catch (err) {
                  message.error(err instanceof Error ? err.message : '读取签名失败')
                }
              }}
            >
              签名
            </Button>
            {canManage && (
              <Button size="small" danger onClick={() => setReturnTarget(row)}>
                退回
              </Button>
            )}
          </Space>
        ) : (
          '—'
        ),
    },
  ]

  return (
    <Card size="small" title="签署台账">
      <Space style={{ marginBottom: 12 }} wrap>
        <Select
          style={{ width: 260 }}
          placeholder="任务"
          allowClear
          value={taskId}
          onChange={(v) => {
            setTaskId(v)
            setPage(1)
          }}
          options={(tasksQuery.data ?? []).map((t) => ({ value: t.id, label: t.title }))}
        />
        <Select
          style={{ width: 140 }}
          placeholder="状态"
          allowClear
          value={status}
          onChange={(v) => {
            setStatus(v)
            setPage(1)
          }}
          options={Object.entries(STATUS_LABELS).map(([value, conf]) => ({ value, label: conf.text }))}
        />
        <Input
          style={{ width: 220 }}
          placeholder="姓名/工号/编号"
          prefix={<SearchOutlined />}
          allowClear
          onChange={(e) => {
            setKeyword(e.target.value)
            setPage(1)
          }}
        />
      </Space>
      <Table
        size="small"
        rowKey="id"
        columns={columns}
        dataSource={ledgerQuery.data?.items ?? []}
        loading={ledgerQuery.isLoading}
        pagination={false}
      />
      <Pagination
        style={{ marginTop: 12, textAlign: 'right' }}
        current={page}
        pageSize={pageSize}
        total={ledgerQuery.data?.total ?? 0}
        onChange={setPage}
        showSizeChanger={false}
        showTotal={(total) => `共 ${total} 条`}
      />
      <Modal
        title={previewId ? `签名预览（${previewId.slice(0, 8)}…）` : '签名预览'}
        open={previewId !== null}
        onCancel={() => {
          if (previewSrc) URL.revokeObjectURL(previewSrc)
          setPreviewSrc(null)
          setPreviewId(null)
        }}
        footer={null}
        width={560}
      >
        {previewSrc && <Image src={previewSrc} alt="签名" style={{ width: '100%' }} />}
      </Modal>
      <ReturnModal
        target={returnTarget}
        onClose={() => setReturnTarget(null)}
        onDone={() => {
          setReturnTarget(null)
          message.success('已退回，签字已清除并通知本人重签')
          ledgerQuery.refetch()
        }}
      />
    </Card>
  )
}

function ReturnModal({
  target,
  onClose,
  onDone,
}: {
  target: RespLedgerItem | null
  onClose: () => void
  onDone: () => void
}) {
  const { message } = App.useApp()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)

  return (
    <Modal
      title={target ? `人工审核退回：${target.employee_name}（${target.resp_no}）` : ''}
      open={target !== null}
      onCancel={onClose}
      confirmLoading={busy}
      onOk={async () => {
        if (!target) return
        if (reason.trim().length < 2) {
          message.warning('请填退回原因（进退回留痕）')
          return
        }
        setBusy(true)
        try {
          await returnRespSignature(target.id, reason.trim())
          onDone()
        } catch (err) {
          message.error(err instanceof Error ? err.message : '退回失败')
        } finally {
          setBusy(false)
        }
      }}
    >
      <Space direction="vertical" style={{ width: '100%' }} size="middle">
        <Input.TextArea
          rows={3}
          placeholder="退回原因（如：签名与本人手写不符，请重新手写签署）"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <span style={{ color: '#999' }}>
          退回会清除其签字字段并通知本人重签；连续退回达上限将标记「不一致」。历史留痕不删除。
        </span>
      </Space>
    </Modal>
  )
}
