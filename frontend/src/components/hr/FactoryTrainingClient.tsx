'use client'

/**
 * 厂级培训（两级）：一级集中培训批次 + 各部门二级转训登记。
 *
 * 一级名单 = 发起部门全员 + 勾选「全员参加一级」的部门全员 + 一级培训师/部门负责人/安全员，
 * 按工号去重（一人身兼数职只算一次）；勾选部门默认预勾「无在职一级培训师」的建议值，可改。
 * 二级转训 = 其余部门由一级培训师回部门转训，「登记」弹窗直接从培训
 * 人员名单勾选参训人员（自动排除一级人员）→ 生成材料（培训通知 + 签到表 + 效果评估表）
 * → 一键写台账；覆盖核查点名漏训的人。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Col,
  DatePicker,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  ArrowLeftOutlined,
  BellOutlined,
  DeleteOutlined,
  EditOutlined,
  FileZipOutlined,
  PlusOutlined,
  ReloadOutlined,
  UserAddOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import {
  createFactoryBatch,
  deleteFactoryBatch,
  exportFactoryBatchMaterials,
  exportFactoryRecordMaterials,
  fetchAllTrainingRoster,
  fetchDepartmentsAction,
  fetchFactoryBatch,
  fetchFactoryBatchCoverage,
  fetchFactoryBatches,
  fetchFactoryLevel1Suggestions,
  refreshFactoryBatchRoster,
  setFactoryBatchExtras,
  updateFactoryDeptRecord,
  writeFactoryRecordLedgers,
} from '@/actions/hr'
import SopMaterialsModal, { randomStats } from '@/components/hr/sop-training/SopMaterialsModal'
import { downloadBase64File } from '@/lib/hr'
import type { SopEvaluationStats, SopMaterialsPreview } from '@/types/hr'
import type {
  FactoryBatchDetail,
  FactoryCoverageResult,
  FactoryDeptRecord,
  FactoryLevel1RosterRow,
} from '@/types/hr/factoryTraining'

const PAGE_SIZE = 50
// 一级名单可带出的角色分类（与后端 ROLE_* 常量对应，默认全部）
const ROLE_OPTIONS = ['一级培训师', '部门负责人', '安全员']

// 二级转训「已登记」= 转训日期和参训名单都填了；材料上的日期与名单以登记为准，没登记的部门不出材料
const isRegistered = (record: FactoryDeptRecord) =>
  !!record.training_date && (record.trainees || []).length > 0

interface RosterPersonOption {
  employee_number: string
  name: string
  department: string
}

/**
 * @param year 嵌入年度计划厂级板块时传入：批次列表按该年过滤、新建默认该年
 * @param embedded 嵌入模式（去掉独立页的说明，配合外层页签使用）
 * @param planItems 计划明细驱动的嵌入模式：培训执行页直接列计划明细条目，
 *                  每条「执行」发起一个批次（一条明细=一场培训），不再单独新建批次
 * @param onNotify  行内「通知」：跳培训通知页生成材料（计划模式才有）
 * @param onDelete  行内「删除」：删除该条计划明细（计划模式才有）
 */
export interface PlanItemLite {
  id: string
  month?: string | null
  content_and_textbook?: string | null
  target_audience?: string | null
  position_and_count?: string | null
  training_method?: string | null
  assessment_method?: string | null
  location?: string | null
  duration_hours?: number | null
  confirm_date?: string | null
  notes?: string | null
  remarks?: string | null
}

