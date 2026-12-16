'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Table, Tag, Input, InputNumber, Space, Button, App, Select, Modal, Form, DatePicker, Progress, Popconfirm,
} from 'antd'
import {
  SearchOutlined, PlusOutlined, FormOutlined, StopOutlined, DeleteOutlined,
} from '@ant-design/icons'
import { useRouter, useSearchParams } from 'next/navigation'
import dayjs from 'dayjs'
import { useHasPermission } from '@/hooks/quality'
import { type StandardDocument, TASK_STATUS_META } from '@/types/quality'
import type { TestTaskListItem, TestTaskStatus } from '@/types/quality'
import { fetchTestTasks, createTestTask, updateTestTaskStatus, deleteTestTask, updateTestTaskReportDate, fetchStandardDocuments, fetchStandardItems, resolveBatchStandard } from '@/lib/api/quality'
import { unwrap, getErrMsg } from '@/lib/quality'

/** 批号解析结果（后端统一收敛点） */
interface ResolvedBatch {
  key: string
  product_code: string | null
  known_codes: string[]
  documents: { id: string; file_no: string; product_code: string | null; specification: string | null; valid_years: string | null }[]
}

/** 两份解析结果是否等价：等价时保留旧对象，避免下游 memo 身份变化触发级联重置 */
function sameResolved(a: ResolvedBatch, b: ResolvedBatch): boolean {
  return a.key === b.key
    && a.product_code === b.product_code
    && a.known_codes.join('|') === b.known_codes.join('|')
    && a.documents.map((d) => d.id).join('|') === b.documents.map((d) => d.id).join('|')
}

/** 建任务弹窗的预填内容（请检计划「建任务」入口传入） */
export interface CreateTaskPreset {
  product_name?: string
  batch_number?: string
}

