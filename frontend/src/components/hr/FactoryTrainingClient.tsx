'use client'

/**
 * 厂级培训（两级）：一级集中培训批次 + 各部门二级转训登记。
 *
 * 一级名单 = 发起部门全员 + 勾选「全员参加一级」的部门全员 + 一级培训师/部门负责人/安全员，
 * 按工号去重（一人身兼数职只算一次）；勾选部门默认预勾「没有角色人参加一级」的建议值，可改。
 * 授课人（年度计划「培训师」列里的名单员工）不是学员：不出现在一级、二级签到表上。
 * 二级转训 = 其余部门由参加一级培训的角色人回部门转训（默认就是该部门的二级培训师），
 * 「登记」弹窗直接从培训人员名单勾选参训人员（自动排除一级人员与授课人）
 * → 生成材料（培训通知 + 签到表 + 效果评估表）→ 一键写台账；
 * 一级培训同样一键生成一整套材料（培训通知 + 签到表 + 效果评估表，外加按考核方式出的
 * 问答实操记录表或试卷 + 参考答案）；一级名单里这场培训不需要的人可以「移出」，刷新名单也不会回来；
 * 覆盖核查点名漏训的人（已移出的单列、不算漏训）；转训任务按部门汇总，飞书通知各部门培训管理员。
 */