export default function FactoryTrainingClient({ year: yearProp, embedded = false, planItems, onNotify, onDelete }: {
  year?: number
  embedded?: boolean
  planItems?: PlanItemLite[]
  onNotify?: (item: PlanItemLite) => void
  onDelete?: (item: PlanItemLite) => void | Promise<void>
} = {}) {
  const { message, modal } = App.useApp()
  const planMode = !!(embedded && planItems)

  // ─── 列表态 ───
  const [batches, setBatches] = useState<FactoryBatchDetail[]>([])
  const [loading, setLoading] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [createForm] = Form.useForm()
  const [departments, setDepartments] = useState<string[]>([])
  const [suggested, setSuggested] = useState<string[]>([])
  const [creating, setCreating] = useState(false)

  // ─── 详情态 ───
  const [batch, setBatch] = useState<FactoryBatchDetail | null>(null)
  const [itemsView, setItemsView] = useState(true) // 计划模式：条目列表 ↔ 批次详情
  const [createItem, setCreateItem] = useState<PlanItemLite | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [coverage, setCoverage] = useState<FactoryCoverageResult | null>(null)
  const [coverageLoading, setCoverageLoading] = useState(false)
  const [extrasOpen, setExtrasOpen] = useState(false)
  const [extrasForm] = Form.useForm()
  const [rosterOptions, setRosterOptions] = useState<RosterPersonOption[]>([])
  const [recordEdit, setRecordEdit] = useState<FactoryDeptRecord | null>(null)
  const [recordForm] = Form.useForm()
  // 生成二级转训材料中（单个部门 / 整批打包共用，防止重复点击重复下载）
  const [materialsBusy, setMaterialsBusy] = useState(false)
  // 单个部门「生成材料」的评估表统计弹窗：点行内按钮时定下基数与默认值，换 key 重挂载
  const [materialsOpen, setMaterialsOpen] = useState(false)
  const [materialsTarget, setMaterialsTarget] = useState<{
    record: FactoryDeptRecord
    base: SopMaterialsPreview
    initial: SopEvaluationStats | null
  } | null>(null)
  const [materialsSeq, setMaterialsSeq] = useState(0)
  // 行内删除确认框正打开的那条明细：确认框打开时收起图标上的悬停提示
  // （两者都朝上弹，鼠标停在图标上时会叠在一起、盖住「取消」）
  const [confirmingId, setConfirmingId] = useState<string | null>(null)
  // 登记弹窗：该部门在培训名单里的在职人员（已排除一级名单成员），供直接勾选
  const [recordRoster, setRecordRoster] = useState<RosterPersonOption[]>([])


  const loadBatches = useCallback(async () => {
    setLoading(true)
    try {
      const data = await fetchFactoryBatches(yearProp ? { year: yearProp } : undefined)
      setBatches(data || [])
    } catch (err: any) {
      message.error(err.message || '加载批次失败')
    } finally {
      setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [yearProp])

  const loadDetail = useCallback(async (batchId: string) => {
    setDetailLoading(true)
    try {
      const data = await fetchFactoryBatch(batchId)
      setBatch(data)
    } catch (err: any) {
      message.error(err.message || '加载批次详情失败')
    } finally {
      setDetailLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    loadBatches()
    fetchDepartmentsAction({ page_size: 200 })
      .then((res) => setDepartments((res.data || []).map((d: any) => d.name)))
      .catch(() => { /* 部门列表加载失败不阻塞 */ })
    fetchFactoryLevel1Suggestions()
      .then((res) => setSuggested(res.suggested_departments || []))
      .catch(() => { /* 建议加载失败不阻塞 */ })
  }, [loadBatches])

  // 手动补人下拉用全厂在职名单
  useEffect(() => {
    if (!extrasOpen) return
    fetchAllTrainingRoster({})
      .then((res) => {
        const options = (res.data || [])
          .filter((e: any) => e.status === '在职' && e.employee_number)
          .map((e: any) => ({
            employee_number: e.employee_number,
            name: e.name,
            department: e.department || '',
          }))
        setRosterOptions(options)
      })
      .catch(() => message.error('加载员工名单失败'))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [extrasOpen])

  const openDetail = (batchId: string) => {
    setCoverage(null)
    loadDetail(batchId)
  }

  // ─── 创建批次 ───

  const openCreate = () => {
    createForm.resetFields()
    createForm.setFieldsValue({
      year: yearProp ?? dayjs().year(),
      initiator_department: undefined,
      level1_all_departments: suggested,
      include_roles: [...ROLE_OPTIONS],
    })
    setCreateOpen(true)
  }

  const handleCreate = async () => {
    try {
      const values = await createForm.validateFields()
      setCreating(true)
      const res = await createFactoryBatch({
        year: values.year,
        plan_item_id: createItem?.id ?? null,
        include_roles: values.include_roles ?? null,
        subject: values.subject.trim(),
        initiator_department: values.initiator_department,
        level1_date: values.level1_date ? values.level1_date.format('YYYY-MM-DD') : null,
        level1_all_departments: values.level1_all_departments || [],
        remark: values.remark?.trim() || null,
      })
      message.success(
        res.level2_created.length
          ? `批次已创建，${res.level2_created.length} 个部门将开展二级转训`
          : '批次已创建（没有部门需要二级转训）',
      )
      if (res.warnings.length) {
        modal.warning({
          title: '一级名单有提示',
          content: (
            <ul className="list-disc pl-5 max-h-60 overflow-auto">
              {res.warnings.map((w, i) => <li key={i}>{w}</li>)}
            </ul>
          ),
          width: 560,
        })
      }
      setCreateOpen(false)
      setCreateItem(null)
      loadBatches()
      if (planMode) {
        // 从计划明细发起：直接进入批次详情继续登记二级转训
        openDetail(res.batch.id)
        setItemsView(false)
      }
    } catch (err: any) {
      if (err?.errorFields) return // 表单校验错误
      message.error(err.message || '创建失败')
    } finally {
      setCreating(false)
    }
  }

  // 发起部门变化时把勾选建议重置为「建议 - 发起部门」
  const handleInitiatorChange = (dept: string) => {
    createForm.setFieldsValue({
      level1_all_departments: suggested.filter((d) => d !== dept),
    })
  }

  const handleDeleteBatch = async (batchId: string) => {
    try {
      await deleteFactoryBatch(batchId)
      message.success('批次已删除')
      if (batch?.id === batchId) setBatch(null)
      loadBatches()
    } catch (err: any) {
      message.error(err.message || '删除失败')
    }
  }

  // ─── 详情操作 ───

  const handleRefreshRoster = async () => {
    if (!batch) return
    setDetailLoading(true)
    try {
      const res = await refreshFactoryBatchRoster(batch.id)
      setBatch(res.batch)
      message.success('一级名单已按最新名单与角色配置刷新')
      if (res.warnings.length) message.warning(`刷新完成，有 ${res.warnings.length} 条提示，见名单区`)
      loadBatches()
    } catch (err: any) {
      message.error(err.message || '刷新失败')
    } finally {
      setDetailLoading(false)
    }
  }

  const loadCoverage = async () => {
    if (!batch) return
    setCoverageLoading(true)
    try {
      const res = await fetchFactoryBatchCoverage(batch.id)
      setCoverage(res)
    } catch (err: any) {
      message.error(err.message || '覆盖核查失败')
    } finally {
      setCoverageLoading(false)
    }
  }

  const handleSaveExtras = async () => {
    if (!batch) return
    try {
      const values = await extrasForm.validateFields()
      const numbers: string[] = Array.isArray(values.extras) ? values.extras : []
      const extras = numbers
        .map((n) => rosterOptions.find((o) => o.employee_number === n))
        .filter(Boolean)
        .map((o) => ({ employee_number: o!.employee_number, name: o!.name }))
      const res = await setFactoryBatchExtras(batch.id, extras)
      setBatch(res.batch)
      message.success(
        res.warnings.length ? `已保存（${res.warnings.length} 条提示）` : '手动补充已保存',
      )
      setExtrasOpen(false)
    } catch (err: any) {
      if (err?.errorFields) return
      message.error(err.message || '保存失败')
    }
  }

  const handleSaveRecord = async () => {
    if (!recordEdit || !batch) return
    try {
      const values = await recordForm.validateFields()
      // 参训人员姓名映射：部门名单 + 已登记人员（附件解析带来的跨部门人）
      const numberToName = new Map<string, string>()
      for (const t of recordEdit.trainees || []) numberToName.set(t.employee_number, t.name)
      for (const o of recordRoster) numberToName.set(o.employee_number, o.name)
      const trainees = ((values.trainees as string[]) || []).map((n) => ({
        employee_number: n,
        name: numberToName.get(n) || n,
      }))
      const res = await updateFactoryDeptRecord(batch.id, recordEdit.id, {
        trainer_employee_number: values.trainer_employee_number || null,
        trainer_name:
          rosterOptions.find((o) => o.employee_number === values.trainer_employee_number)?.name ??
          recordEdit.trainer_name,
        training_date: values.training_date ? values.training_date.format('YYYY-MM-DD') : null,
        status: values.status,
        trainees,
      })
      message.success(
        res.traineesDropped ? `已更新（${res.traineesDropped} 人因已在一级名单/重复被剔除）` : '二级转训登记已保存',
      )
      setRecordEdit(null)
      await loadDetail(batch.id)
      loadBatches()
    } catch (err: any) {
      if (err?.errorFields) return
      message.error(err.message || '更新失败')
    }
  }

  const handleWriteLedgers = async (record: FactoryDeptRecord) => {
    if (!batch) return
    try {
      const res = await writeFactoryRecordLedgers(batch.id, record.id)
      message.success(res.message)
      await loadDetail(batch.id)
    } catch (err: any) {
      message.error(err.message || '写台账失败')
    }
  }

  // ─── 二级转训材料（培训通知 + 签到表 + 效果评估表） ───

  // 点「生成材料」先弹评估表统计：名单人员默认全部实到（优秀/合格按比例预填），可改、可清空
  const openMaterials = (record: FactoryDeptRecord) => {
    // 病假/产假的人不在二级名单里（评估表上另行列示），应到基数就是参训人数
    const base: SopMaterialsPreview = {
      expected_count: (record.trainees || []).length,
      sick_leave: 0,
      maternity_leave: 0,
    }
    setMaterialsTarget({ record, base, initial: base.expected_count > 0 ? randomStats(base) : null })
    setMaterialsOpen(true)
    setMaterialsSeq((n) => n + 1)
  }

  // stats=null 是弹窗里点了「清空」：评估表统计区留空
  const handleExportRecordMaterials = async (record: FactoryDeptRecord, stats: SopEvaluationStats | null) => {
    if (!batch) return
    setMaterialsBusy(true)
    try {
      const r = await exportFactoryRecordMaterials(batch.id, record.id, stats)
      downloadBase64File(r.base64, r.filename)
      setMaterialsOpen(false)
      message.success(`已生成「${record.department}」的二级转训材料（通知 + 签到表 + 评估表）`)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '生成材料失败')
    } finally {
      setMaterialsBusy(false)
    }
  }

  // 整批打包：已登记的部门各出一套、按部门分文件夹；没登记的部门跳过并在确认框里点名
  const handleExportBatchMaterials = () => {
    if (!batch) return
    const records = batch.records || []
    const registered = records.filter(isRegistered)
    const skipped = records.filter((r) => !isRegistered(r))
    if (registered.length === 0) {
      message.warning('还没有已登记的二级转训：请先在各部门「登记」里填写转训日期并勾选参训名单')
      return
    }
    modal.confirm({
      title: '打包全部二级转训材料',
      width: 560,
      content: (
        <div className="space-y-2">
          <div>
            将为 <b>{registered.length}</b> 个已登记的部门各生成一套材料（培训通知 + 培训签到表 +
            培训效果评估表），按部门分文件夹打包成一个 zip。
          </div>
          <div>
            效果评估表按默认口径预填：名单人员全部实到、全部参加考核，优秀/合格按比例填写；
            要按部门调整（有人请假等），用该部门行内的「生成材料」。
          </div>
          {skipped.length > 0 && (
            <div style={{ color: 'var(--color-warning)' }}>
              未登记（没填转训日期或没勾参训名单）的 {skipped.length} 个部门会跳过：
              {skipped.map((r) => r.department).join('、')}
            </div>
          )}
        </div>
      ),
      okText: '生成并下载',
      cancelText: '取消',
      onOk: async () => {
        setMaterialsBusy(true)
        try {
          const r = await exportFactoryBatchMaterials(batch.id)
          downloadBase64File(r.base64, r.filename)
          message.success(`已生成 ${registered.length} 个部门的二级转训材料`)
        } catch (err) {
          message.error(err instanceof Error ? err.message : '打包材料失败')
        } finally {
          setMaterialsBusy(false)
        }
      },
    })
  }

  // ─── 表格列 ───

  const batchColumns = useMemo(
    () => [
      { title: '年度', dataIndex: 'year', width: 80 },
      {
        title: '培训主题',
        dataIndex: 'subject',
        render: (text: string, row: FactoryBatchDetail) => (
          <a onClick={() => openDetail(row.id)}>{text}</a>
        ),
      },
      { title: '发起部门', dataIndex: 'initiator_department', width: 160 },
      {
        title: '一级培训日期',
        dataIndex: 'level1_date',
        width: 120,
        render: (v: string | null) => v || '—',
      },
      { title: '一级人数', dataIndex: 'level1_count', width: 90 },
      {
        title: '二级转训进度',
        key: 'level2',
        width: 130,
        render: (_: unknown, row: FactoryBatchDetail) => (
          <span>{row.level2_done}/{row.level2_total} 部门完成</span>
        ),
      },
      {
        title: '状态',
        dataIndex: 'status',
        width: 90,
        render: (v: string) =>
          v === '已完成' ? <Tag color="green">已完成</Tag> : <Tag color="blue">进行中</Tag>,
      },
      {
        title: '操作',
        key: 'actions',
        width: 140,
        render: (_: unknown, row: FactoryBatchDetail) => (
          <Space>
            <Button size="small" onClick={() => openDetail(row.id)}>详情</Button>
            <Popconfirm
              title="删除批次会一并删除各部门二级记录（已写台账保留），确定？"
              onConfirm={() => handleDeleteBatch(row.id)}
            >
              <Button size="small" danger>删除</Button>
            </Popconfirm>
          </Space>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [batch],
  )

  const level1Columns = [
    { title: '部门', dataIndex: 'department', width: 180 },
    { title: '姓名', dataIndex: 'name', width: 120 },
    { title: '工号', dataIndex: 'employee_number', width: 110 },
    {
      title: '参训身份',
      dataIndex: 'roles',
      render: (roles: string[]) =>
        roles.length ? (
          <Space size={4} wrap>
            {roles.map((r) => <Tag key={r} color={r === '手动补充' ? 'orange' : 'blue'}>{r}</Tag>)}
          </Space>
        ) : '—',
    },
    { title: '进入名单缘由', dataIndex: 'reasons', render: (v: string[]) => (v || []).join('；') },
  ]

  const recordColumns = [
    { title: '部门', dataIndex: 'department', width: 170 },
    {
      title: '转训人',
      key: 'trainer',
      width: 140,
      render: (_: unknown, row: FactoryDeptRecord) =>
        row.trainer_name ? (
          <span>{row.trainer_name}{row.trainer_employee_number ? ` (${row.trainer_employee_number})` : ''}</span>
        ) : <Tag color="volcano">未配置一级培训师</Tag>,
    },
    {
      title: '转训日期',
      dataIndex: 'training_date',
      width: 110,
      render: (v: string | null) => v || '—',
    },
    { title: '参训人数', key: 'trainees', width: 90, render: (_: unknown, r: FactoryDeptRecord) => (r.trainees || []).length },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) =>
        v === '已完成' ? <Tag color="green">已完成</Tag> : <Tag color="gold">待转训</Tag>,
    },
    {
      title: '台账',
      dataIndex: 'ledgers_written_at',
      width: 100,
      render: (v: string | null) =>
        v ? <Tag color="green">已写 {v.slice(0, 10)}</Tag> : '—',
    },
    {
      title: '操作',
      key: 'actions',
      width: 300,
      render: (_: unknown, row: FactoryDeptRecord) => (
        <Space size={4}>
          <Button size="small" icon={<EditOutlined />} onClick={() => {
            setRecordEdit(row)
            recordForm.setFieldsValue({
              trainer_employee_number: row.trainer_employee_number,
              training_date: row.training_date ? dayjs(row.training_date) : null,
              status: row.status,
              trainees: (row.trainees || []).map((t) => t.employee_number),
            })
            // 从培训人员名单取该部门在职人员，排除已参加一级培训的
            const lvl1 = new Set((batch?.level1_roster || []).map((r) => r.employee_number))
            fetchAllTrainingRoster({ department: row.department })
              .then((res) => {
                setRecordRoster((res.data || [])
                  .filter((e: any) => e.status === '在职' && e.employee_number && !lvl1.has(e.employee_number))
                  .map((e: any) => ({ employee_number: e.employee_number, name: e.name, department: e.department || '' })))
              })
              .catch(() => message.error('加载部门培训名单失败'))
          }}>登记</Button>
          <Tooltip title={isRegistered(row) ? undefined : '先登记转训日期和参训名单，才能生成材料'}>
            <Button
              size="small"
              icon={<FileZipOutlined />}
              disabled={!isRegistered(row)}
              loading={materialsBusy}
              onClick={() => openMaterials(row)}
            >
              生成材料
            </Button>
          </Tooltip>
          <Popconfirm
            title={`把 ${row.department} 的 ${(row.trainees || []).length} 人写入培训台账（方式=转训）？`}
            onConfirm={() => handleWriteLedgers(row)}
            disabled={!row.trainees?.length}
          >
            <Button size="small" type="primary" ghost disabled={!row.trainees?.length || !row.training_date}>
              写台账
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  const warnings = batch?.level1_meta?.warnings || []
  // 已登记（转训日期 + 参训名单）的二级记录数：只有这些部门能生成材料
  const registeredCount = (batch?.records || []).filter(isRegistered).length

  // 计划模式：批次按条目索引（每条明细=一场培训）
  const batchByItem = useMemo(() => {
    const map: Record<string, FactoryBatchDetail> = {}
    for (const b of batches) {
      if (b.plan_item_id) map[b.plan_item_id] = b
    }
    return map
  }, [batches])

  // 从某条计划明细发起执行：预填培训内容/日期/年份
  const executeItem = (item: PlanItemLite) => {
    createForm.resetFields()
    setCreateItem(item)
    createForm.setFieldsValue({
      year: yearProp ?? dayjs().year(),
      subject: item.content_and_textbook || undefined,
      level1_date: item.confirm_date ? dayjs(item.confirm_date) : undefined,
      level1_all_departments: suggested.filter((d) => !!d),
      include_roles: [...ROLE_OPTIONS],
    })
    setCreateOpen(true)
  }

  // 条目表 = 计划明细的列 + 执行状态 + 行内操作（通知 / 执行·进入 / 删除）。
  // 执行页先要看的是哪场培训、谁讲、哪天、执行到哪，这些排前面；培训对象/课时/注意事项/备注
  // 只在宽屏（≥1600）显示——都摆出来 1440 宽要把「执行状态」挤到屏幕外
  const itemColumns: ColumnsType<PlanItemLite> = [
    { title: '月份', dataIndex: 'month', width: 64, render: (v: string | null) => v || '—' },
    { title: '培训内容', dataIndex: 'content_and_textbook', width: 184, ellipsis: true },
    { title: '培训师', dataIndex: 'position_and_count', width: 96, ellipsis: true },
    { title: '培训方式', dataIndex: 'training_method', width: 88 },
    { title: '考核方式', dataIndex: 'assessment_method', width: 88, ellipsis: true },
    { title: '培训地点', dataIndex: 'location', width: 96, ellipsis: true },
    { title: '实施日期', dataIndex: 'confirm_date', width: 96, render: (v: string | null) => v || '—' },
    {
      title: '执行状态',
      key: 'status',
      width: 170,
      render: (_: unknown, item: PlanItemLite) => {
        const b = batchByItem[item.id]
        if (!b) return <Tag>未执行</Tag>
        if (b.status === '已完成') return <Tag color="green">已完成</Tag>
        return <Tag color="blue">执行中 {b.level2_done ?? 0}/{b.level2_total ?? 0} 部门转训</Tag>
      },
    },
    { title: '培训对象', dataIndex: 'target_audience', width: 100, ellipsis: true, responsive: ['xxl'] },
    { title: '课时', dataIndex: 'duration_hours', width: 60, responsive: ['xxl'], render: (v: number | null) => v ?? '—' },
    { title: '注意事项', dataIndex: 'notes', width: 140, ellipsis: true, responsive: ['xxl'] },
    { title: '备注', dataIndex: 'remarks', width: 140, ellipsis: true, responsive: ['xxl'] },
    {
      title: '操作',
      key: 'actions',
      width: 170,
      fixed: 'right',
      render: (_: unknown, item: PlanItemLite) => {
        const b = batchByItem[item.id]
        return (
          <Space size="small">
            {onNotify && (
              <Button type="link" size="small" icon={<BellOutlined />} onClick={() => onNotify(item)}>
                通知
              </Button>
            )}
            {!b ? (
              <Button type="primary" size="small" onClick={() => executeItem(item)}>执行</Button>
            ) : (
              <Button size="small" onClick={() => { openDetail(b.id); setItemsView(false) }}>
                进入
              </Button>
            )}
            {onDelete && (
              <Popconfirm
                // 删除明细不动执行批次：已发起执行的先说清楚，删了之后批次不能再从这里进入
                title={b ? '这条明细已发起培训执行，删除后对应批次仍保留、但不能再从年度计划进入，确认删除？' : '确认删除？'}
                onOpenChange={(open) => setConfirmingId(open ? item.id : null)}
                onConfirm={() => onDelete(item)}
              >
                <Tooltip title="删除" open={confirmingId === item.id ? false : undefined}>
                  <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="删除" />
                </Tooltip>
              </Popconfirm>
            )}
          </Space>
        )
      },
    },
  ]

  return (
    <div className="p-4 space-y-4">
      {batch ? (
        // ─────────── 批次详情 ───────────
        <div className="space-y-4">
          <Space>
            <Button icon={<ArrowLeftOutlined />} onClick={() => { setBatch(null); setCreateItem(null); loadBatches(); if (planMode) setItemsView(true) }}>
              返回列表
            </Button>
            <Button icon={<ReloadOutlined />} onClick={handleRefreshRoster} loading={detailLoading}>
              刷新一级名单
            </Button>
            <Button icon={<UserAddOutlined />} onClick={() => {
              extrasForm.setFieldsValue({
                extras: (batch.level1_extras || []).map((e) => e.employee_number),
              })
              setExtrasOpen(true)
            }}>手动补人</Button>
            <Button onClick={loadCoverage} loading={coverageLoading}>覆盖核查</Button>
          </Space>

          <Card size="small">
            <Descriptions
              column={4}
              size="small"
              items={[
                { key: 'y', label: '年度', children: batch.year },
                { key: 's', label: '培训主题', children: batch.subject },
                { key: 'd', label: '发起部门', children: batch.initiator_department },
                {
                  key: 'l1',
                  label: '一级培训日期',
                  children: batch.level1_date || '—',
                },
                {
                  key: 'st',
                  label: '状态',
                  children:
                    batch.status === '已完成'
                      ? <Tag color="green">已完成</Tag>
                      : <Tag color="blue">进行中</Tag>,
                },
                { key: 'c1', label: '一级人数', children: (batch.level1_roster || []).length },
                {
                  key: 'c2',
                  label: '二级进度',
                  children: `${(batch.records || []).filter((r) => r.status === '已完成').length}/${(batch.records || []).length} 部门`,
                },
                {
                  key: 'all',
                  label: '全员参加一级的部门',
                  children: (batch.level1_all_departments || []).join('、') || '—',
                },
              ]}
            />
          </Card>

          <Tabs
            items={[
              {
                key: 'level1',
                label: `一级培训名单（${(batch.level1_roster || []).length}）`,
                children: (
                  <div className="space-y-3">
                    {warnings.length > 0 && (
                      <Alert
                        type="warning"
                        showIcon
                        title={`名单合成有 ${warnings.length} 条提示（角色未匹配/同名歧义等，请人工确认）`}
                        description={
                          <ul className="list-disc pl-5 max-h-40 overflow-auto text-sm">
                            {warnings.map((w, i) => <li key={i}>{w}</li>)}
                          </ul>
                        }
                        closable
                      />
                    )}
                    <Table
                      size="small"
                      rowKey="employee_number"
                      columns={level1Columns}
                      dataSource={batch.level1_roster || []}
                      pagination={{ pageSize: PAGE_SIZE, showSizeChanger: false }}
                    />
                  </div>
                ),
              },
              {
                key: 'level2',
                label: `二级转训登记（${(batch.records || []).length}）`,
                children: (
                  <div className="space-y-3">
                    <Alert
                      type="info"
                      showIcon
                      title="二级培训：各部门一级培训师回部门转训。「登记」里填转训日期、勾选参训人员（已自动排除参加一级的人，确保一人只参加一次）后，可生成该部门的材料（培训通知 + 签到表 + 效果评估表）；培训完成后写台账。"
                    />
                    <div className="flex justify-end">
                      <Button
                        icon={<FileZipOutlined />}
                        loading={materialsBusy}
                        onClick={handleExportBatchMaterials}
                      >
                        打包全部材料（{registeredCount}/{(batch.records || []).length} 已登记）
                      </Button>
                    </div>
                    <Table
                      size="small"
                      rowKey="id"
                      columns={recordColumns}
                      dataSource={batch.records || []}
                      pagination={false}
                    />
                  </div>
                ),
              },
              {
                key: 'coverage',
                label: '覆盖核查',
                children: (
                  <div className="space-y-3">
                    <Button type="primary" onClick={loadCoverage} loading={coverageLoading}>
                      立即核查
                    </Button>
                    {coverage && (
                      <>
                        <Row gutter={16}>
                          <Col span={6}><Card size="small"><Statistic title="全厂在职" value={coverage.total_active} suffix="人" /></Card></Col>
                          <Col span={6}><Card size="small"><Statistic title="已覆盖（一级∪二级）" value={coverage.covered_count} suffix="人" /></Card></Col>
                          <Col span={6}>
                            <Card size="small">
                              <Statistic
                                title="未覆盖"
                                value={coverage.uncovered.length}
                                suffix="人"
                                valueStyle={{ color: coverage.uncovered.length ? '#cf1322' : '#3f8600' }}
                              />
                            </Card>
                          </Col>
                        </Row>
                        <Table
                          size="small"
                          rowKey="employee_number"
                          columns={[
                            { title: '部门', dataIndex: 'department', width: 180 },
                            { title: '姓名', dataIndex: 'name', width: 120 },
                            { title: '工号', dataIndex: 'employee_number', width: 110 },
                          ]}
                          dataSource={coverage.uncovered}
                          pagination={{ pageSize: PAGE_SIZE, showSizeChanger: false }}
                          locale={{ emptyText: '全员覆盖，无漏训人员 🎉' }}
                        />
                      </>
                    )}
                  </div>
                ),
              },
            ]}
          />
        </div>
      ) : planMode ? (
        // ─────────── 计划模式：培训执行 = 计划明细条目 ───────────
        <Card
          title={undefined}
          extra={
            <span className="text-gray-400 text-sm">
              一条明细 = 一场培训：「执行」发起培训执行批次，「通知」去培训通知页生成材料
            </span>
          }
        >
          <Table
            size="small"
            rowKey="id"
            loading={loading}
            columns={itemColumns}
            dataSource={planItems}
            pagination={false}
            // 窄屏九列的宽度之和：再窄才出横向滚动，操作列始终固定在右侧
            scroll={{ x: 1038 }}
            locale={{ emptyText: '厂级计划还没有明细，点右上角「新建计划」添加，或返回计划列表上传 Excel' }}
          />
        </Card>
      ) : (
        // ─────────── 批次列表（独立模式） ───────────
        <Card
          title={embedded ? undefined : "厂级培训（一级集中 + 部门二级转训）"}
          extra={
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              新建批次
            </Button>
          }
        >
          <Table
            size="small"
            rowKey="id"
            loading={loading}
            columns={batchColumns}
            dataSource={batches}
            pagination={false}
            locale={{ emptyText: '还没有厂级培训批次，点右上角「新建批次」开始' }}
          />
        </Card>
      )}

      {/* 新建批次弹窗（计划模式由条目行「执行」触发，预填培训内容/日期） */}
      <Modal
        title={createItem ? `发起执行：${createItem.content_and_textbook || '厂级培训'}` : '新建厂级培训批次'}
        open={createOpen}
        onOk={handleCreate}
        confirmLoading={creating}
        destroyOnHidden
        width={640}
        okText={createItem ? '发起执行' : '创建'}
        onCancel={() => { setCreateOpen(false); setCreateItem(null) }}
      >
        <Form form={createForm} layout="vertical" className="mt-2">
          <Row gutter={12}>
            <Col span={8}>
              <Form.Item name="year" label="年度" rules={[{ required: true, message: '请填写年度' }]}>
                <InputNumber min={2000} max={2100} className="w-full" />
              </Form.Item>
            </Col>
            <Col span={16}>
              <Form.Item name="level1_date" label="一级培训日期">
                <DatePicker className="w-full" />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item
            name="subject"
            label="培训主题"
            rules={[{ required: true, message: '请填写培训主题' }]}
          >
            <Input placeholder="如：2026年度安全生产培训" maxLength={256} />
          </Form.Item>
          <Form.Item
            name="initiator_department"
            label="发起（主办）部门"
            rules={[{ required: true, message: '请选择发起部门' }]}
          >
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="发起部门全员自动参加一级培训"
              options={departments.map((d) => ({ label: d, value: d }))}
              onChange={handleInitiatorChange}
            />
          </Form.Item>
          <Form.Item
            name="include_roles"
            label="一级名单带出的角色"
          >
            <Checkbox.Group options={ROLE_OPTIONS.map((r) => ({ label: r, value: r }))} />
          </Form.Item>
          <Form.Item
            name="level1_all_departments"
            label="全员参加一级培训的部门（其余部门走二级转训）"
            tooltip="已预勾「无在职一级培训师」的部门（无法开展二级转训），可手动调整"
          >
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              placeholder="选择全员集中参加一级培训的部门"
              options={departments.map((d) => ({
                label: suggested.includes(d) ? `${d}（建议）` : d,
                value: d,
              }))}
            />
          </Form.Item>
          <Form.Item name="remark" label="备注">
            <Input.TextArea rows={2} maxLength={512} />
          </Form.Item>
          <Alert
            type="info"
            showIcon
            message="创建后系统立即合成一级名单快照：发起部门与勾选部门全员 + 全部一级培训师/部门负责人/安全员，按工号去重；其余有培训师的部门自动生成二级转训任务。"
          />
        </Form>
      </Modal>

      {/* 手动补人弹窗 */}
      <Modal
        title="手动补充一级名单"
        open={extrasOpen}
        onOk={handleSaveExtras}
        onCancel={() => setExtrasOpen(false)}
        width={560}
        okText="保存"
      >
        <Form form={extrasForm} layout="vertical">
          <Form.Item
            name="extras"
            label="补充人员（在勾选/角色规则之外需要参加一级培训的人）"
            extra="刷新名单后手动补充会保留"
          >
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              placeholder="按姓名或工号搜索"
              options={rosterOptions.map((o) => ({
                label: `${o.name} - ${o.department} (${o.employee_number})`,
                value: o.employee_number,
              }))}
            />
          </Form.Item>
        </Form>
      </Modal>

      {/* 登记二级转训弹窗：附件解析结果 + 从培训人员名单直接勾选 */}
      <Modal
        title={recordEdit ? `登记二级转训：${recordEdit.department}` : ''}
        open={!!recordEdit}
        onOk={handleSaveRecord}
        onCancel={() => setRecordEdit(null)}
        width={520}
        okText="保存"
      >
        <Form form={recordForm} layout="vertical" className="mt-2">
          <Form.Item
            name="trainer_employee_number"
            label="转训人（须已参加一级培训）"
            extra="默认为该部门一级培训师；名单里的人按工号搜索"
          >
            <Select
              showSearch
              allowClear
              optionFilterProp="label"
              placeholder="选择转训人"
              options={(batch?.level1_roster || []).map((r: FactoryLevel1RosterRow) => ({
                label: `${r.name} - ${r.department} (${r.employee_number})`,
                value: r.employee_number,
              }))}
            />
          </Form.Item>
          <Form.Item name="training_date" label="二级转训日期">
            <DatePicker className="w-full" />
          </Form.Item>
          <Form.Item name="status" label="状态">
            <Select
              options={[
                { label: '待转训', value: '待转训' },
                { label: '已完成', value: '已完成' },
              ]}
            />
          </Form.Item>
          <Form.Item
            name="trainees"
            label="二级参训人员（来自培训人员名单）"
            extra="仅列该部门在册在职人员，已自动排除参加一级培训的人，可再手动增删；保存后即可生成该部门的培训材料"
          >
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              placeholder="勾选参加二级转训的人员"
              popupRender={(menu) => (
                <>
                  <div
                    className="px-2 py-1 flex gap-3 border-b border-gray-100"
                    onMouseDown={(e) => e.preventDefault()}
                  >
                    <Button
                      type="link"
                      size="small"
                      onClick={() => recordForm.setFieldsValue({ trainees: recordRoster.map((o) => o.employee_number) })}
                    >
                      全选本部门
                    </Button>
                    <Button
                      type="link"
                      size="small"
                      onClick={() => recordForm.setFieldsValue({ trainees: [] })}
                    >
                      清空
                    </Button>
                    <span className="text-gray-400 text-xs leading-6">
                      共 {recordRoster.length} 人（已排除一级名单）
                    </span>
                  </div>
                  {menu}
                </>
              )}
              options={(() => {
                const opts = recordRoster.map((o) => ({
                  label: `${o.name} (${o.employee_number})`,
                  value: o.employee_number,
                }))
                // 附件解析带来的跨部门人员不在部门名单里，补进选项保证回显
                for (const t of recordEdit?.trainees || []) {
                  if (!opts.some((o) => o.value === t.employee_number)) {
                    opts.push({ label: `${t.name} (${t.employee_number})`, value: t.employee_number })
                  }
                }
                return opts
              })()}
            />
          </Form.Item>
        </Form>
      </Modal>

      {materialsTarget && (
        <SopMaterialsModal
          key={materialsSeq}
          open={materialsOpen}
          base={materialsTarget.base}
          initialStats={materialsTarget.initial}
          onClose={() => setMaterialsOpen(false)}
          onExport={(stats) => { void handleExportRecordMaterials(materialsTarget.record, stats) }}
          loading={materialsBusy}
        />
      )}

    </div>
  )
}