export default function TaskFillIn({ createPreset, onCreatePresetConsumed }: {
  /** 变化时自动打开建任务弹窗并预填；消费后由子组件回调通知父级清空 */
  createPreset?: (CreateTaskPreset & { nonce: number }) | null
  onCreatePresetConsumed?: () => void
} = {}) {
  const router = useRouter()
  const { message } = App.useApp()
  const canCreate = useHasPermission('quality:task:create')
  const canReview = useHasPermission('quality:task:review')

  const onBatchVoid = async () => {
    setVoiding(true)
    let ok = 0
    for (const id of selectedKeys) {
      try {
        await unwrap(updateTestTaskStatus(id, 'void'))
        ok += 1
      } catch { /* 单条失败继续 */ }
    }
    setVoiding(false)
    message.success(`已作废 ${ok} 个任务` + (ok < selectedKeys.length ? `（${selectedKeys.length - ok} 个失败）` : ''))
    setSelectedKeys([])
    load(page)
  }
  const [loading, setLoading] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [voiding, setVoiding] = useState(false)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [data, setData] = useState<TestTaskListItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  // 输入草稿与已提交查询分离：只有点「搜索」/回车才发请求（此前每敲一键发一次）
  const [productDraft, setProductDraft] = useState('')
  const [fileNoDraft, setFileNoDraft] = useState('')
  const [fileNoFilter, setFileNoFilter] = useState<string | undefined>()
  const [productSearch, setProductSearch] = useState('')
  // URL ?status= / ?report_date= 预置筛选：首帧即读入（组件挂在 Suspense 边界内，
  // 无 SSR 水合问题，也不再需要 effect 触发第二次请求）
  const searchParams = useSearchParams()
  const [statusFilter, setStatusFilter] = useState<TestTaskStatus | undefined>(
    () => (searchParams.get('status') as TestTaskStatus | null) || undefined
  )
  const [reportDateFilter, setReportDateFilter] = useState<string | undefined>(
    () => searchParams.get('report_date') || undefined
  )

  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [productDocs, setProductDocs] = useState<StandardDocument[]>([])
  const [sopLoading, setSopLoading] = useState(false)
  const [sopOptions, setSopOptions] = useState<{ label: string; value: string }[]>([])
  // 批号解析结果（后端统一收敛点，替代本地 productCodes 前缀匹配）
  const [resolved, setResolved] = useState<ResolvedBatch | null>(null)
  const [resolving, setResolving] = useState(false)
  const [createForm] = Form.useForm()

  // 请求序号：静默刷新与筛选请求并发时丢弃过期响应，避免旧数据覆盖新筛选结果
  const loadSeqRef = useRef(0)
  const load = useCallback(async (p: number, silent = false) => {
    const seq = ++loadSeqRef.current
    // 静默刷新不置 loading：否则表格每 30 秒闪一次遮罩
    if (!silent) setLoading(true)
    try {
      const res = await unwrap(fetchTestTasks(productSearch || undefined, statusFilter, p, reportDateFilter, fileNoFilter))
      if (seq !== loadSeqRef.current) return
      setData(res.data)
      setTotal(res.meta.total)
    } catch (err: unknown) {
      if (!silent && seq === loadSeqRef.current) {
        message.error(getErrMsg(err) || '加载失败')
      }
    } finally {
      if (!silent && seq === loadSeqRef.current) setLoading(false)
    }
  }, [productSearch, statusFilter, reportDateFilter, fileNoFilter, message])

  useEffect(() => { (async () => { await load(page) })() }, [page, load])

  // 30 秒自动刷新：机器人侧填报后网页无需手动刷新（页面不可见时跳过；静默失败不弹错误）
  useEffect(() => {
    const timer = setInterval(() => {
      if (!document.hidden && !createOpen) load(page, true)
    }, 30000)
    return () => clearInterval(timer)
  }, [load, page, createOpen])

  // 弹窗首次打开前表单尚未挂载，此时 setFieldsValue 不生效：初始值同时经 initialValues 传入（挂载时生效）
  const [createInit, setCreateInit] = useState<CreateTaskPreset>({})
  const openCreateModal = async (preset?: CreateTaskPreset) => {
    setCreateInit(preset ?? {})
    createForm.resetFields()
    // 表单已挂载时直接写入（不传预填则写 undefined，清掉上一次的预填）；未挂载时由 initialValues 兜底
    createForm.setFieldsValue({ product_name: preset?.product_name, batch_number: preset?.batch_number })
    setSopOptions([])
    setCreateOpen(true)
    try {
      const res = await unwrap(fetchStandardDocuments())
      setProductDocs(res.data || [])
    } catch { message.warning('标准文档加载失败，建任务时可能无法选择项目') }
  }

  // 请检计划「建任务」入口：外部传入预填时打开建任务弹窗，一次性消费后通知父级清空。
  // 函数与回调都用 ref 持有最新值，下面的 effect 只依赖 createPreset（React Compiler 下不做手工 useCallback）
  const openCreateModalRef = useRef(openCreateModal)
  const consumePresetRef = useRef(onCreatePresetConsumed)
  useEffect(() => {
    openCreateModalRef.current = openCreateModal
    consumePresetRef.current = onCreatePresetConsumed
  })
  useEffect(() => {
    if (!createPreset) return
    ;(async () => { await openCreateModalRef.current(createPreset) })()
    consumePresetRef.current?.()
  }, [createPreset])

  // 产品名归一化（忽略空白差异，与后端匹配规则一致）
  const nameKey = (n: string) => n.replace(/\s+/g, '')

  // 产品名称选项：自动收敛去重（相同产品名只显示一条）
  const productOptions = useMemo(() => {
    const seen = new Map<string, string>()
    for (const d of productDocs) {
      const k = nameKey(d.product_name)
      if (!seen.has(k)) seen.set(k, d.product_name)
    }
    return Array.from(seen.values()).map((n) => ({ label: n, value: n }))
  }, [productDocs])

  // 批号必然含产品代号：选产品+填批号后自动识别批号开头的代号（最长前缀优先）
  const watchedProduct: string | undefined = Form.useWatch('product_name', createForm)
  const watchedBatch: string | undefined = Form.useWatch('batch_number', createForm)

  // 校验器内取最新文档列表（避免渲染闭包里的旧 productDocs 导致粘贴/输入法一次性输入时误报）
  const productDocsRef = useRef<StandardDocument[]>(productDocs)
  useEffect(() => { productDocsRef.current = productDocs }, [productDocs])

  // 批号解析：走后端统一收敛点（与机器人/建任务服务同一套 _match_docs_by_batch_code）。
  // 防抖 400ms，避免每敲一键打一次接口
  useEffect(() => {
    const product = watchedProduct?.trim()
    const batch = watchedBatch?.trim()
    if (!product || !batch) return
    let cancelled = false
    const timer = setTimeout(() => {
      ;(async () => {
        setResolving(true)
        try {
          const res = await unwrap(resolveBatchStandard(product, batch))
          if (!cancelled) {
            const next: ResolvedBatch = { key: `${product}|${batch}`, ...res.data }
            setResolved((prev) => (prev && sameResolved(prev, next) ? prev : next))
          }
        } catch (err: unknown) {
          if (!cancelled) {
            // 本地兜底：后端解析不可用（网络/权限/后端异常）时，
            // 用已加载的标准文档做同样的前缀匹配，避免弹窗死锁无法建任务
            const docs = productDocsRef.current.filter(
              (d) => nameKey(d.product_name) === nameKey(product) && d.product_code?.trim(),
            )
            const codes = [...new Set(docs.map((d) => d.product_code!.trim().toUpperCase()))]
              .sort((a, b) => b.length - a.length)
            const b = batch.toUpperCase()
            const code = codes.find((c) => b.startsWith(c)) ?? null
            const next: ResolvedBatch = {
              key: `${product}|${batch}`,
              product_code: code,
              known_codes: codes,
              documents: code
                ? docs
                    .filter((d) => d.product_code!.trim().toUpperCase() === code)
                    .map((d) => ({
                      id: d.id,
                      file_no: d.file_no,
                      product_code: d.product_code,
                      specification: d.specification,
                      valid_years: d.valid_years,
                    }))
                : [],
            }
            setResolved((prev) => (prev && sameResolved(prev, next) ? prev : next))
            message.warning(
              getErrMsg(err) || '批号解析失败',
            )
          }
        } finally {
          if (!cancelled) setResolving(false)
        }
      })()
    }, 400)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [watchedProduct, watchedBatch, message])

  // 后端解析出的产品代号（识别不到为 null）
  // 仅当前产品+批号组合的解析结果生效（派生，防旧结果串用）
  const resolvedKey = `${watchedProduct?.trim() || ''}|${watchedBatch?.trim() || ''}`
  const effectiveResolved = resolved?.key === resolvedKey ? resolved : null
  const matchedCode = effectiveResolved?.product_code ?? null

  // 标准文件 = 后端解析出的该代号标准文件（file_no 如 SOP.02.3205.010）；一个批号可开多份报告单 可多选
  const matchedDocIds: string[] | undefined = Form.useWatch('standard_document_ids', createForm)

  // 该代号下的标准文件选项（以后端解析结果为准）
  const docOptions = useMemo(
    () => (matchedCode ? (effectiveResolved?.documents || []).map((d) => ({ label: d.file_no, value: d.id })) : []),
    [effectiveResolved, matchedCode],
  )

  // 规格可选项：从后端解析出的标准文件 specification 合并解析（唯一规格自动默认）
  const specOptions = useMemo(() => {
    if (!matchedDocIds?.length) return []
    const parts = new Set<string>()
    for (const d of effectiveResolved?.documents || []) {
      if (!matchedDocIds.includes(d.id)) continue
      for (const s of (d.specification || '').split(/[、，,；;]/)) {
        const t = s.replace(/[。.]$/, '').trim()
        if (t) parts.add(t)
      }
    }
    return Array.from(parts)
  }, [effectiveResolved, matchedDocIds])

  const handleProductChange = () => {
    createForm.setFieldValue('batch_number', undefined)
    createForm.setFieldValue('standard_document_ids', undefined)
    createForm.setFieldValue('sop_ids', undefined)
    createForm.setFieldValue('specification', undefined)
    setSopOptions([])
  }

  // 识别出代号后：该代号只有一份标准文件时自动默认，多份时让用户勾选
  useEffect(() => {
    (async () => {
      createForm.setFieldValue('sop_ids', undefined)
      createForm.setFieldValue('specification', undefined)
      setSopOptions([])
      if (!matchedCode) {
        createForm.setFieldValue('standard_document_ids', undefined)
        return
      }
      if (docOptions.length === 1) {
        createForm.setFieldValue('standard_document_ids', [docOptions[0].value])
      } else {
        createForm.setFieldValue('standard_document_ids', undefined)
      }
    })()
  }, [matchedCode, docOptions, createForm])

  // 代号识别结果变化后重校验批号字段：清除粘贴/输入法一次性输入时遗留的旧校验结果
  useEffect(() => {
    if (!matchedCode) return
    createForm.validateFields(['batch_number']).catch(() => { /* 错误由表单字段呈现 */ })
  }, [matchedCode, createForm])

  // 选中标准文件后，加载其检验项目合并（首次默认全选）；增量只拉新勾选的文档，
  // 且保留用户已取消勾选的项目——此前任何一次勾选变化都会把 sop_ids 重置为全选，
  // 用户手动去掉的项目被悄悄勾回，建出的任务混入不想做的项目
  const sopItemsCacheRef = useRef(new Map<string, { label: string; value: string }[]>())
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      createForm.setFieldValue('specification', undefined)
      if (!matchedDocIds?.length) {
        setSopOptions([])
        createForm.setFieldValue('sop_ids', undefined)
        return
      }
      const cache = sopItemsCacheRef.current
      const added = matchedDocIds.filter((id) => !cache.has(id))
      setSopLoading(true)
      try {
        const addedOpts = await Promise.all(added.map(async (docId) => {
          const res = await unwrap(fetchStandardItems(docId))
          const opts = (res.data || []).map((it) => ({ label: `${it.sop_no || '无SOP号'} ${it.item_name}`, value: it.id }))
          cache.set(docId, opts)
          return opts
        }))
        if (cancelled) return
        const opts = matchedDocIds.flatMap((id) => cache.get(id) ?? [])
        setSopOptions(opts)
        const prev = createForm.getFieldValue('sop_ids') as string[] | undefined
        const addedIds = addedOpts.flat().map((o) => o.value)
        const next = prev == null
          ? opts.map((o) => o.value) // 首次进入或切换产品后重置：默认全选
          // 已有选择：保留仍存在的项 + 新勾选文档的项目默认勾上，用户取消过的不再复活
          : [...prev.filter((id) => opts.some((o) => o.value === id)), ...addedIds.filter((id) => !prev.includes(id))]
        createForm.setFieldValue('sop_ids', next)
        if (specOptions.length === 1) {
          createForm.setFieldValue('specification', specOptions[0])
        }
      } catch {
        if (!cancelled) message.error('加载检验项目失败')
      } finally {
        if (!cancelled) setSopLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [matchedDocIds, specOptions, createForm, message])

  const handleCreate = async () => {
    const values = await createForm.validateFields()
    if (!values.sop_ids?.length) {
      message.warning('请选择本批要做的检验项目')
      return
    }
    setCreating(true)
    try {
      await unwrap(createTestTask({
        product_name: values.product_name,
        batch_number: values.batch_number,
        production_date: values.production_date ? values.production_date.format('YYYY-MM-DD') : undefined,
        specification: values.specification,
        report_date: values.report_date ? values.report_date.format('YYYY-MM-DD') : undefined,
        // InputNumber 清空是 null：不传该字段，别让空值撞后端 int 校验
        culture_days: values.culture_days ?? undefined,
        standard_document_ids: values.standard_document_ids,
        standard_item_ids: values.sop_ids,
      }))
      message.success(`任务创建成功，已收录 ${values.sop_ids.length} 个检验项目`)
      setCreateOpen(false)
      setPage(1)
      load(1)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '创建失败')
    } finally {
      setCreating(false)
    }
  }

  const handleStatus = async (id: string, status: TestTaskStatus, tip: string) => {
    try {
      await unwrap(updateTestTaskStatus(id, status))
      message.success(tip)
      load(page)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '操作失败')
    }
  }

  const handleDelete = async (id: string) => {
    try {
      await unwrap(deleteTestTask(id))
      message.success('已删除')
      load(page)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '删除失败')
    }
  }

  const columns = [
    { title: '产品名称', dataIndex: 'product_name', key: 'product_name', width: 160, ellipsis: true },
    { title: '批号', dataIndex: 'batch_number', key: 'batch_number', width: 120 },
    { title: '生产日期', dataIndex: 'production_date', key: 'production_date', width: 110, render: (v: string | null) => v || '-' },
    {
      title: '出报日期', key: 'report_date', width: 150,
      render: (_: unknown, r: TestTaskListItem) => (
        <DatePicker
          size="small"
          style={{ width: '100%' }}
          value={r.report_date ? dayjs(r.report_date) : null}
          disabled={r.status === 'void' || !canCreate}
          placeholder="补录"
          onChange={async (d) => {
            try {
              await unwrap(updateTestTaskReportDate(r.id, d ? d.format('YYYY-MM-DD') : null))
              message.success(d ? '出报日期已更新' : '出报日期已清空')
              load(page)
            } catch (err: unknown) {
              message.error(getErrMsg(err) || '更新出报日期失败')
            }
          }}
        />
      ),
    },
    { title: '效期', dataIndex: 'expiry_date', key: 'expiry_date', width: 110, render: (v: string | null) => v || '-' },
    { title: 'COA表格编号', dataIndex: 'form_id', key: 'form_id', width: 150, render: (v: string | null) => v || '-' },
    {
      title: '状态', dataIndex: 'status', key: 'status', width: 90,
      render: (v: TestTaskStatus, r: TestTaskListItem) => {
        // 「待分配」派生口径与机器人一致：填报中且出报日期在未来
        const derived = v === 'in_progress' && r.report_date && r.report_date > dayjs().format('YYYY-MM-DD')
          ? { color: 'cyan', label: '待分配' }
          : (TASK_STATUS_META[v] ?? { color: 'default', label: v })
        return <Tag color={derived.color}>{derived.label}</Tag>
      },
    },
    {
      title: '进度', key: 'progress', width: 150,
      render: (_: unknown, r: TestTaskListItem) => (
        <Progress
          percent={r.results_total ? Math.round(r.results_filled / r.results_total * 100) : 0}
          size="small"
          format={() => `${r.results_filled}/${r.results_total}`}
        />
      ),
    },
    {
      title: '创建时间', dataIndex: 'created_at', key: 'created_at', width: 160,
      render: (v: string | null) => v ? new Date(v).toLocaleString('zh-CN') : '-',
    },
    {
      title: '操作', key: 'actions', width: 200,
      render: (_: unknown, r: TestTaskListItem) => (
        <Space>
          <Button size="small" type={r.status === 'in_progress' ? 'primary' : 'default'} icon={<FormOutlined />}
            onClick={() => router.push(`/quality/task/${r.id}`)}>
            {r.status === 'in_progress' ? '填报' : '查看'}
          </Button>
          {canReview && r.status !== 'void' && (
            <Popconfirm
              title={`确认作废任务 ${r.batch_number}？`}
              description="作废后不可恢复，该任务全部填报数据将不可再修改"
              okText="确认作废"
              cancelText="取消"
              okButtonProps={{ danger: true }}
              onConfirm={() => handleStatus(r.id, 'void', '任务已作废')}
            >
              <Button size="small" icon={<StopOutlined />}>作废</Button>
            </Popconfirm>
          )}
          {canReview && (
            <Popconfirm
              title={`确认删除任务 ${r.batch_number}？`}
              description="删除后该任务的填报数据与进度不可恢复"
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
      <Space style={{ marginBottom: 8 }} wrap>
        <Button onClick={() => setFiltersOpen((v) => !v)}>{filtersOpen ? '收起筛选' : '展开筛选'}</Button>
        {canCreate && (
          <Button type="primary" icon={<PlusOutlined />} onClick={() => openCreateModal()}>新建检验任务</Button>
        )}
        {canReview && (
          <Popconfirm title={`确认批量作废 ${selectedKeys.length} 个任务？`} onConfirm={onBatchVoid}>
            <Button danger loading={voiding} disabled={!selectedKeys.length}>批量作废</Button>
          </Popconfirm>
        )}
      </Space>
      {filtersOpen && (
        <Space style={{ marginBottom: 12 }} wrap>
          <Input placeholder="标准文件号（SOP.02.xxx）" allowClear style={{ width: 190 }} value={fileNoDraft}
            onChange={(e) => setFileNoDraft(e.target.value)}
            onPressEnter={() => { setFileNoFilter(fileNoDraft || undefined); setPage(1) }}
          />
          <Input placeholder="产品名称" allowClear value={productDraft}
            onChange={e => setProductDraft(e.target.value)}
            onPressEnter={() => { setProductSearch(productDraft); setPage(1) }}
            style={{ width: 180 }} prefix={<SearchOutlined />} />
          <Select
            placeholder="状态筛选" allowClear
            style={{ width: 140 }}
            value={statusFilter}
            onChange={(v) => { setStatusFilter(v); setPage(1) }}
            options={(Object.keys(TASK_STATUS_META) as TestTaskStatus[]).map((s) => ({ label: TASK_STATUS_META[s].label, value: s }))}
          />
          <DatePicker
            placeholder="出报日期筛选"
            style={{ width: 150 }}
            value={reportDateFilter ? dayjs(reportDateFilter) : null}
            onChange={(d) => { setReportDateFilter(d ? d.format('YYYY-MM-DD') : undefined); setPage(1) }}
          />
          <Button type="primary" onClick={() => { setProductSearch(productDraft); setFileNoFilter(fileNoDraft || undefined); setPage(1) }}>搜索</Button>
        </Space>
      )}

      <Table
        rowKey="id"
        columns={columns}
        dataSource={data}
        loading={loading}
        rowSelection={{ selectedRowKeys: selectedKeys, onChange: (keys) => setSelectedKeys(keys as string[]) }}
        pagination={{ current: page, pageSize: 20, total, onChange: (p) => setPage(p) }}
        size="small"
        scroll={{ x: 1100 }}
      />

      <Modal
        title="新建检验任务（产品 批号 标准文件 检验项目）"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={handleCreate}
        okText="创建"
        confirmLoading={creating}
        width="min(560px, 92vw)"
      >
        <Form form={createForm} layout="vertical" initialValues={createInit} className="mt-4">
          <Form.Item name="product_name" label="产品名称" rules={[{ required: true, message: '请选择产品' }]}>
            <Select
              showSearch
              placeholder="选择产品（需已在产品标准中导入）"
              options={productOptions}
              onChange={handleProductChange}
            />
          </Form.Item>
          <Form.Item
            name="batch_number"
            label="批号（自动识别产品代号）"
            validateTrigger="onBlur"
            rules={[
              { required: true, message: '请输入批号' },
              {
                // 直接按当前表单值与最新文档列表计算，不读渲染闭包，避免旧校验结果残留
                validator: (_: unknown, value: string | undefined) => {
                  if (!value) return Promise.resolve()
                  const product = createForm.getFieldValue('product_name') as string | undefined
                  if (!product) return Promise.resolve()
                  // 优先用后端解析返回的已知代号（三端收敛），本地计算兜底
                  const serverCodes = (effectiveResolved?.known_codes || []).map((c) => c.toUpperCase())
                  const localCodes = productDocsRef.current
                    .filter((d) => nameKey(d.product_name) === nameKey(product) && d.product_code?.trim())
                    .map((d) => d.product_code!.trim().toUpperCase())
                  const codes = serverCodes.length
                    ? serverCodes
                    : localCodes.sort((a, b) => b.length - a.length)
                  if (!codes.length) {
                    return Promise.reject(new Error('该产品标准未配置产品代号，请先在产品标准中补充'))
                  }
                  const b = value.trim().toUpperCase()
                  return codes.some((c) => b.startsWith(c))
                    ? Promise.resolve()
                    : Promise.reject(new Error(`批号开头未匹配到产品代号（该产品代号：${codes.join(' / ')}）`))
                },
              },
            ]}
          >
            <Input
              placeholder={watchedProduct ? '如 HAF2608001B（开头字母为产品代号）' : '请先选择产品名称'}
              disabled={!watchedProduct}
            />
          </Form.Item>
          <Form.Item name="standard_document_ids" label="标准文件（可多选，一个批号可开多份报告单）" rules={[{ required: true, message: '请选择标准文件' }]}>
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              loading={resolving}
              placeholder={matchedCode ? '勾选本批要开具报告单的标准文件（如 SOP.02.3205.010）' : '请先填写批号（自动识别产品代号）'}
              options={docOptions}
              disabled={!matchedCode}
            />
          </Form.Item>
          <Form.Item name="sop_ids" label="检验项目（勾选本批要做的，默认全选）" rules={[{ required: true, message: '请选择检验项目' }]}>
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              placeholder={matchedDocIds?.length ? '选择本批要做的检验项目' : '请先选择标准文件'}
              options={sopOptions}
              disabled={!matchedDocIds?.length}
              loading={sopLoading}
            />
          </Form.Item>
          <Form.Item name="specification" label="规格（本批）" rules={[{ required: true, message: '请选择规格' }]}>
            <Select
              placeholder={matchedDocIds?.length ? '选择本批规格' : '先选择标准文件'}
              options={specOptions.map((s) => ({ label: s, value: s }))}
              disabled={!matchedDocIds?.length}
            />
          </Form.Item>
          <Form.Item name="production_date" label="生产日期">
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="report_date" label="出报日期（可选，后续可在列表中补录）">
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
              <Form.Item
                name="culture_days" label="培养天数（微生物样品，可选）"
                tooltip="填写后若未给出报日期，出报日期自动=生产日期+培养天数"
              >
                <InputNumber min={0} max={120} precision={0} style={{ width: '100%' }} />
              </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