import { useCallback, useEffect, useMemo, useState, type Key } from 'react'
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
  BookOutlined,
  DeleteOutlined,
  EditOutlined,
  FileZipOutlined,
  NotificationOutlined,
  PlusOutlined,
  ReloadOutlined,
  UndoOutlined,
  UserAddOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import {
  createFactoryBatch,
  createFactoryDeptRecord,
  deleteFactoryBatch,
  exportFactoryBatchMaterials,
  exportFactoryLevel1Materials,
  exportFactoryRecordMaterials,
  fetchAllTrainingRoster,
  fetchFactoryBatch,
  fetchFactoryBatchCoverage,
  fetchFactoryBatches,
  fetchFactoryCascadeNotifyPreview,
  fetchFactoryClassificationOptions,
  fetchFactoryClassificationPersonnel,
  fetchFactoryLevel1Suggestions,
  refreshFactoryBatchRoster,
  sendFactoryCascadeNotify,
  setFactoryBatchExclusions,
  setFactoryBatchExtras,
  updateFactoryDeptRecord,
  writeFactoryLevel1Ledgers,
  writeFactoryRecordLedgers,
} from '@/actions/hr'
import ClassificationPeoplePicker, {
  type ClassificationPeopleValue,
} from '@/components/hr/ClassificationPeoplePicker'
import SopMaterialsModal, { randomStats } from '@/components/hr/sop-training/SopMaterialsModal'
import FactoryLevel1AssessmentSection, { assessmentDocs } from '@/components/hr/FactoryLevel1AssessmentSection'
import FactoryLevel2AssessmentSection from '@/components/hr/FactoryLevel2AssessmentSection'
import { downloadBase64File, isOnDuty } from '@/lib/hr'
import type { SopEvaluationStats, SopMaterialsPreview } from '@/types/hr'
import type {
  FactoryBatchDetail,
  FactoryCascadeDepartment,
  FactoryCascadePreview,
  FactoryCascadeSendResult,
  FactoryCoverageResult,
  FactoryDeptRecord,
  FactoryLevel1Exclusion,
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

// 生成材料的评估表统计弹窗：一级是整套一份，二级按部门；点按钮时定下基数与默认值，换 key 重挂载
type MaterialsTarget =
  | { level: 1; base: SopMaterialsPreview; initial: SopEvaluationStats | null }
  | { level: 2; record: FactoryDeptRecord; base: SopMaterialsPreview; initial: SopEvaluationStats | null }

// 「通知培训管理员转训」弹窗：先看确认清单，发完展示结果
interface CascadeNotifyState {
  preview: FactoryCascadePreview
  result: FactoryCascadeSendResult | null
  sending: boolean
}

// 二级培训师下拉的选项：一级名单里的学员 + 授课人——都和一级培训打过交道，可以回部门转训
const trainerSelectOptions = (batch: FactoryBatchDetail) => {
  const options: { employee_number: string; name: string; department: string; role: string }[] = []
  const push = (o: (typeof options)[number]) => {
    if (o.employee_number && !options.some((x) => x.employee_number === o.employee_number)) options.push(o)
  }
  for (const r of batch.level1_roster || []) {
    push({ employee_number: r.employee_number, name: r.name, department: r.department, role: r.roles?.[0] || '' })
  }
  for (const l of batch.lecturers || []) {
    push({ employee_number: l.employee_number, name: l.name, department: '', role: '授课人' })
  }
  return options
}

// 不能当二级学员带出的人：一级名单 + 授课人（一人只当一次学员，讲课的人根本不当学员）
const notTraineeNumbers = (batch: FactoryBatchDetail) =>
  new Set([
    ...(batch.level1_roster || []).map((r) => r.employee_number),
    ...(batch.lecturers || []).map((l) => l.employee_number),
  ])

/**
 * @param year 嵌入年度计划厂级板块时传入：批次列表按该年过滤、新建默认该年
 * @param embedded 嵌入模式（去掉独立页的说明，配合外层页签使用）
 * @param planItems 计划明细驱动的嵌入模式：培训执行页直接列计划明细条目，
 *                  每条「执行」发起一个批次（一条明细=一场培训），不再单独新建批次
 * @param planId 年度计划 ID（计划模式才有）：「通知培训管理员转训」按它汇总这份计划的待转训内容
 * @param onNotify  行内「通知」：跳培训通知页生成材料（计划模式才有）
 * @param onEdit    行内「编辑」：编辑该条计划明细（计划模式才有）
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

export default function FactoryTrainingClient({ year: yearProp, embedded = false, planItems, planId, onNotify, onEdit, onDelete }: {
  year?: number
  embedded?: boolean
  planItems?: PlanItemLite[]
  planId?: string
  onNotify?: (item: PlanItemLite) => void
  onEdit?: (item: PlanItemLite) => void
  onDelete?: (item: PlanItemLite) => void | Promise<void>
} = {}) {
  const { message, modal } = App.useApp()
  const planMode = !!(embedded && planItems)

  // ─── 列表态 ───
  const [batches, setBatches] = useState<FactoryBatchDetail[]>([])
  const [loading, setLoading] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [createForm] = Form.useForm()
  // 发起部门 / 全员参加一级的部门的下拉选项：培训人员名单上的体现部门
  // （一级名单按体现部门取人，不取部门表——名单里没有的部门名选了带不出人）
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
  // 生成材料中（一级整套 / 单个二级部门 / 整批打包共用，防止重复点击重复下载）
  const [materialsBusy, setMaterialsBusy] = useState(false)
  const [level1LedgerWriting, setLevel1LedgerWriting] = useState(false)
  // 点「生成材料」先弹评估表统计：点按钮时定下基数与默认值，换 key 重挂载
  const [materialsOpen, setMaterialsOpen] = useState(false)
  const [materialsTarget, setMaterialsTarget] = useState<MaterialsTarget | null>(null)
  const [materialsSeq, setMaterialsSeq] = useState(0)
  // 「通知培训管理员转训」弹窗（null=关着）
  const [cascadeNotify, setCascadeNotify] = useState<CascadeNotifyState | null>(null)
  const [notifyLoading, setNotifyLoading] = useState(false)
  // 行内删除确认框正打开的那条明细：确认框打开时收起图标上的悬停提示
  // （两者都朝上弹，鼠标停在图标上时会叠在一起、盖住「取消」）
  const [confirmingId, setConfirmingId] = useState<string | null>(null)
  // 登记弹窗：该部门在培训名单里的在职人员（已排除一级名单成员），供直接勾选
  const [recordRoster, setRecordRoster] = useState<RosterPersonOption[]>([])
  // 登记弹窗的「按分类拉人」（分批次转训）：选员工分类 → 带出人员 → 并入参训名单
  const [pickerValue, setPickerValue] = useState<ClassificationPeopleValue>({
    classifications: [], personnel: [],
  })
  // 「加一场」（同部门分批次转训）小弹窗：选部门 + 填场次名
  const [sessionOpen, setSessionOpen] = useState(false)
  const [sessionForm] = Form.useForm()
  const [sessionCreating, setSessionCreating] = useState(false)
  // 一级名单里勾选要移出的人；「已移出」列表展开着没有
  const [rosterChecked, setRosterChecked] = useState<Key[]>([])
  const [excluding, setExcluding] = useState(false)
  const [showExcluded, setShowExcluded] = useState(false)
  // 详情页当前页签：详情头的「覆盖核查」查完要切到核查页签，否则数据在后台查好了页面上什么也看不到
  const [activeTab, setActiveTab] = useState('level1')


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
    fetchFactoryLevel1Suggestions()
      .then((res) => {
        setDepartments(res.departments || [])
        setSuggested(res.suggested_departments || [])
      })
      .catch(() => { /* 部门清单/建议加载失败不阻塞 */ })
  }, [loadBatches])

  // 手动补人下拉用全厂在职名单
  useEffect(() => {
    if (!extrasOpen) return
    fetchAllTrainingRoster({})
      .then((res) => {
        const options = (res.data || [])
          .filter((e: any) => e.status === '在职' && isOnDuty(e.work_status) && e.employee_number)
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
    setActiveTab('level1')
    loadDetail(batchId)
  }

  // ─── 创建批次 ───

  const openCreate = () => {
    createForm.resetFields()
    createForm.setFieldsValue({
      year: yearProp ?? dayjs().year(),
      initiator_department: undefined,
      trainer_text: undefined,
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
        // 没填过这一项（undefined）就不传，后端回落到年度计划明细的「培训师」列；
        // 主动清空（空串）= 这场没有名单内的授课人
        ...(values.trainer_text !== undefined ? { trainer_text: values.trainer_text } : {}),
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

  // ─── 一级名单：手动移出 / 恢复 ───
  // 移出的人都记进移出名单（规则带进来的、手动补的都一样）：刷新名单按规则重算，记下来才不会回来；
  // 手动补的人由后端标成「原本是手动补的」，恢复时自动补回手动补充

  const handleExclude = async (targets: FactoryLevel1RosterRow[]) => {
    if (!batch || targets.length === 0) return
    setExcluding(true)
    try {
      const current = batch.level1_exclusions || []
      const known = new Set(current.map((x) => x.employee_number))
      const res = await setFactoryBatchExclusions(batch.id, [
        ...current,
        ...targets.filter((row) => !known.has(row.employee_number)),
      ])
      setBatch(res.batch)
      setRosterChecked([])
      message.success(`已移出 ${targets.length} 人：不在一级名单和一级材料里，需要时在「已移出」里恢复`)
      if (res.warnings.length) message.warning(`名单重算有 ${res.warnings.length} 条提示，见名单区`)
      loadBatches()
    } catch (err: unknown) {
      message.error(err instanceof Error ? err.message : '移出失败')
    } finally {
      setExcluding(false)
    }
  }

  // 恢复 = 从移出名单里去掉：规则名单里还有他的话，重算后回到一级名单
  const handleRestore = async (targets: FactoryLevel1Exclusion[]) => {
    if (!batch || targets.length === 0) return
    setExcluding(true)
    try {
      const numbers = new Set(targets.map((x) => x.employee_number))
      const res = await setFactoryBatchExclusions(
        batch.id,
        (batch.level1_exclusions || []).filter((x) => !numbers.has(x.employee_number)),
      )
      setBatch(res.batch)
      message.success(`已恢复 ${targets.length} 人`)
      if (res.warnings.length) message.warning(`名单重算有 ${res.warnings.length} 条提示，见名单区`)
      loadBatches()
    } catch (err: unknown) {
      message.error(err instanceof Error ? err.message : '恢复失败')
    } finally {
      setExcluding(false)
    }
  }

  const handleSaveRecord = async () => {
    if (!recordEdit || !batch) return
    try {
      const values = await recordForm.validateFields()
      // 参训人员姓名映射：部门名单 + 已登记人员 + 按分类拉的人（可能跨部门）
      const numberToName = new Map<string, string>()
      for (const t of recordEdit.trainees || []) numberToName.set(t.employee_number, t.name)
      for (const o of recordRoster) numberToName.set(o.employee_number, o.name)
      for (const p of pickerValue.personnel) numberToName.set(p.employee_number, p.name)
      const trainees = ((values.trainees as string[]) || []).map((n) => ({
        employee_number: n,
        name: numberToName.get(n) || n,
      }))
      // 二级培训师：默认是本部门参加一级培训的角色人，这里按勾选保存
      const trainerOptions = trainerSelectOptions(batch)
      const trainers = ((values.trainers as string[]) || []).map((number) => {
        const option = trainerOptions.find((o) => o.employee_number === number)
        return { employee_number: number, name: option?.name ?? number, role: option?.role ?? '' }
      })
      const res = await updateFactoryDeptRecord(batch.id, recordEdit.id, {
        trainers,
        training_date: values.training_date ? values.training_date.format('YYYY-MM-DD') : null,
        status: values.status,
        trainees,
        session_name: (values.session_name || '').trim() || '',
      })
      message.success(
        res.traineesDropped ? `已更新（${res.traineesDropped} 人因已参加一级/是授课人/重复被剔除）` : '二级转训登记已保存',
      )
      setRecordEdit(null)
      await loadDetail(batch.id)
      loadBatches()
    } catch (err: any) {
      if (err?.errorFields) return
      message.error(err.message || '更新失败')
    }
  }

  // ─── 同部门多场（分批次转训）───

  // 「加一场」：选部门 + 填场次名；部门选项 = 这一批已有二级记录的部门（走二级的部门至少有一条记录）
  const openSessionCreate = () => {
    if (!batch) return
    sessionForm.resetFields()
    setSessionOpen(true)
  }

  const handleCreateSession = async () => {
    if (!batch) return
    let values: { department?: string; session_name?: string }
    try {
      values = await sessionForm.validateFields()
    } catch {
      return
    }
    setSessionCreating(true)
    try {
      // 返回的是整份批次详情（带全量 records），直接更新，列表立刻能看到新场次
      const detail = await createFactoryDeptRecord(batch.id, {
        department: values.department as string,
        session_name: (values.session_name || '').trim() || null,
      })
      setBatch(detail)
      setSessionOpen(false)
      message.success(`已给「${values.department}」加一场，记得在行内「登记」里填日期和名单`)
      loadBatches()
    } catch (err: unknown) {
      message.error(err instanceof Error ? err.message : '加一场失败')
    } finally {
      setSessionCreating(false)
    }
  }

  // 「按分类拉人 → 并入名单」：把所选分类的人员按工号并入参训名单（已有的不重复加）
  const mergePickerIntoTrainees = () => {
    const current: string[] = recordForm.getFieldValue('trainees') || []
    const set = new Set(current)
    let added = 0
    for (const p of pickerValue.personnel) {
      if (!set.has(p.employee_number)) {
        current.push(p.employee_number)
        added += 1
      }
    }
    recordForm.setFieldsValue({ trainees: current })
    message.success(added ? `已并入 ${added} 人（其余已在名单里）` : '所选人员都已在名单里')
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

  // 一级名单写台账：批次级动作，按一级名单（含手动补充、不含授课人）一人一条，查重跳过
  const handleWriteLevel1Ledgers = async () => {
    if (!batch) return
    setLevel1LedgerWriting(true)
    try {
      const res = await writeFactoryLevel1Ledgers(batch.id)
      message.success(res.message)
      await loadDetail(batch.id)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '一级写台账失败')
    } finally {
      setLevel1LedgerWriting(false)
    }
  }

  // ─── 培训材料（培训通知 + 签到表 + 效果评估表）：二级按部门，一级整套一份 ───

  // 点「生成材料」先弹评估表统计：名单人员默认全部实到（优秀/合格按比例预填），可改、可清空
  const openMaterials = (target: { level: 2; record: FactoryDeptRecord } | { level: 1 }) => {
    if (!batch) return
    // 请假的人（员工状态非在岗）不在名单里（评估表「缺席原因」栏由服务端按名单另行统计），应到基数就是参训人数
    const base: SopMaterialsPreview =
      target.level === 2
        ? { expected_count: (target.record.trainees || []).length, sick_leave: 0, maternity_leave: 0, personal_leave: 0 }
        : { expected_count: (batch.level1_roster || []).length, sick_leave: 0, maternity_leave: 0, personal_leave: 0 }
    setMaterialsTarget(
      target.level === 2
        ? { level: 2, record: target.record, base, initial: base.expected_count > 0 ? randomStats(base) : null }
        : { level: 1, base, initial: base.expected_count > 0 ? randomStats(base) : null },
    )
    setMaterialsOpen(true)
    setMaterialsSeq((n) => n + 1)
  }

  // stats=null 是弹窗里点了「清空」：评估表统计区留空
  const handleExportMaterials = async (target: MaterialsTarget, stats: SopEvaluationStats | null) => {
    if (!batch) return
    setMaterialsBusy(true)
    try {
      if (target.level === 2) {
        const r = await exportFactoryRecordMaterials(batch.id, target.record.id, stats)
        downloadBase64File(r.base64, r.filename)
        // 考核材料按考核方式出，题目这个部门自己选过用自己那套、没选过用一级那套
        const record = batch.records?.find((x) => x.id === target.record.id) ?? target.record
        const questions = record.assessment_questions ?? batch.assessment_questions
        const docs = assessmentDocs(batch.assessment_method, questions.length)
        const label = target.record.session_name ? `${target.record.department}（${target.record.session_name}）` : target.record.department
        message.success(`已生成「${label}」的二级转训材料（通知 + 签到表 + 评估表${docs.length > 0 ? ` + ${docs.join(' + ')}` : ''}）`)
      } else {
        const r = await exportFactoryLevel1Materials(batch.id, stats)
        downloadBase64File(r.base64, r.filename)
        // 考核材料按考核方式出：问答出问答实操记录表，笔试出试卷 + 参考答案
        const docs = assessmentDocs(batch.assessment_method, batch.assessment_questions.length)
        message.success(`已生成一级培训材料（通知 + 签到表 + 评估表${docs.length > 0 ? ` + ${docs.join(' + ')}` : ''}）`)
      }
      setMaterialsOpen(false)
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
            将为 <b>{registered.length}</b> 场已登记的二级转训各生成一套材料（培训通知 + 培训签到表 +
            培训效果评估表
            {['问答', '笔试'].includes(batch.assessment_method || '')
              ? `，另出${batch.assessment_method === '问答' ? '问答实操记录表' : '试卷和参考答案'}——没自己选题的场次用一级那套`
              : ''}），按部门分文件夹打包成一个 zip（同部门多场再按场次分文件夹）。
          </div>
          <div>
            效果评估表按默认口径预填：名单人员全部实到、全部参加考核，优秀/合格按比例填写；
            要调整（有人请假等），用该行内的「生成材料」。
          </div>
          {skipped.length > 0 && (
            <div style={{ color: 'var(--color-warning)' }}>
              未登记（没填转训日期或没勾参训名单）的 {skipped.length} 场会跳过：
              {[...new Set(skipped.map((r) => (r.session_name ? `${r.department}（${r.session_name}）` : r.department)))].join('、')}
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
          message.success(`已生成 ${registered.length} 场的二级转训材料`)
        } catch (err) {
          message.error(err instanceof Error ? err.message : '打包材料失败')
        } finally {
          setMaterialsBusy(false)
        }
      },
    })
  }

  // ─── 通知培训管理员转训：按部门汇总待转训内容，飞书发给各部门培训管理员 ───

  // 先取确认清单：哪些部门、哪些培训管理员能收到、哪些收不到，看清楚再发
  const openCascadeNotify = async () => {
    if (!planId) return
    setNotifyLoading(true)
    try {
      const preview = await fetchFactoryCascadeNotifyPreview(planId)
      if (preview.departments.length === 0) {
        message.warning('这份计划下没有待转训的培训内容：先在明细行点「执行」发起培训')
        return
      }
      setCascadeNotify({ preview, result: null, sending: false })
    } catch (err) {
      message.error(err instanceof Error ? err.message : '获取转训通知清单失败')
    } finally {
      setNotifyLoading(false)
    }
  }

  const handleSendCascadeNotify = async () => {
    if (!planId || !cascadeNotify) return
    setCascadeNotify({ ...cascadeNotify, sending: true })
    try {
      const result = await sendFactoryCascadeNotify(planId)
      setCascadeNotify((prev) => (prev ? { ...prev, result, sending: false } : prev))
    } catch (err) {
      setCascadeNotify((prev) => (prev ? { ...prev, sending: false } : prev))
      message.error(err instanceof Error ? err.message : '发送转训通知失败')
    }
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

  const level1Columns: ColumnsType<FactoryLevel1RosterRow> = [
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
    {
      title: '操作',
      key: 'actions',
      width: 80,
      // 角色人（一级培训师/负责人/安全员）移出后不再是所在部门的二级培训师，确认框里说清楚
      render: (_: unknown, row) => {
        const roles = (row.roles || []).filter((r) => r !== '手动补充')
        return (
          <Popconfirm
            title={
              roles.length > 0
                ? `${row.name} 是${roles.join('/')}：移出后不再当所在部门的二级培训师，那个部门要在二级转训登记里另选。确定移出？`
                : `把 ${row.name} 移出一级培训名单？移出后不在一级名单和一级材料里，刷新名单也不会回来。`
            }
            okText="移出"
            okButtonProps={{ danger: true }}
            onConfirm={() => { void handleExclude([row]) }}
          >
            <Button type="link" size="small" danger disabled={excluding}>移出</Button>
          </Popconfirm>
        )
      },
    },
  ]

  // 已移出的人：不在一级名单里，覆盖核查里单列、不算漏训
  const excludedColumns: ColumnsType<FactoryLevel1Exclusion> = [
    { title: '部门', dataIndex: 'department', width: 180, render: (v: string) => v || '—' },
    { title: '姓名', dataIndex: 'name', width: 120 },
    { title: '工号', dataIndex: 'employee_number', width: 110 },
    {
      title: '参训身份',
      dataIndex: 'roles',
      // 原本是手动补进来的人：恢复时会补回手动补充，不是靠规则带回来
      render: (roles: string[], row) =>
        row.was_extra ? (
          <Tag color="orange">手动补充</Tag>
        ) : roles && roles.length > 0 ? (
          <Space size={4} wrap>
            {roles.map((r) => <Tag key={r} color="blue">{r}</Tag>)}
          </Space>
        ) : '—',
    },
    { title: '原本进入名单的缘由', dataIndex: 'reasons', render: (v: string[]) => (v || []).join('；') || '—' },
    {
      title: '操作',
      key: 'actions',
      width: 80,
      render: (_: unknown, row) => (
        <Button type="link" size="small" icon={<UndoOutlined />} disabled={excluding} onClick={() => { void handleRestore([row]) }}>
          恢复
        </Button>
      ),
    },
  ]

  const recordColumns = [
    { title: '部门', dataIndex: 'department', width: 170 },
    {
      title: '场次',
      dataIndex: 'session_name',
      width: 100,
      // 同部门多场（分批次转训）时的标识；默认场次显示 —
      render: (v: string | null) => v || '—',
    },
    {
      title: '二级培训师',
      key: 'trainer',
      width: 160,
      // 默认=该部门参加一级培训的角色人，可能多位
      render: (_: unknown, row: FactoryDeptRecord) =>
        (row.trainers || []).length ? (
          <span>{row.trainers.map((t) => t.name).join('、')}</span>
        ) : (
          <Tag color="volcano">还没定</Tag>
        ),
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
            setPickerValue({ classifications: [], personnel: [] })
            recordForm.setFieldsValue({
              trainers: (row.trainers || []).map((t) => t.employee_number),
              training_date: row.training_date ? dayjs(row.training_date) : null,
              status: row.status,
              trainees: (row.trainees || []).map((t) => t.employee_number),
              session_name: row.session_name || '',
            })
            // 从培训人员名单取该部门在职人员，排除已参加一级培训的和授课人
            const notTrainees = batch ? notTraineeNumbers(batch) : new Set<string>()
            fetchAllTrainingRoster({ department: row.department })
              .then((res) => {
                setRecordRoster((res.data || [])
                  .filter((e: any) => e.status === '在职' && isOnDuty(e.work_status) && e.employee_number && !notTrainees.has(e.employee_number))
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
              onClick={() => openMaterials({ level: 2, record: row })}
            >
              生成材料
            </Button>
          </Tooltip>
          <Popconfirm
            title={`把 ${row.department} 的 ${(row.trainees || []).length} 人写入培训台账？`}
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

  // 从某条计划明细发起执行：预填培训内容/日期/年份，培训师从计划的「培训师」列带出
  const executeItem = (item: PlanItemLite) => {
    createForm.resetFields()
    setCreateItem(item)
    createForm.setFieldsValue({
      year: yearProp ?? dayjs().year(),
      subject: item.content_and_textbook || undefined,
      trainer_text: item.position_and_count || undefined,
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
      // 通知/编辑/执行·进入/删除四个按钮一行实际约 248px，列宽 200 时删除图标被裁出固定列
      // 整个看不见（用户以为没有删除按钮，2026-12-14）。
      width: 264,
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
            {onEdit && (
              <Button type="link" size="small" icon={<EditOutlined />} onClick={() => onEdit(item)}>
                编辑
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
            <Button
              onClick={() => {
                setActiveTab('coverage')
                void loadCoverage()
              }}
              loading={coverageLoading}
            >
              覆盖核查
            </Button>
          </Space>

          <Card size="small">
            <Descriptions
              column={4}
              size="small"
              items={[
                { key: 'y', label: '年度', children: batch.year },
                { key: 's', label: '培训主题', children: batch.subject },
                { key: 't', label: '培训师（授课人）', children: batch.trainer_text || '—' },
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
                {
                  key: 'am',
                  label: '考核方式',
                  // 批次上改过用改的，没改过取年度计划明细；改了会在「生成一级材料」里出对应的考核材料
                  children: batch.assessment_method
                    ? `${batch.assessment_method}（${batch.assessment_method_source === 'batch' ? '这场改过' : '取自年度计划'}）`
                    : batch.assessment_method_override === ''
                      ? '不出考核材料（这场改过）'
                      : '年度计划没填',
                },
                {
                  key: 'aq',
                  label: '考核题目',
                  children:
                    batch.assessment_questions.length > 0
                      ? `${batch.assessment_questions.length} 题 · 满分 ${batch.assessment_questions.reduce((sum, q) => sum + (q.score || 0), 0)} 分`
                      : '未设置',
                },
              ]}
            />
          </Card>

          <Tabs
            activeKey={activeTab}
            onChange={setActiveTab}
            items={[
              {
                key: 'level1',
                label: `一级培训名单（${(batch.level1_roster || []).length}）`,
                children: (
                  <div className="space-y-3">
                    <div className="flex items-start justify-between gap-4 flex-wrap">
                      <span className="text-sm text-gray-500 leading-8">
                        {(batch.lecturers || []).length > 0 ? (
                          <>
                            授课人
                            {(batch.lecturers || []).map((l) => (
                              <Tag key={l.employee_number} color="purple" className="mx-1">{l.name}</Tag>
                            ))}
                            不是学员，不出现在一级、二级签到表上
                          </>
                        ) : (
                          '培训师不是名单里的员工（如外部机构），一级名单不做剔除'
                        )}
                      </span>
                      <Space wrap>
                        {/* 这场培训不需要的人可以移出：勾选批量移，或用行内「移出」 */}
                        <Button
                          danger
                          icon={<DeleteOutlined />}
                          disabled={rosterChecked.length === 0}
                          loading={excluding}
                          onClick={() => {
                            const checked = new Set(rosterChecked.map(String))
                            void handleExclude((batch.level1_roster || []).filter((row) => checked.has(row.employee_number)))
                          }}
                        >
                          移出选中{rosterChecked.length > 0 ? `（${rosterChecked.length}）` : ''}
                        </Button>
                        <Button
                          icon={<UndoOutlined />}
                          disabled={(batch.level1_exclusions || []).length === 0}
                          onClick={() => setShowExcluded((v) => !v)}
                        >
                          {showExcluded ? '收起已移出' : '已移出'}（{(batch.level1_exclusions || []).length}）
                        </Button>
                        <Tooltip title={batch.level1_date ? undefined : '先填一级培训日期，才能生成材料'}>
                          <Button
                            icon={<FileZipOutlined />}
                            loading={materialsBusy}
                            disabled={!batch.level1_date || (batch.level1_roster || []).length === 0}
                            onClick={() => openMaterials({ level: 1 })}
                          >
                            生成一级材料
                          </Button>
                        </Tooltip>
                        <Popconfirm
                          title={`把一级名单的 ${(batch.level1_roster || []).length} 人写入培训台账？`}
                          description={
                            batch.level1_ledgers_written_at
                              ? `最近一次写入：${batch.level1_ledgers_written_at.slice(0, 16).replace('T', ' ')}；重写按查重规则只补没写过的人`
                              : '一级培训日期 + 讲师 + 培训方式按批次口径写入'
                          }
                          onConfirm={handleWriteLevel1Ledgers}
                        >
                          <Tooltip title={batch.level1_date ? undefined : '先填一级培训日期，才能写台账'}>
                            <Button
                              icon={<BookOutlined />}
                              loading={level1LedgerWriting}
                              disabled={!batch.level1_date || (batch.level1_roster || []).length === 0}
                            >
                              一级写台账{batch.level1_ledgers_written_at ? '（已写）' : ''}
                            </Button>
                          </Tooltip>
                        </Popconfirm>
                      </Space>
                    </div>
                    {showExcluded && (
                      <div className="border rounded-lg p-3 space-y-2">
                        <div className="flex items-center justify-between gap-3">
                          <span className="text-sm text-gray-500">
                            已移出 {batch.level1_exclusions.length} 人：不进一级名单和一级材料，刷新名单也不会回来；覆盖核查里不算漏训
                          </span>
                          <Button
                            size="small"
                            icon={<UndoOutlined />}
                            disabled={excluding || batch.level1_exclusions.length === 0}
                            onClick={() => { void handleRestore(batch.level1_exclusions) }}
                          >
                            全部恢复
                          </Button>
                        </div>
                        <Table
                          size="small"
                          rowKey="employee_number"
                          columns={excludedColumns}
                          dataSource={batch.level1_exclusions}
                          pagination={false}
                          locale={{ emptyText: '没有移出过的人' }}
                        />
                      </div>
                    )}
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
                      rowSelection={{ selectedRowKeys: rosterChecked, onChange: (keys) => setRosterChecked(keys) }}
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
                      title="二级培训：各部门参加一级培训的角色人（一级培训师/部门负责人/安全员）回部门转训，默认就是该部门的二级培训师。「登记」里填转训日期、勾选参训人员（已自动排除参加一级的人和授课人，确保一人只参加一次）后，可生成该部门的材料（培训通知 + 签到表 + 效果评估表）；培训完成后写台账。同一部门人太多一次训不完，可「加一场」分批次转训，每场各自登记名单、日期和材料。"
                    />
                    <div className="flex justify-end gap-2">
                      <Button icon={<PlusOutlined />} onClick={openSessionCreate}>
                        加一场
                      </Button>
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
                              <Statistic title="已移出（不算漏训）" value={coverage.excluded_count} suffix="人" />
                            </Card>
                          </Col>
                          <Col span={6}>
                            <Card size="small">
                              <Statistic
                                title="未覆盖"
                                value={coverage.uncovered.length}
                                suffix="人"
                                styles={{ content: { color: coverage.uncovered.length ? '#cf1322' : '#3f8600' } }}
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
                        {/* 手动移出的人单列：这场培训明确不需要他们，不算漏训 */}
                        {coverage.excluded.length > 0 && (
                          <>
                            <div className="text-sm text-gray-500">已移出 {coverage.excluded.length} 人（在一级名单页签「已移出」里可以恢复）</div>
                            <Table
                              size="small"
                              rowKey="employee_number"
                              columns={[
                                { title: '部门', dataIndex: 'department', width: 180 },
                                { title: '姓名', dataIndex: 'name', width: 120 },
                                { title: '工号', dataIndex: 'employee_number', width: 110 },
                              ]}
                              dataSource={coverage.excluded}
                              pagination={{ pageSize: PAGE_SIZE, showSizeChanger: false }}
                            />
                          </>
                        )}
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
          {planId && (
            <div className="flex justify-end mb-3">
              <Tooltip title="按部门汇总这份计划下待转训的培训内容，飞书通知各部门的培训管理员；可随时重新下发">
                <Button
                  icon={<NotificationOutlined />}
                  loading={notifyLoading}
                  onClick={openCascadeNotify}
                >
                  通知培训管理员转训
                </Button>
              </Tooltip>
            </div>
          )}
          <Table
            size="small"
            rowKey="id"
            loading={loading}
            columns={itemColumns}
            dataSource={planItems}
            pagination={false}
            // 窄屏九列的宽度之和（操作列 264）：再窄才出横向滚动，操作列始终固定在右侧
            scroll={{ x: 1146 }}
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
            name="trainer_text"
            label="培训师（授课人）"
            extra="从年度计划的「培训师」带出，可以改。名单里的授课人不是学员，不会出现在一级、二级签到表上；多人用顿号分隔，外部机构照写。"
          >
            <Input placeholder="如：吴钰彬、徐媛；或：外部机构" maxLength={256} allowClear />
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
            tooltip="已预勾没有角色人参加一级的部门（开展不了二级转训），可手动调整；其余部门由参加一级培训的角色人回部门转训"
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
            title="创建后系统立即合成一级名单快照：发起部门与勾选部门全员 + 勾选的角色（一级培训师/部门负责人/安全员），按工号去重，授课人不进名单；其余部门自动生成二级转训任务，参加一级培训的角色人就是该部门的二级培训师。"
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

      {/* 登记二级转训弹窗：二级培训师 + 从培训人员名单直接勾选参训人员（可按分类拉人分批） */}
      <Modal
        title={recordEdit ? `登记二级转训：${recordEdit.department}${recordEdit.session_name ? `（${recordEdit.session_name}）` : ''}` : ''}
        open={!!recordEdit}
        onOk={handleSaveRecord}
        onCancel={() => setRecordEdit(null)}
        width={560}
        okText="保存"
      >
        <Form form={recordForm} layout="vertical" className="mt-2">
          <Form.Item
            name="session_name"
            label="场次名称"
            extra="同部门多场（分批次转训）时的标识，如「第一批」；留空 = 默认场次（同部门只能有一条）"
          >
            <Input placeholder="如：第一批（单场培训留空即可）" maxLength={64} allowClear />
          </Form.Item>
          <Form.Item
            name="trainers"
            label="二级培训师（须已参加一级培训）"
            extra="默认是本部门参加一级培训的角色人，可增减；二级材料的授课人写这里的全部人"
          >
            <Select
              mode="multiple"
              showSearch
              allowClear
              optionFilterProp="label"
              placeholder="选择二级培训师"
              options={(batch ? trainerSelectOptions(batch) : []).map((o) => ({
                label: `${o.name} - ${o.department || '授课人'}${o.role ? `（${o.role}）` : ''} (${o.employee_number})`,
                value: o.employee_number,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="training_date"
            label="二级转训日期"
            extra={
              batch?.level1_date
                ? `不能早于一级培训日期（${batch.level1_date}）`
                : '一级培训日期还没填：先在批次上填一级培训日期，才能登记二级转训日期'
            }
          >
            <DatePicker
              className="w-full"
              // 不得早于一级培训日期；一级日期还没填的连选都不让选（提示先填一级日期）
              disabledDate={(d) => (!batch?.level1_date ? true : d.isBefore(dayjs(batch.level1_date), 'day'))}
            />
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
            extra="仅列该部门在册在职人员，已自动排除参加一级培训的人和授课人，可再手动增删；保存后即可生成该部门的培训材料"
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
                      共 {recordRoster.length} 人（已排除一级名单和授课人）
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
                // 跨部门人员（按分类拉的人、附件解析带来的）不在部门名单里，补进选项保证回显
                for (const t of recordEdit?.trainees || []) {
                  if (!opts.some((o) => o.value === t.employee_number)) {
                    opts.push({ label: `${t.name} (${t.employee_number})`, value: t.employee_number })
                  }
                }
                for (const p of pickerValue.personnel) {
                  if (!opts.some((o) => o.value === p.employee_number)) {
                    opts.push({ label: `${p.name} (${p.employee_number})`, value: p.employee_number })
                  }
                }
                return opts
              })()}
            />
          </Form.Item>
          <Form.Item
            label="按分类拉人（分批次转训）"
            extra="先在培训人员名单「分类管理」给员工打分类标签（如「第一批」），这里选分类一键带入；跨部门的人也带得出来"
          >
            <div className="space-y-2">
              <ClassificationPeoplePicker
                value={pickerValue}
                onChange={setPickerValue}
                fetchOptions={fetchFactoryClassificationOptions}
                fetchPeople={fetchFactoryClassificationPersonnel}
                personnelPlaceholder="选分类后自动带出人员，可再增减"
                disabled={!recordEdit}
              />
              <Button
                size="small"
                type="primary"
                ghost
                disabled={!pickerValue.personnel.length}
                onClick={mergePickerIntoTrainees}
              >
                并入参训名单（{pickerValue.personnel.length} 人）
              </Button>
            </div>
          </Form.Item>
        </Form>
      </Modal>

      {/* 同部门加一场（分批次转训）：选部门 + 填场次名 */}
      <Modal
        title="加一场"
        open={sessionOpen}
        onOk={handleCreateSession}
        onCancel={() => setSessionOpen(false)}
        width={440}
        okText="创建"
        confirmLoading={sessionCreating}
      >
        <Form form={sessionForm} layout="vertical" className="mt-2">
          <Form.Item
            name="department"
            label="部门"
            rules={[{ required: true, message: '请选择部门' }]}
            extra="只列这一批已经开展二级转训的部门（其他部门走一级，不用转训）"
          >
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="选择要加场的部门"
              options={[...new Set((batch?.records || []).map((r) => r.department))].map((d) => ({
                label: d, value: d,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="session_name"
            label="场次名称"
            rules={[{ required: true, message: '请填场次名称（如：第一批）' }]}
            extra="同部门多场时用于区分（如「第一批」「第二批」）；每场各自的名单、日期、材料互相独立"
          >
            <Input placeholder="如：第一批" maxLength={64} allowClear />
          </Form.Item>
        </Form>
      </Modal>

      {materialsTarget && (
        <SopMaterialsModal
          key={`materials-${materialsSeq}`}
          open={materialsOpen}
          base={materialsTarget.base}
          initialStats={materialsTarget.initial}
          onClose={() => setMaterialsOpen(false)}
          onExport={(stats) => { void handleExportMaterials(materialsTarget, stats) }}
          loading={materialsBusy}
          // 考核材料区：一级定这场实际怎么考、用哪套题（改了直接存到批次上）；
          // 二级考同一场内容，考核方式跟着批次走，这里只按部门定用哪套题（没选过用一级那套）
          title={materialsTarget.level === 1 ? '生成一级培训材料' : undefined}
          width={materialsTarget.level === 1 ? 640 : undefined}
          header={
            batch && (materialsTarget.level === 1 || ['问答', '笔试'].includes(batch.assessment_method || ''))
              ? materialsTarget.level === 1
                ? <FactoryLevel1AssessmentSection batch={batch} onBatchChange={setBatch} />
                : (
                  <FactoryLevel2AssessmentSection
                    batch={batch}
                    // 保存题目后 setBatch 换了批次，这里跟着取 records 里的新记录，别用点按钮时的旧副本
                    record={batch.records?.find((x) => x.id === materialsTarget.record.id) ?? materialsTarget.record}
                    onBatchChange={setBatch}
                  />
                )
              : undefined
          }
        />
      )}

      {/* 通知培训管理员转训：先看确认清单再发，发完展示结果 */}
      <Modal
        title="通知培训管理员转训"
        open={!!cascadeNotify}
        onCancel={() => { if (!cascadeNotify?.sending) setCascadeNotify(null) }}
        width={680}
        footer={
          cascadeNotify?.result ? (
            <Button onClick={() => setCascadeNotify(null)}>关闭</Button>
          ) : (
            <>
              <Button disabled={cascadeNotify?.sending} onClick={() => setCascadeNotify(null)}>取消</Button>
              <Button type="primary" loading={cascadeNotify?.sending} onClick={handleSendCascadeNotify}>
                发送飞书通知
              </Button>
            </>
          )
        }
      >
        {cascadeNotify && (cascadeNotify.result ? (
          <div className="space-y-2">
            <Alert
              type={cascadeNotify.result.notified.length ? 'success' : 'warning'}
              showIcon
              title={
                cascadeNotify.result.notified.length
                  ? `已通知 ${cascadeNotify.result.notified.length} 位培训管理员：${cascadeNotify.result.notified.join('、')}`
                  : '没有人收到通知'
              }
            />
            {cascadeNotify.result.no_admin_departments.length > 0 && (
              <div style={{ color: 'var(--color-warning)' }}>
                没配置培训管理员、没发出去的部门：{cascadeNotify.result.no_admin_departments.join('、')}
              </div>
            )}
            {cascadeNotify.result.unreachable_admins.length > 0 && (
              <div style={{ color: 'var(--color-warning)' }}>
                没登录过系统、飞书里找不到的人：{cascadeNotify.result.unreachable_admins.join('、')}
              </div>
            )}
            {cascadeNotify.result.failed_admins.length > 0 && (
              <div style={{ color: 'var(--color-warning)' }}>
                发送失败的人：{cascadeNotify.result.failed_admins.join('、')}
              </div>
            )}
            <div className="text-gray-500 text-sm">
              部门登记完成的培训内容下次不再列出；可以随时重新下发。
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <div>
              将给 <b>{cascadeNotify.preview.departments.length}</b> 个部门的培训管理员发送飞书通知，
              告知需要转训的培训内容（共 <b>{cascadeNotify.preview.content_count}</b> 项）。
              一个部门一条，只列还没登记完成的。
            </div>
            <Table
              size="small"
              rowKey="department"
              pagination={false}
              dataSource={cascadeNotify.preview.departments}
              columns={[
                { title: '部门', dataIndex: 'department', width: 170, ellipsis: true },
                {
                  title: '培训管理员',
                  key: 'admins',
                  render: (_: unknown, row: FactoryCascadeDepartment) =>
                    row.admins.length ? (
                      <Space size={4} wrap>
                        {row.admins.map((a) =>
                          a.reachable ? (
                            <span key={a.name}>{a.name}</span>
                          ) : (
                            <Tooltip key={a.name} title="没登录过系统，飞书里找不到这个人，收不到">
                              <Tag color="warning">{a.name}</Tag>
                            </Tooltip>
                          ),
                        )}
                      </Space>
                    ) : (
                      <Tag color="volcano">未配置</Tag>
                    ),
                },
                {
                  title: '待转训',
                  key: 'contents',
                  width: 90,
                  align: 'right',
                  render: (_: unknown, row: FactoryCascadeDepartment) => (
                    <Tooltip title={row.contents.map((c) => c.subject).join('；')} styles={{ root: { maxWidth: 360 } }}>
                      <span>{row.contents.length} 项</span>
                    </Tooltip>
                  ),
                },
              ]}
            />
            {cascadeNotify.preview.no_admin_departments.length > 0 && (
              <Alert
                type="warning"
                showIcon
                title={`这些部门没有配置培训管理员，收不到：${cascadeNotify.preview.no_admin_departments.join('、')}`}
              />
            )}
            {cascadeNotify.preview.departments.some((d) => d.admins.some((a) => !a.reachable)) && (
              <Alert
                type="warning"
                showIcon
                title="标黄的培训管理员没登录过系统，飞书里找不到，收不到；要让他们先登录一次系统"
              />
            )}
          </div>
        ))}
      </Modal>

    </div>
  )
}
