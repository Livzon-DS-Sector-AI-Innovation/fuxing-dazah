'use client'

import { useEffect, useRef, useState } from 'react'
import { useSearchParams, useRouter } from 'next/navigation'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  DatePicker,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Tag,
  TimePicker,
  Tooltip,
  Upload,
} from 'antd'
import Link from 'next/link'
import {
  DownloadOutlined,
  BellOutlined,
  FileExcelOutlined,
  FileTextOutlined,
  BookOutlined,
  UploadOutlined,
  RobotOutlined,
  FormOutlined,
  SearchOutlined,
  PlusOutlined,
  MinusCircleOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import {
  fetchDepartmentsAction,
  fetchAllTrainingRoster,
  fetchEmployeeVarieties,
  fetchFactoryBatches,
  fetchFactoryLevel1Suggestions,
  fetchTrainingLedgerPages,
  fetchTrainingRosterDepartments,
  generateTrainingNotification,
  generateTrainingSignInSheet,
  checkExistingTrainingLedgers,
  createTrainingLedger,
  createTrainingLedgerPage,
  saveExamPaper,
  fetchTrainers,
  previewFactoryLevel1Roster,
  upsertTrainingEvaluation,
  fetchQuestionBank,
  exportScoreReport,
  exportQaRecordWithScores,
  exportTrainingAssessmentScores,
  exportTrainingEvaluation,
} from '@/actions/hr'
import { generateAssessmentQuestions } from '@/lib/api/hr'
import {
  countLeave,
  countLeaveScoped,
  downloadBase64File,
  NO_LEAVE,
  sortTrainingDepartments,
  type LeaveCounts,
  type RosterRow,
  isAttendee,
} from '@/lib/hr'
import { evaluationStatsIssue, useEvaluationStats, useUnsavedConfirm } from '@/hooks/hr'
import { moduleMenus, type SubMenuItem } from '@/lib/menu-config'
import EvaluationPreview from './EvaluationPreview'
import AssessmentFlow from './AssessmentFlow'

const TRAINING_METHODS = [
  { value: '面授', label: '面授' },
  { value: '自学', label: '自学' },
  { value: '面授+自学', label: '面授+自学' },
  { value: '自学+面授', label: '自学+面授' },
]

// 年度计划里双模式有「面授+自学」「自学+面授」两种写法，通知页都按双模式处理
// （面授选日期时间、自学只选日期），否则计划里写「自学+面授」的条目会被当成单模式导出
const DUAL_TRAINING_METHODS = new Set(['面授+自学', '自学+面授'])

// 一级名单可带出的角色分类（与后端 ROLE_* 常量对应，默认全部）
const FACTORY_ROLES = ['一级培训师', '部门负责人', '安全员']

// 材料上「培训对象」里角色的叫法与出场顺序：只写勾选的角色（只勾培训师 →「及其余部门培训师」）。
// 与后端 factory_training_service.level1_trainee_target 是同一写法——年度计划厂级板块一键生成的
// 一级材料走后端那份，改这里要同步改。
const TRAINEE_TARGET_ROLE_LABELS: ReadonlyArray<readonly [role: string, label: string]> = [
  ['部门负责人', '负责人'],
  ['一级培训师', '培训师'],
  ['安全员', '安全员'],
]

/**
 * 厂级一级培训的培训对象（通知 / 签到表 / 评估表 / 问答实操记录表四份材料同一句）：
 * 「发起部门、勾选部门…全体员工，及其余部门负责人/培训师/安全员」。
 * departments = [发起部门, ...全员参加一级的部门]；roles = 勾选带出的角色（undefined = 全部，[] = 一个没勾）。
 * 一个部门都没有（还没选主办部门）时返回空串。
 */
const factoryTraineeText = (departments: Array<string | undefined>, roles: string[] | undefined) => {
  const names = Array.from(new Set(departments.map((d) => (d || '').trim()).filter(Boolean)))
  if (!names.length) return ''
  const labels = TRAINEE_TARGET_ROLE_LABELS
    .filter(([role]) => !roles || roles.includes(role))
    .map(([, label]) => label)
  return `${names.join('、')}全体员工${labels.length ? `，及其余部门${labels.join('/')}` : ''}`
}

// 厂级一级培训导出时带上的培训对象全文（后端原样写进材料，四份材料同一句）；
// 其余培训不带这个字段，后端照旧写「受训部门」全体成员
const factoryTargetField = (
  traineeDepts: string[] | undefined,
  values: { department?: string; level1_all_departments?: string[]; include_roles?: string[] },
) =>
  traineeDepts?.includes('厂级')
    ? {
        trainee_target: factoryTraineeText(
          [values.department, ...(values.level1_all_departments || [])],
          values.include_roles,
        ),
      }
    : {}

// 材料与台账上写的部门：厂级两级培训（受训部门含「厂级」）统一写「厂级」——一级培训是全厂
// 集中培训，名单来自各部门；主办部门（发起部门）只用于合成一级名单。其余培训就是主办部门。
const docDepartment = (traineeDepts: string[] | undefined, department?: string) =>
  traineeDepts?.includes('厂级') ? '厂级' : department || ''

// 授课人文本拆姓名（与后端 split_trainer_names 同一规则）：年度计划「培训师」列可能是多人
const splitTrainerNames = (text: string | undefined) =>
  (text || '').split(/[、，,；;／/\s]+/).map((s) => s.trim()).filter((s) => s && !/^[-—－]+$/.test(s))
// 应出席人员下拉的 option value 是「姓名::工号」复合键（同名不同工号可同时选中、台账按工号写对人）；
// 发给后端或展示给人看的场合取姓名部分
const nameOfKey = (key: string) => (key.includes('::') ? key.split('::')[0] : key)
// 授课人不是学员：应出席人员里去掉与授课人同名的（培训师不出现在任何级别的签到表上）
const withoutTrainer = (names: string[], trainer: string | undefined) => {
  const trainers = new Set(splitTrainerNames(trainer))
  return trainers.size ? names.filter((n) => !trainers.has(nameOfKey(n))) : names
}

const defaultTimeRange = () => [dayjs('08:00', 'HH:mm'), dayjs('12:00', 'HH:mm')]

// 年度培训计划厂级明细对应的培训执行批次（只用一级名单快照与发起信息）
type FactoryBatchLite = Awaited<ReturnType<typeof fetchFactoryBatches>>[number]

const ASSESSMENT_METHODS = [
  { value: '笔试', label: '笔试' },
  { value: '问答', label: '问答' },
]

// 出席名单口径：按部门取人只认体现部门，由名单接口统一保证；这里再剔除离职/待审批和员工状态
// 非在岗的人（病假/产假/事假），与 SOP 培训文档、导出通知 / 签到表的服务端口径一致
// （lib/hr/trainingAttendees）。请假的人数由 countLeave 记给效果评估表的「缺席原因」栏。
const pickTrainees = <T extends { status?: string | null; work_status?: string | null }>(
  rows: T[] | undefined | null,
) => (rows || []).filter((e) => isAttendee(e.status, e.work_status))

/** Check whether an employee already has a dedicated training-ledger menu page (static + DB). */
async function getExistingLedgerNumbers(): Promise<Set<string>> {
  const numbers = new Set<string>()
  const hr = moduleMenus.find((m) => m.key === 'hr')
  const training = hr?.children?.find((c) => c.key === 'training')
  const trainingLedger = training?.children?.find((c) => c.key === 'training-ledger')

  function collectChildren(items: SubMenuItem[] | undefined) {
    items?.forEach((c) => {
      const match = c.path?.match(/employee_number=(\d+)/)
      if (match) numbers.add(match[1])
      if (c.children) collectChildren(c.children)
    })
  }
  if (trainingLedger?.path) {
    const match = trainingLedger.path.match(/employee_number=(\d+)/)
    if (match) numbers.add(match[1])
  }
  collectChildren(trainingLedger?.children)

  try {
    const res = await fetchTrainingLedgerPages()
    ;(res.data || []).forEach((p) => numbers.add(p.employee_number))
  } catch {
    // ignore
  }
  return numbers
}

export default function TrainingNotificationClient() {
  const { message, modal } = App.useApp()
  const [form] = Form.useForm()
  const watchedNames = Form.useWatch('employee_names', form) as string[] | undefined
  const watchedTrainingMethod = Form.useWatch('training_method', form)
  // 面授+自学 / 自学+面授 都是双模式：面授选日期时间、自学只选日期
  const isDualMode = !!watchedTrainingMethod && DUAL_TRAINING_METHODS.has(watchedTrainingMethod)
  // 自学没有固定培训时间：不显示时间选择器，表单里残留的时间也不参与导出和课时
  const isSelfStudy = watchedTrainingMethod === '自学'
  // 双模式下面授日期（预览/台账/导出统一取此值；单模式走 time_slots）
  const watchedFaceDate = Form.useWatch('face_date', form) as any
  const watchedFaceTime = Form.useWatch('face_time', form) as any
  // 部门表：只给「培训师」「落款部门」用（内训师台账按它自己的部门筛人、落款是单位名称）
  const [departments, setDepartments] = useState<{ value: string; label: string }[]>([])
  // 培训取人用的部门（受训部门、普通培训的主办部门）：培训人员名单上的体现部门——
  // 受训名单按名单的体现部门取人，部门表里名单没有的部门名选了带不出人
  const [rosterDepartments, setRosterDepartments] = useState<{ value: string; label: string }[]>([])
  const [employees, setEmployees] = useState<{ value: string; label: string }[]>([])
  const [allDeptEmployees, setAllDeptEmployees] = useState<any[]>([]) // 完整员工列表（含品种），用于品种筛选
  const [varieties, setVarieties] = useState<string[]>([])
  const [nameToNumberMap, setNameToNumberMap] = useState<Record<string, string>>({})
  const [nameToDeptMap, setNameToDeptMap] = useState<Record<string, string>>({})
  // 厂级两级培训：受训部门含「厂级」时名单改取一级合成名单（发起部门全员+勾选部门全员+三角色）
  const [level1Suggestions, setLevel1Suggestions] = useState<string[]>([])
  // 厂级模式的「主办部门（发起部门）」「全员参加一级的部门」选项：培训人员名单上的
  // 体现部门——一级名单按体现部门取人，部门表里名单没有的部门名选了带不出人
  const [factoryDepartments, setFactoryDepartments] = useState<string[]>([])
  // 从年度计划厂级明细跳转时，这条明细的培训执行批次（一条明细=一场培训）的关联情况
  const [factoryBatchLink, setFactoryBatchLink] = useState<{
    status: 'idle' | 'loading' | 'linked' | 'none' | 'failed'
    batch?: FactoryBatchLite
  }>({ status: 'idle' })
  // 下面两份放 ref：loadEmployees 会被早先渲染创建的回调（跳转回填、建议部门加载完）调用，
  // 那些闭包里的 state 是过期值
  const level1SuggestionsRef = useRef<string[]>([])
  // 名单请求序号：改勾选部门（串行多部门取人）时后发先至的旧名单要丢弃，
  // 否则 applyRoster 会把上一个部门组合的人回填进来，台账按错名单写人
  const rosterSeqRef = useRef(0)
  // 关联批次的手动补人：改勾选部门/角色重算名单时一并带上，口径与批次快照一致
  const factoryExtrasRef = useRef<{ employee_number: string; name: string }[]>([])
  // 关联批次的手动移出：改勾选重算时这些人仍然不带，和一级名单页签里看到的一致
  const factoryExclusionsRef = useRef<{ employee_number: string; name: string }[]>([])
  const [level1Loading, setLevel1Loading] = useState(false)
  const [submittingWord, setSubmittingWord] = useState(false)
  const [submittingExcel, setSubmittingExcel] = useState(false)
  const [submittingEval, setSubmittingEval] = useState(false)
  // 受训部门名单里请假的人数（按名单的「员工状态」：病假/产假/事假，评估表「缺席原因」栏用；
  // 这些人不进应出席名单）。厂级一级培训的名单是合成名单（不含请假的人），恒为 0
  const [leaveCounts, setLeaveCounts] = useState<LeaveCounts>(NO_LEAVE)
  // 完整名单行（含病产假）按部门存下：品种筛选收窄后请假人数按筛选范围内的人重算
  const fullRosterRef = useRef<Record<string, RosterRow[]>>({})
  const [addingToLedger, setAddingToLedger] = useState(false)
  const [trainerDept, setTrainerDept] = useState<string | undefined>(undefined)
  const [trainerEmployees, setTrainerEmployees] = useState<{ value: string; label: string }[]>([])
  const [assessmentModalOpen, setAssessmentModalOpen] = useState(false)
  const [scoreModalOpen, setScoreModalOpen] = useState(false)
  const [scoreMap, setScoreMap] = useState<Record<string, number>>({})
  const [exportingScore, setExportingScore] = useState(false)
  // 考核弹窗底部「保存考卷 / 导出成绩单 / 导出实操记录表」共用，防止重复提交
  const [assessmentBusy, setAssessmentBusy] = useState(false)
  const [generatingAssessment, setGeneratingAssessment] = useState(false)
  const [assessmentFile, setAssessmentFile] = useState<File | null>(null)
  const [assessmentQuestions, setAssessmentQuestions] = useState<any>(null)
  // 学员错题评分：{ traineeName: { wrongIndices: number[], score: number } }
  const [traineeScoreMap, setTraineeScoreMap] = useState<Record<string, { wrongIndices: number[]; score: number }>>({})
  // 题库选题
  const [bankQuestions, setBankQuestions] = useState<any[]>([])
  const [loadingBank, setLoadingBank] = useState(false)
  const [selectedBankIds, setSelectedBankIds] = useState<Set<string>>(new Set())
  const [bankSearch, setBankSearch] = useState('')
  const [bankPage, setBankPage] = useState(1)
  const [traineePage, setTraineePage] = useState(1)
  const BANK_PAGE_SIZE = 50
  const TRAINEE_PAGE_SIZE = 15

  // 考核弹窗：已出题或已标记错题/成绩时，关闭（含右上角 × / Esc）需先确认，避免误触清空结果
  const assessmentDirty = !!assessmentQuestions || Object.keys(traineeScoreMap).length > 0
  const guardCloseAssessment = useUnsavedConfirm(
    assessmentDirty,
    () => { setAssessmentModalOpen(false); setAssessmentQuestions(null); setTraineeScoreMap({}) },
    {
      title: '关闭后考题和错题标记会清空',
      content: '已生成的考题、已标记的错题和成绩尚未保存，关闭后会全部清空，确定关闭吗？',
    },
  )

  const searchParams = useSearchParams()
  const router = useRouter()

  // 授课人变了：新授课人从应出席人员里拿掉；原授课人不再讲这场课，名单里有他的话放回应出席
  const applyTrainerChange = (nextTrainer: string | undefined, previousTrainer: string | undefined) => {
    const current: string[] = form.getFieldValue('employee_names') || []
    const previous = new Set(splitTrainerNames(previousTrainer))
    const keep = new Set(withoutTrainer(current, nextTrainer))
    for (const o of employees) if (previous.has(nameOfKey(o.value))) keep.add(o.value)
    // 按名单顺序回填；不在当前选项里的（别的路径补进来的人）原样跟在后面
    const ordered = employees.map((o) => o.value).filter((n) => keep.has(n))
    const extra = current.filter((n) => keep.has(n) && !ordered.includes(n))
    form.setFieldsValue({ employee_names: [...ordered, ...extra] })
  }

  // 培训师：从内训师台账加载
  const loadTrainerEmployees = async (dept: string) => {
    setTrainerDept(dept)
    // 换了培训师的部门，原授课人清空：他回到应出席人员里
    applyTrainerChange(undefined, form.getFieldValue('trainer'))
    form.setFieldsValue({ trainer: undefined })
    if (!dept) { setTrainerEmployees([]); return }
    try {
      const d = await fetchTrainers({ department: dept, page_size: 200 })
      setTrainerEmployees((d.data || []).map((t: any) => ({
        value: t.name,
        label: `${t.name} (${t.department})`,
      })))
    } catch { setTrainerEmployees([]) }
  }

  // 把一批名单回填为「应出席受训人员」并全选，同时维护 复合键→工号/部门 映射。
  // 下拉 option value 用「姓名::工号」复合键：同名不同工号的员工各自成行、台账按工号写对人
  const applyRoster = (activeList: any[]) => {
    const numberMap: Record<string, string> = {}
    const deptMap: Record<string, string> = {}
    for (const e of activeList) {
      const key = `${e.name}::${e.employee_number || ''}`
      if (e.name && e.employee_number) numberMap[key] = e.employee_number
      if (e.name && e.department) deptMap[key] = e.department
    }
    // 按「姓名+工号」去重：兼任部门重叠时同一人只保留一条，同名不同工号视为两人
    const dedupeKey = (e: any) => `${e.name}::${e.employee_number || ''}`
    const uniqueFull = Array.from(new Map(activeList.map((e) => [dedupeKey(e), e])).values())
    const uniqueList = uniqueFull.map((e) => ({
      value: dedupeKey(e),
      label: `${e.name} - ${e.department || ''} (${e.employee_number || ''})`,
    }))
    setEmployees(uniqueList)
    setAllDeptEmployees(uniqueFull)
    setNameToNumberMap(numberMap)
    setNameToDeptMap(deptMap)
    const names = uniqueList.map((e) => e.value)
    // 授课人不是学员：全选应出席时不带上他
    form.setFieldsValue({
      employee_names: withoutTrainer(names, form.getFieldValue('trainer')),
      variety_filter: [],
    })
  }

  // 加载品种列表：汇总全部受训部门（含兼任部门）的品种
  const loadVarieties = async (depts: string[]) => {
    const varietySet = new Set<string>()
    for (const dept of depts) {
      try {
        const vRes = await fetchEmployeeVarieties(dept)
        ;(vRes.data || []).forEach((v: string) => varietySet.add(v))
      } catch { /* ignore */ }
    }
    setVarieties(Array.from(varietySet))
  }

  // 厂级模式默认勾选：把「无在职一级培训师」的建议部门预勾为「全员参加一级培训的部门」，
  // 与年度培训计划「培训执行」弹窗的默认值一致——这些部门开展不了二级转训，不预勾会被整部门漏掉。
  // 该字段已有值（来自培训执行批次，或用户改过）时不动。
  const prefillLevel1AllDepartments = () => {
    const suggested = level1SuggestionsRef.current
    if (!suggested.length) return
    if (form.getFieldValue('level1_all_departments') !== undefined) return
    form.setFieldsValue({
      level1_all_departments: suggested.filter((d) => d !== form.getFieldValue('department')),
    })
  }

  // 培训日期回填：单模式写首个时段；双模式写面授日期与时间，自学日期由用户另选
  const buildDateFields = (dateStr: string, method?: string): Record<string, any> => {
    const d = dayjs(dateStr)
    if (method && DUAL_TRAINING_METHODS.has(method)) {
      return { face_date: d, face_time: defaultTimeRange() }
    }
    return { time_slots: [{ date: d, time: defaultTimeRange() }] }
  }

  // 从年度计划厂级明细跳转：一条明细=一场培训。名单取这条计划在「培训执行」里发起的批次快照
  // （含手动补人），与二级转训登记用的是同一份一级名单；还没发起执行时，等用户选定
  // 主办部门（发起部门）后按规则合成。
  const loadFactoryFromPlan = async (planItemId?: string) => {
    if (!planItemId) {
      setFactoryBatchLink({ status: 'none' })
      loadEmployees(['厂级'])
      return
    }
    setFactoryBatchLink({ status: 'loading' })
    let batch: FactoryBatchLite | undefined
    let failed = false
    try {
      batch = (await fetchFactoryBatches({ plan_item_id: planItemId }))[0]
    } catch {
      failed = true
      message.warning('读取本条计划的培训执行批次失败，改为按规则合成一级名单')
    }
    factoryExtrasRef.current = batch?.level1_extras || []
    factoryExclusionsRef.current = batch?.level1_exclusions || []
    setFactoryBatchLink({ status: batch ? 'linked' : failed ? 'failed' : 'none', batch })
    if (!batch) {
      loadEmployees(['厂级'])
      return
    }
    form.setFieldsValue({
      department: batch.initiator_department,
      level1_all_departments: batch.level1_all_departments || [],
      include_roles: batch.level1_include_roles || FACTORY_ROLES,
      // 主题/日期以批次为准：发起执行时可在计划的基础上改过
      ...(batch.subject ? { subject: batch.subject } : {}),
      ...(batch.level1_date
        ? buildDateFields(batch.level1_date, form.getFieldValue('training_method'))
        : {}),
      // 考核方式同理：培训执行里为这场改过（问答/笔试）就跟着改，通知/签到/评估表与一级材料写的一样
      ...(batch.assessment_method_source === 'batch' && batch.assessment_method
        ? { assessment_method: batch.assessment_method }
        : {}),
    })
    // 快照已按工号去重并剔除不可出席状态；补 status 字段以复用下游逻辑
    applyRoster((batch.level1_roster || []).map((e) => ({ ...e, status: '在职', work_status: '在岗' })))
    loadVarieties(['厂级'])
  }

  // 名单请求序号守卫：见上方 rosterSeqRef 声明处的说明
  const loadEmployees = async (depts: string[]) => {
    const seq = ++rosterSeqRef.current
    const isStale = () => seq !== rosterSeqRef.current
    if (!depts || depts.length === 0) {
      if (isStale()) return
      setEmployees([])
      setAllDeptEmployees([])
      setVarieties([])
      setNameToNumberMap({})
      setNameToDeptMap({})
      setLeaveCounts(NO_LEAVE)
      form.setFieldsValue({ employee_names: [], variety_filter: [] })
      return
    }
    // 厂级两级培训：不取全厂一次性名单，改取一级合成名单
    // （发起部门全员 + 勾选「全员参加一级」部门全员 + 一级培训师/部门负责人/安全员，后端按工号去重）
    if (depts.includes('厂级')) {
      // 首次进入厂级模式先把建议部门预勾上，再按勾选合成
      prefillLevel1AllDepartments()
      const initiator = form.getFieldValue('department')
      // 一级合成名单已剔除请假的人（与导出通知按名单工号统计的口径一致）：评估表上这几项是 0
      setLeaveCounts(NO_LEAVE)
      if (!initiator) {
        message.warning('厂级培训请先选择主办部门（发起部门），再加载一级名单')
        if (!isStale()) applyRoster([])
        return
      }
      setLevel1Loading(true)
      try {
        const res = await previewFactoryLevel1Roster({
          initiator_department: initiator,
          level1_all_departments: form.getFieldValue('level1_all_departments') || [],
          include_roles: form.getFieldValue('include_roles') ?? null,
          // 关联了培训执行批次时带上批次的手动补人、手动移出，改勾选重算后名单口径仍与批次一致
          extras: factoryExtrasRef.current,
          exclusions: factoryExclusionsRef.current,
          // 授课人不是学员：现算的一级名单里不带上名单内的授课人
          trainer_text: form.getFieldValue('trainer') || undefined,
        })
        if (isStale()) return
        // 后端已按工号去重并剔除离职/非在岗等不可出席状态；再补 status / work_status 字段以复用下游逻辑
        applyRoster(res.rows.map((e) => ({ ...e, status: '在职', work_status: '在岗' })))
        if (res.warnings.length) {
          message.warning(`一级名单合成有 ${res.warnings.length} 条提示，请在年度培训计划的厂级培训执行页核对`)
        }
      } catch (err: any) {
        if (isStale()) return
        message.error(err.message || '合成一级名单失败')
        applyRoster([])
      } finally {
        if (!isStale()) setLevel1Loading(false)
      }
    } else {
      const allFull: RosterRow[] = []
      const fullRows: RosterRow[] = []
      fullRosterRef.current = {}
      for (const dept of depts) {
        try {
          const res = await fetchAllTrainingRoster({ department: dept })
          // 部门口径由名单接口保证（只认体现部门），完整行（含病产假）另存一份，
          // 品种筛选收窄后请假人数从这份里按同一关键词重算（2026-12-18 按拉取的人员归口）
          fullRosterRef.current[dept] = res.data || []
          fullRows.push(...(res.data || []))
          allFull.push(...pickTrainees(res.data))
        } catch { /* ignore */ }
      }
      if (isStale()) return
      // 跨部门去重后数请假（兼任多部门的人只算一次），此时品种筛选刚被 applyRoster 清空
      setLeaveCounts(countLeaveScoped(fullRows, []))
      applyRoster(allFull)
    }
    if (!isStale()) await loadVarieties(depts)
  }

  useEffect(() => {
    fetchDepartmentsAction({ page_size: 100 }).then((res) => {
      // 培训师部门 / 落款部门取部门表；下拉顺序与其它培训下拉一致
      const list = sortTrainingDepartments((res.data || []).map((d: any) => d.name))
        .map((name) => ({ value: name, label: name }))
      setDepartments(list)
    })
    fetchTrainingRosterDepartments()
      .then((res) => {
        setRosterDepartments((res.data || []).map((d) => ({ value: d.department, label: d.department })))
      })
      .catch(() => { /* 名单清单没取到时下拉退回部门表 */ })
    fetchFactoryLevel1Suggestions()
      .then((res) => {
        const list = res.suggested_departments || []
        level1SuggestionsRef.current = list
        setLevel1Suggestions(list)
        setFactoryDepartments(res.departments || [])
        // 建议部门到了才勾得上：此时已在厂级模式、且「全员参加一级的部门」还没设过的话补上默认勾选
        prefillLevel1AllDepartments()
      })
      .catch(() => { /* 建议加载失败不阻塞 */ })
  }, [])

  // 从年度计划跳转过来时，自动填入
  useEffect(() => {
    const subject = searchParams.get('subject')
    if (!subject) return

    const get = (k: string) => {
      const v = searchParams.get(k)
      return v ? decodeURIComponent(v) : undefined
    }

    const confirmDate = get('confirm_date')
    const method = get('method')
    const deptName = get('dept')

    form.setFieldsValue({
      subject: get('subject'),
      training_method: method,
      assessment_method: get('assessment'),
      location: get('location'),
      trainer: get('trainer'),
      // 厂级计划的主办部门（发起部门）取自培训执行批次或由用户选定——「厂级」不是部门，不能填在这里
      department: deptName === '厂级' ? undefined : deptName,
      trainee_departments: deptName ? [deptName] : undefined,
      ...(confirmDate ? buildDateFields(confirmDate, method) : {}),
    })

    if (!deptName) return
    if (deptName === '厂级') {
      // 厂级计划：名单取这条计划在「培训执行」发起的批次，没有批次再按规则合成
      setTimeout(() => { loadFactoryFromPlan(searchParams.get('plan_item_id') ?? undefined) }, 0)
      return
    }
    setTrainerDept(deptName)
    fetchAllTrainingRoster({ department: deptName }).then(res => {
      // 完整名单存一份：品种筛选收窄后请假人数从这里按同一关键词重算（与受训部门 onChange 同口径）
      fullRosterRef.current = { [deptName]: res.data || [] }
      // 应出席人员 value 用复合键（同名不同工号可区分）；培训师下拉的 value 必须是姓名（trainer 字段发后端的是姓名）
      const emps = pickTrainees(res.data).map((e: any) => ({
        value: `${e.name}::${e.employee_number}`, label: `${e.name} - ${e.department || deptName} (${e.employee_number})`,
        employee_number: e.employee_number,
      }))
      setEmployees(emps)
      setTrainerEmployees(emps.map((e: any) => ({ value: nameOfKey(e.value), label: e.label })))
      setLeaveCounts(countLeave(res.data))
      const deptMap2: Record<string, string> = {}
      emps.forEach((e: any) => { if (e.value) deptMap2[e.value] = deptName })
      setNameToDeptMap(deptMap2)
      const map: Record<string, string> = {}
      emps.forEach((e: any) => { map[e.value] = e.employee_number })
      setNameToNumberMap(map)
      // 自动全选为出席受训人员（授课人不是学员，不带）
      form.setFieldsValue({ employee_names: withoutTrainer(emps.map((e: any) => e.value), form.getFieldValue('trainer')) })
    })
  }, [searchParams])

  const buildTimeFields = (values: any) => {
    if (isDualMode) {
      return {
        face_date: values.face_date ? values.face_date.format('YYYY-MM-DD') : undefined,
        face_to_face_time_start: values.face_time?.[0] ? dayjs(values.face_time[0]).format('HH:mm') : '',
        face_to_face_time_end: values.face_time?.[1] ? dayjs(values.face_time[1]).format('HH:mm') : '',
        self_study_date: values.self_date ? values.self_date.format('YYYY-MM-DD') : undefined,
        // 自学只记日期，不记时间
        self_study_time_start: '',
        self_study_time_end: '',
      }
    }
    const slots = (values.time_slots || [])
      .filter((s: any) => s?.date)
      .map((s: any) => ({
        date: s.date.format('YYYY-MM-DD'),
        start: !isSelfStudy && s.time?.[0] ? dayjs(s.time[0]).format('HH:mm') : '',
        end: !isSelfStudy && s.time?.[1] ? dayjs(s.time[1]).format('HH:mm') : '',
      }))
    return { time_slots: slots }
  }

  const handleExportWord = async () => {
    const values = await form.validateFields()
    const traineeDepts: string[] = values.trainee_departments || []
    const timeSlots: Array<{ date: any; time: any }> = values.time_slots || []
    const firstSlot = timeSlots[0]
    const firstDate = isDualMode ? values.face_date : firstSlot?.date

    setSubmittingWord(true)
    try {
      // 厂级一级培训：培训对象写「发起部门、勾选部门全体员工，及其余部门勾选的角色」（四份材料同一句）；
      // 病假/产假按当前合成名单统计（工号口径）
      const isFactoryLevel = traineeDepts.includes('厂级')
      const employeeNumbers = (values.employee_names || [])
        .map((n: string) => nameToNumberMap[n])
        .filter(Boolean)
      const payload = {
        department: docDepartment(traineeDepts, values.department),
        training_date: firstDate ? firstDate.format('YYYY-MM-DD') : dayjs().format('YYYY-MM-DD'),
        subject: values.subject,
        ...buildTimeFields(values),
        location: values.location,
        trainer: values.trainer,
        training_method: values.training_method,
        assessment_method: values.assessment_method,
        content: values.content,
        // 传实际受训员工姓名（缺省回落部门列表），通知人数按真实人数展示
        trainee_names: (values.employee_names && values.employee_names.length)
          ? values.employee_names.map(nameOfKey)
          : traineeDepts,
        ...(isFactoryLevel
          ? {
              ...factoryTargetField(traineeDepts, values),
              employee_numbers: employeeNumbers.length ? employeeNumbers : undefined,
            }
          : {
              // 非厂级：请假人数按「拉取的人员」归口（品种筛选已收窄 leaveCounts），
              // 后端收到就不再按部门全量覆盖（2026-12-18）
              sick_count: leaveCounts.sick,
              maternity_count: leaveCounts.maternity,
            }),
        // 落款默认同培训部门（厂级培训即「厂级」），可在「落款部门」另选
        issuer_department: values.issuer_department || docDepartment(traineeDepts, values.department),
      }
      const r = await generateTrainingNotification(payload)
      downloadBase64File(r.base64, r.filename || '培训通知.docx')
      message.success('培训通知已生成')
    } catch (err: any) {
      message.error(err.message || '生成失败')
    } finally {
      setSubmittingWord(false)
    }
  }

  const handleExportExcel = async () => {
    const values = await form.validateFields()
    const traineeDepts: string[] = values.trainee_departments || []
    const timeSlots: Array<{ date: any; time: any }> = values.time_slots || []
    const firstSlot = timeSlots[0]
    const firstDate = firstSlot?.date

    setSubmittingExcel(true)
    try {
      const trainDate = isDualMode
        ? (values.face_date ? values.face_date.format('YYYY-MM-DD') : '')
        : (firstDate ? firstDate.format('YYYY-MM-DD') : '')
      if (!trainDate) throw new Error('请选择培训日期')
      const topic = [values.subject, values.content].filter(Boolean).join(' ')
      // 厂级一级培训：培训对象与通知同一句；病假/产假按当前合成名单统计（工号口径）
      const isFactoryLevel = traineeDepts.includes('厂级')
      const employeeNumbers = (values.employee_names || [])
        .map((n: string) => nameToNumberMap[n])
        .filter(Boolean)
      const payload = {
        training_date: trainDate,
        ...buildTimeFields(values),
        department: docDepartment(traineeDepts, values.department),
        topic,
        instructor: values.trainer,
        location: values.location,
        training_method: values.training_method,
        assessment_method: values.assessment_method,
        employee_names: (values.employee_names || []).map(nameOfKey),
        employee_departments: values.employee_names?.length ? Object.fromEntries(values.employee_names.map((n: string) => [nameOfKey(n), nameToDeptMap[n] || ''])) : {},
        ...factoryTargetField(traineeDepts, values),
        ...(isFactoryLevel && employeeNumbers.length ? { employee_numbers: employeeNumbers } : {
          // 非厂级：请假人数按「拉取的人员」归口（品种筛选已收窄 leaveCounts），
          // 后端收到就不再按部门全量覆盖（2026-12-18）
          sick_count: leaveCounts.sick,
          maternity_count: leaveCounts.maternity,
        }),
      }
      const r = await generateTrainingSignInSheet(payload)
      downloadBase64File(r.base64, r.filename || '培训签到表.docx')
      message.success('培训签到表已生成')
    } catch (err: any) {
      message.error(err.message || '生成失败')
    } finally {
      setSubmittingExcel(false)
    }
  }

  const handleAddToLedger = async () => {
    try {
    await form.validateFields([
        'department',
        ...(isDualMode ? ['face_date'] : [['time_slots', 0, 'date']]),
        'subject',
        'employee_names',
      ])
    } catch {
      message.warning('请填写主办部门、培训日期、培训主题，并选择应出席受训人员')
      return
    }

    const values = form.getFieldsValue()
    const selectedNames: string[] = values.employee_names || []

    if (selectedNames.length === 0) {
      message.warning('请先选择应出席受训人员')
      return
    }

    // 收集有工号的员工（selectedNames 是「姓名::工号」复合键，台账按工号写人）
    const targets: { name: string; number: string }[] = []
    const missing: string[] = []
    for (const key of selectedNames) {
      const num = nameToNumberMap[key]
      const name = nameOfKey(key)
      if (num) {
        targets.push({ name, number: num })
      } else {
        missing.push(name)
      }
    }

    if (targets.length === 0) {
      message.warning('所选人员缺少工号信息，无法添加到培训台账')
      return
    }

    if (missing.length > 0) {
      message.warning(`以下人员缺少工号，将跳过：${missing.join('、')}`)
    }

    // 检查哪些员工还没有专属培训台账菜单页面
    // 查询期间先置 loading，避免等待时重复点击弹出多个确认框
    let existingNumbers: Set<string>
    setAddingToLedger(true)
    try {
      existingNumbers = await getExistingLedgerNumbers()
    } finally {
      setAddingToLedger(false)
    }
    // 双模式：台账取面授日期与面授时段；单模式：取 time_slots 首个日期与全部时段
    const trainingDate = isDualMode
      ? (values.face_date ? values.face_date.format('YYYY-MM-DD') : '')
      : (values.time_slots?.[0]?.date ? values.time_slots[0].date.format('YYYY-MM-DD') : '')
    const subject = values.subject

    // 写入前查重：同工号 + 同培训日期 + 同培训主题已有记录的不再创建。
    // 创建接口本身不查重，此前重试或再点一次「添加到培训台账」就会产生重复记录。
    let dupSet = new Set<string>()
    setAddingToLedger(true)
    try {
      const check = await checkExistingTrainingLedgers({
        training_date: trainingDate,
        training_subject: subject,
        employee_numbers: targets.map((t) => t.number),
      })
      dupSet = new Set(check.data?.employee_numbers || [])
    } catch {
      // 查重失败不阻断流程（按「无重复」继续），创建接口照常执行
    } finally {
      setAddingToLedger(false)
    }

    const freshTargets = targets.filter((t) => !dupSet.has(t.number))
    const dupNames = targets.filter((t) => dupSet.has(t.number)).map((t) => t.name)
    if (freshTargets.length === 0) {
      message.info('所选人员当天均已有同主题的培训台账记录，无需重复添加')
      return
    }

    const noPage = targets.filter((t) => !existingNumbers.has(t.number) && !dupSet.has(t.number))

    modal.confirm({
      title: '确认添加到培训台账',
      content: (
        <div>
          <div>是否给 {freshTargets.map((t) => t.name).join('、')} 添加本次培训记录到培训台账？</div>
          {dupNames.length > 0 && (
            <div className="mt-1" style={{ color: 'var(--color-warning)' }}>
              其中 {dupNames.join('、')} 当天已有同主题记录，将跳过（{dupNames.length} 人）。
            </div>
          )}
        </div>
      ),
      okText: '确定',
      cancelText: '取消',
      onOk: async () => {
        setAddingToLedger(true)
        try {
          const method = values.training_method || ''
          // 台账与评估补录里的培训部门同材料口径（厂级两级培训记「厂级」）
          const department = docDepartment(values.trainee_departments, values.department)
          const trainerVal = values.trainer || ''
          const trainerFull = trainerVal
            ? `${department}/${trainerVal}`
            : department

          let durationHours: number | undefined = undefined
          // 自学没有固定培训时间，不记课时；双模式只按面授时段计
          const slotRanges: any[] = isDualMode
            ? (values.face_time ? [values.face_time] : [])
            : isSelfStudy
              ? []
              : (values.time_slots || []).map((s: any) => s?.time).filter(Boolean)
          if (slotRanges.length > 0) {
            let totalMin = 0
            slotRanges.forEach((t: any) => {
              if (t && t.length === 2) {
                const diff = dayjs(t[1]).diff(dayjs(t[0]), 'minute')
                if (diff > 0) totalMin += diff
              }
            })
            if (totalMin > 0) durationHours = Math.round(totalMin / 30) / 2
          }

          // 逐条写、逐条计成败：部分失败时明确告知谁成功谁失败，重试时已成功的人靠上面的查重兜底跳过
          const okNames: string[] = []
          const failedNames: string[] = []
          for (const target of freshTargets) {
            try {
              await createTrainingLedger({
                employee_number: target.number,
                training_date: trainingDate,
                training_subject: subject,
                training_method: method,
                duration_hours: durationHours,
                trainer: trainerFull,
                source_type: 'notification',
              })
              okNames.push(target.name)
            } catch {
              failedNames.push(target.name)
            }
          }
          if (failedNames.length > 0) {
            message.warning(
              `以下 ${failedNames.length} 人写入失败：${failedNames.join('、')}` +
              (okNames.length > 0 ? `（其余 ${okNames.length} 人已写入，重试请只选失败的人）` : ''),
            )
          }
          // 同步写入评估补录表（培训内容+部门+应到人数）
          try {
            await upsertTrainingEvaluation({
              training_content: subject,
              department,
              expected_count: freshTargets.length,
              training_method: method,
              trainer_name: trainerVal,
              assessment_method: values.assessment_method || '',
            })
          } catch { message.warning('评估补录同步失败，请手动录入') }
          if (okNames.length > 0) {
            message.success(
              `已成功为 ${okNames.join('、')} 添加培训台账记录${dupNames.length ? `，跳过 ${dupNames.length} 名当天已有同主题记录的人员` : ''}`
            )
          }

          // 对没有专属菜单页面的员工，询问是否新建页面
          if (noPage.length > 0) {
            modal.confirm({
              title: '新建培训台账页面',
              content: `当前没有 ${noPage.map((n) => n.name).join('、')} 的培训台账页面，是否新建？`,
              okText: '确定',
              cancelText: '取消',
              onOk: async () => {
                const created: string[] = []
                for (const p of noPage) {
                  try {
                    await createTrainingLedgerPage({
                      employee_number: p.number,
                      employee_name: p.name,
                    })
                    created.push(p.name)
                  } catch {
                    // 已存在或其他错误，跳过
                  }
                }
                if (created.length > 0) {
                  message.success(
                    `已为 ${created.join('、')} 新建培训台账页面，刷新页面后可在左侧菜单查看`
                  )
                }
              },
            })
          } else {
            // 台账页面齐全时顺势引导去台账查看（跨页衔接）
            modal.confirm({
              title: '已添加培训台账记录',
              content: `已为 ${freshTargets.map((t) => t.name).join('、')} 写入台账，是否前往台账页查看？`,
              okText: '去台账查看',
              cancelText: '留在本页',
              onOk: () => {
                router.push(`/hr/training/ledger?employee_number=${freshTargets[0].number}`)
              },
            })
          }
        } catch (err: any) {
          message.error(err.message || '添加到培训台账失败')
        } finally {
          setAddingToLedger(false)
        }
      },
    })
  }

  const handleGenerateAssessment = async () => {
    const values = form.getFieldsValue()
    if (!values.assessment_method) {
      message.warning('请先选择考核方式')
      return
    }
    setAssessmentModalOpen(true)
    setAssessmentFile(null)
    setAssessmentQuestions(null)
  }

  const handleAssessmentFileUpload = async () => {
    const values = form.getFieldsValue()
    if (!assessmentFile) {
      message.warning('请上传培训材料文件')
      return
    }
    setGeneratingAssessment(true)
    try {
      const formData = new FormData()
      formData.append('file', assessmentFile)
      formData.append('assessment_method', values.assessment_method || '笔试')
      formData.append('subject', values.subject || '')

      const result = await generateAssessmentQuestions(formData)
      setAssessmentQuestions(result.data)
      message.success('考核内容生成成功')
    } catch (err: any) {
      message.error(err.message || '生成失败')
    } finally {
      setGeneratingAssessment(false)
    }
  }

  // 统一取培训日期：双模式取面授日期，单模式取 time_slots 首个日期
  const getTrainingDate = (values: any): string => {
    const d = isDualMode ? values.face_date : values.time_slots?.[0]?.date
    return d ? d.format('YYYY-MM-DD') : ''
  }

  const trainingMethodWatch = Form.useWatch('training_method', form)
  const assessmentMethodWatch = Form.useWatch('assessment_method', form)
  const subjectWatch = Form.useWatch('subject', form) as string | undefined
  const deptWatch = Form.useWatch('department', form) as string | undefined
  const trainerWatch = Form.useWatch('trainer', form) as string | undefined
  const employeeNamesWatch = Form.useWatch('employee_names', form) as string[] | undefined

  const previewNames: string[] = employeeNamesWatch || []
  const subjectValue = subjectWatch || ''
  const deptValue = deptWatch || ''
  const trainingMethodValue = trainingMethodWatch || ''
  const trainerValue = trainerWatch || ''
  // 自学没有授课人（授课人是面授才有的）：通知 / 效果评估表的预览与导出一致写横杠
  const trainerText = isSelfStudy ? '—' : trainerValue
  // 授课人姓名（「培训师」列可能是多人）：应出席人员下拉里同名的人置灰
  const trainerNames = new Set(splitTrainerNames(trainerValue))

  const traineeDepts: string[] = Form.useWatch('trainee_departments', form) || []
  // 从年度计划厂级明细跳转带来的计划/明细 ID：计划 ID 让「去厂级板块」跳回这条计划，
  // 明细 ID 用于区分「本条计划还没发起执行」的提示
  const factoryPlanId = searchParams.get('plan_id')
  const factoryPlanItemId = searchParams.get('plan_item_id')
  // 取人用的部门选项：名单上的体现部门；清单还没取到时退回部门表（去掉「厂级」），不让下拉空着
  const rosterDeptOptions = rosterDepartments.length
    ? rosterDepartments
    : departments.filter((d) => d.value !== '厂级')
  // 受训部门补「厂级」选项：厂级培训取全厂名单（后端名单/品种/请假人数接口对「厂级」不下发部门过滤）
  const traineeDeptOptions = [...rosterDeptOptions, { value: '厂级', label: '厂级' }]
  // 厂级模式的主办部门 = 发起部门：选项用名单上有可出席人员的体现部门
  const factoryDeptOptions = factoryDepartments.length
    ? factoryDepartments.map((d) => ({ value: d, label: d }))
    : rosterDeptOptions
  const formValues = form.getFieldsValue()
  const timeSlotsValue: Array<{ date: any; time: any }> = Form.useWatch('time_slots', form) || []
  const locationValue = formValues?.location || ''
  const contentValue = formValues?.content || ''
  const issuerValue = formValues?.issuer_department || docDepartment(traineeDepts, deptValue)
  // 厂级一级培训的培训对象随勾选变：发起部门 + 「全员参加一级的部门」全体员工，及其余部门勾选的角色
  const level1AllDepts = Form.useWatch('level1_all_departments', form) as string[] | undefined
  const includeRoles = Form.useWatch('include_roles', form) as string[] | undefined
  // 页面预览的培训对象，与导出同口径：厂级培训四份材料写同一句（还没选主办部门时留空线），
  // 其余培训沿用「受训部门」全体成员
  const previewTraineeText = traineeDepts.includes('厂级')
    ? factoryTraineeText([deptValue, ...(level1AllDepts || [])], includeRoles) || '___'
    : traineeDepts.length
      ? traineeDepts.map((d) => `「${d}」全体成员`).join('、')
      : `「${deptValue}」全体成员`
  const firstSlotDate = isDualMode ? (watchedFaceDate || null) : (timeSlotsValue?.[0]?.date || null)

  // 从 time_slots（或双模式的面授时段）计算日期字符串：培训日期写 2026.12.15，与导出的 Word 同写法
  const dateStr = (() => {
    if (isDualMode) {
      if (!watchedFaceDate) return '****.**.**'
      const datePart = watchedFaceDate.format('YYYY.MM.DD')
      if (watchedFaceTime && watchedFaceTime.length === 2) {
        return `${datePart} ${dayjs(watchedFaceTime[0]).format('HH:mm')} ~ ${dayjs(watchedFaceTime[1]).format('HH:mm')}`
      }
      return datePart
    }
    if (!timeSlotsValue || timeSlotsValue.length === 0) return '****.**.**'
    const parts = timeSlotsValue.map((s: any) => {
      const d = s?.date
      const t = isSelfStudy ? undefined : s?.time
      if (!d) return ''
      const datePart = d.format('YYYY.MM.DD')
      if (t && t.length === 2) {
        return `${datePart} ${dayjs(t[0]).format('HH:mm')} ~ ${dayjs(t[1]).format('HH:mm')}`
      }
      return datePart
    }).filter(Boolean)
    return parts.join('；') || '****.**.**'
  })()
  const topicStr = [subjectValue, contentValue].filter(Boolean).join(' ')

  const assessmentMethodValue = formValues?.assessment_method || ''
  const signInPageSize = 15
  const signInPages = previewNames.length > 0
    ? Array.from({ length: Math.ceil(previewNames.length / signInPageSize) }, (_, i) =>
        previewNames.slice(i * signInPageSize, (i + 1) * signInPageSize)
      )
    : []

  const hasBasicInfo = !!deptValue && !!firstSlotDate && !!subjectValue
  // 计入课时的时段：双模式取面授时段，单模式取 time_slots；自学没有固定培训时间，不记课时
  const hourRanges: any[] = isDualMode
    ? (watchedFaceTime ? [watchedFaceTime] : [])
    : isSelfStudy
      ? []
      : (timeSlotsValue || []).map((s: any) => s?.time).filter(Boolean)
  const evalHourCount = (() => {
    let totalMin = 0
    hourRanges.forEach((t: any) => {
      if (t && t.length === 2) {
        const diff = dayjs(t[1]).diff(dayjs(t[0]), 'minute')
        if (diff > 0) totalMin += diff
      }
    })
    return totalMin > 0 ? Math.round(totalMin / 30) / 2 : 0
  })()
  // 自学不记课时，与导出的通知一致显示横杠
  const evalHours = isSelfStudy
    ? '—'
    : evalHourCount > 0
      ? `${evalHourCount}小时`
      : ''
  const evalDurationHours = evalHourCount

  // 效果评估表的统计：名单人员默认全部实到（优秀/合格按比例预填），可在预览上方改、可清空
  const [evalStats, setEvalStats] = useEvaluationStats(previewNames)
  const evalIssue = evaluationStatsIssue(evalStats, previewNames.length)

  // 导出效果评估表 Word：内容与页面预览一致（统计原样写入；病假/产假是名单外人数，不占应到）
  const handleExportEvaluation = async () => {
    if (previewNames.length === 0) return message.warning('请先选择出席受训人员')
    if (!topicStr) return message.warning('请先填写培训主题')
    if (!firstSlotDate) return message.warning('请先选择培训日期')
    if (evalIssue) return message.warning(evalIssue)
    setSubmittingEval(true)
    try {
      const values = form.getFieldsValue()
      const traineeDepts: string[] = values.trainee_departments || []
      const count = previewNames.length
      const r = await exportTrainingEvaluation({
        // 模板的「培训内容」= 主题 + 培训内容（与预览同一写法）；生成器字段上限 256 字，超长截断
        subject: topicStr.slice(0, 256),
        training_date: firstSlotDate.format('YYYY-MM-DD'),
        duration_hours: evalDurationHours || undefined,
        training_method: values.training_method || undefined,
        trainer: values.trainer || undefined,
        assessment_method: values.assessment_method || undefined,
        trainee_names: previewNames.map(nameOfKey),
        department: docDepartment(traineeDepts, values.department) || undefined,
        // 厂级一级培训：培训对象与通知/签到/问答记录表同一句
        ...factoryTargetField(traineeDepts, values),
        expected_count: count,
        sick_leave: leaveCounts.sick,
        maternity_leave: leaveCounts.maternity,
        ...(evalStats
          ? {
              actual_count: evalStats.actual_count,
              exam_count: evalStats.exam_count,
              excellent_count: evalStats.excellent_count,
              qualified_count: evalStats.qualified_count,
              unqualified_count: 0,
              // 事假 = 名单上标了事假的人（不占应到）+ 应到而未到的人
              personal_leave: leaveCounts.personal + Math.max(count - evalStats.actual_count, 0),
              participation_rate: `${Math.round((evalStats.actual_count / count) * 100)}%`,
              pass_rate: evalStats.exam_count > 0 ? '100%' : undefined,
            }
          : {}),
      })
      downloadBase64File(r.base64, r.filename || '培训效果评估表.docx')
      message.success('培训效果评估表已生成')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '生成失败')
    } finally {
      setSubmittingEval(false)
    }
  }

  return (
    <div className="space-y-6">
      <Card title="填写培训通知">
        <Form form={form} layout="vertical" className="max-w-4xl">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <Form.Item
              name="department"
              label="主办部门"
              rules={[{ required: true, message: '请选择主办部门' }]}
            >
              <Select
                showSearch
                placeholder="选择部门"
                options={traineeDepts.includes('厂级') ? factoryDeptOptions : rosterDeptOptions}
                className="w-full"
                onChange={async (dept: string) => {
                  if (!dept) return
                  // 厂级模式：受训部门勾选保持不动，名单随发起部门重新合成
                  const currentDepts: string[] = form.getFieldValue('trainee_departments') || []
                  if (currentDepts.includes('厂级')) {
                    await loadEmployees(currentDepts)
                    return
                  }
                  // 自动加载该部门员工作为受训人员
                  try {
                    const res = await fetchAllTrainingRoster({ department: dept })
                    // 完整名单存一份：品种筛选收窄后请假人数从这里按同一关键词重算
                    fullRosterRef.current = { [dept]: res.data || [] }
                    const emps = pickTrainees(res.data).map((e: any) => ({
                      value: e.name, label: `${e.name} - ${e.department || dept} (${e.employee_number})`,
                      employee_number: e.employee_number,
                    }))
                    setEmployees(emps)
                    setTrainerEmployees(emps)
                    setLeaveCounts(countLeave(res.data))
                    const map: Record<string, string> = {}
                    const dmap: Record<string, string> = {}
                    emps.forEach((e: any) => { map[e.value] = e.employee_number; dmap[e.value] = e.department || dept })
                    setNameToNumberMap(map)
                    setNameToDeptMap(dmap)
                    // 自动填入受训部门
                    form.setFieldsValue({ trainee_departments: [dept] })
                    message.info(`已加载「${dept}」${emps.length} 名员工`)
                  } catch { message.error('加载员工失败') }
                }}
              />
            </Form.Item>

            <Form.Item
              name="subject"
              label="培训主题"
              rules={[{ required: true, message: '请填写培训主题' }]}
              className="md:col-span-2"
            >
              <Input placeholder="请输入培训主题，如：安全生产规范培训" />
            </Form.Item>

            {/* 双模式：面授/自学分别选择日期时间；单模式：多时段选择 */}
            {isDualMode ? (
              <div className="md:col-span-2 space-y-2">
                <Space className="w-full" align="start" wrap>
                  <Form.Item
                    name="face_date"
                    label="面授日期"
                    rules={[{ required: true, message: '请选择面授日期' }]}
                    style={{ marginBottom: 0 }}
                  >
                    <DatePicker placeholder="选择面授日期" style={{ width: 160 }} />
                  </Form.Item>
                  <Form.Item
                    name="face_time"
                    label="面授时间"
                    rules={[{ required: true, message: '请选择面授时间' }]}
                    style={{ marginBottom: 0 }}
                  >
                    <TimePicker.RangePicker format="HH:mm" style={{ width: 200 }} />
                  </Form.Item>
                </Space>
                <Space className="w-full" align="start" wrap>
                  <Form.Item
                    name="self_date"
                    label="自学日期"
                    rules={[{ required: true, message: '请选择自学日期' }]}
                    style={{ marginBottom: 0 }}
                  >
                    <DatePicker placeholder="选择自学日期" style={{ width: 160 }} />
                  </Form.Item>
                </Space>
                <p className="text-xs text-gray-400">面授+自学 / 自学+面授：面授选择日期时间，自学只选日期，课时按面授时间计算</p>
              </div>
            ) : (
              <Form.List name="time_slots" initialValue={[{ date: null, time: [dayjs('08:00', 'HH:mm'), dayjs('12:00', 'HH:mm')] }]}>
                {(fields, { add, remove }) => (
                  <div className="md:col-span-2 space-y-2">
                    {fields.map(({ key, name }, index) => (
                      <Space key={key} className="w-full" align="start" wrap>
                        <Form.Item
                          name={[name, 'date']}
                          label={fields.length > 1 ? `时段${index + 1}日期` : '培训日期'}
                          rules={[{ required: true, message: '请选择日期' }]}
                          style={{ marginBottom: 0 }}
                        >
                          <DatePicker placeholder="选择日期" style={{ width: 160 }} />
                        </Form.Item>
                        {/* 自学没有固定培训时间，不显示时间选择器 */}
                        {!isSelfStudy && (
                          <Form.Item
                            name={[name, 'time']}
                            label={fields.length > 1 ? `时段${index + 1}时间` : '培训时间'}
                            rules={[{ required: true, message: '请选择时间' }]}
                            style={{ marginBottom: 0 }}
                          >
                            <TimePicker.RangePicker format="HH:mm" style={{ width: 200 }} />
                          </Form.Item>
                        )}
                        {fields.length > 1 && (
                          <Tooltip title="删除该时段">
                            <Button
                              type="text"
                              aria-label="删除该时段"
                              icon={<MinusCircleOutlined />}
                              onClick={() => remove(name)}
                              style={{ marginTop: 30 }}
                              danger
                            />
                          </Tooltip>
                        )}
                      </Space>
                    ))}
                    <Button
                      type="dashed"
                      onClick={() => add({ date: null, time: [dayjs('09:00', 'HH:mm'), dayjs('10:00', 'HH:mm')] })}
                      icon={<PlusOutlined />}
                      block
                    >
                      添加时段
                    </Button>
                  </div>
                )}
              </Form.List>
            )}

            <Form.Item name="location" label="培训地点">
              <Input placeholder="请输入培训地点" />
            </Form.Item>

            <Form.Item
              label="培训师"
              extra={isSelfStudy
                ? '自学没有授课人：导出的通知、效果评估表上这一格写「—」，这里选了也不印；选了的人仍不计入应出席人员'
                : '授课人是来讲课的，不是学员：不计入应出席人员，不出现在签到表上'}
            >
              <div className="flex gap-2">
                <Select
                  showSearch
                  placeholder="选择部门"
                  options={departments}
                  value={trainerDept}
                  onChange={(v) => loadTrainerEmployees(v)}
                  allowClear
                  className="flex-1"
                />
                <Form.Item name="trainer" noStyle>
                  <Select
                    showSearch
                    placeholder="选择人员"
                    options={trainerEmployees}
                    disabled={!trainerDept}
                    allowClear
                    className="flex-1"
                    filterOption={(input, option) =>
                      (option?.label ?? '').toLowerCase().includes(input.toLowerCase())
                    }
                    // Form.Item 先把新值写进表单再调到这里：上一任授课人取渲染时的值
                    onChange={(v) => applyTrainerChange(v, trainerWatch)}
                  />
                </Form.Item>
              </div>
            </Form.Item>

            <Form.Item name="training_method" label="培训方式">
              <Select
                showSearch
                placeholder="选择培训方式"
                options={TRAINING_METHODS}
                className="w-full"
                onChange={() => {}}
              />
            </Form.Item>

            <Form.Item name="assessment_method" label="考核方式">
              <Select
                showSearch
                placeholder="选择考核方式"
                options={ASSESSMENT_METHODS}
                className="w-full"
              />
            </Form.Item>

            {assessmentMethodWatch && (
              <Form.Item label="生成考核材料">
                <Space>
                  {assessmentMethodWatch === '笔试' ? (
                    <Button icon={<RobotOutlined />} onClick={handleGenerateAssessment}>
                      生成笔试试卷
                    </Button>
                  ) : (
                    <span className="text-[13px] text-[var(--color-steel)]">
                      <FormOutlined /> 问答考核请使用下方「考核矩阵」选题并录入成绩
                    </span>
                  )}
                </Space>
              </Form.Item>
            )}

            <Form.Item name="issuer_department" label="落款部门">
              <Select
                showSearch
                placeholder="默认为主办部门"
                options={departments}
                allowClear
                className="w-full"
              />
            </Form.Item>

            <Form.Item name="content" label="培训内容" className="md:col-span-2">
              <Input.TextArea rows={3} placeholder="请输入培训内容" />
            </Form.Item>
          </div>

          <Form.Item
            name="trainee_departments"
            label="培训人员（受训部门）"
          >
            <Select
              mode="multiple"
              placeholder="选择受训部门（可多选）"
              options={traineeDeptOptions}
              className="w-full"
              onChange={(value: string[]) => loadEmployees(value)}
            />
          </Form.Item>

          {traineeDepts.includes('厂级') && (
            <>
              <Alert
                className="mb-4"
                type="info"
                showIcon
                title="厂级培训按两级开展：本次导出为一级培训材料（发起部门与勾选部门全员 + 勾选的角色，按工号去重，授课人不进名单）；其余部门由参加一级培训的角色人回部门转训，转训名单在年度培训计划的厂级板块培训执行页登记。"
                action={
                  <Link href={factoryPlanId ? `/hr/training/annual-plan?id=${encodeURIComponent(factoryPlanId)}` : '/hr/training/annual-plan'}>
                    <Button size="small">去厂级板块</Button>
                  </Link>
                }
              />
              {factoryBatchLink.status === 'linked' && factoryBatchLink.batch && (
                <Alert
                  className="mb-4"
                  type="success"
                  showIcon
                  title={`名单取自本条计划在「培训执行」发起的批次：主办部门「${factoryBatchLink.batch.initiator_department}」一级培训参训人员 ${(factoryBatchLink.batch.level1_roster || []).length} 人${factoryBatchLink.batch.level1_extras?.length ? `（含手动补充 ${factoryBatchLink.batch.level1_extras.length} 人）` : ''}${factoryBatchLink.batch.lecturers?.length ? `；授课人 ${factoryBatchLink.batch.lecturers.map((l) => l.name).join('、')} 不是学员，不在名单里` : ''}。调整下方勾选会按批次同一口径重新合成。`}
                />
              )}
              {factoryBatchLink.status !== 'linked' && !deptValue && (
                <Alert
                  className="mb-4"
                  type="warning"
                  showIcon
                  title={
                    factoryBatchLink.status === 'failed'
                      ? '读取本条计划的培训执行批次失败：请先选择主办部门（发起部门），系统按规则合成一级名单。'
                      : factoryBatchLink.status === 'none' && factoryPlanItemId
                        ? '本条计划还没有在「培训执行」里发起执行：请先选择主办部门（发起部门），系统按规则合成一级名单。建议先到年度培训计划厂级板块发起执行，让通知名单与二级转训登记用同一份一级名单。'
                        : '请先选择主办部门（发起部门），系统按规则合成一级培训名单。'
                  }
                />
              )}
              <Form.Item
                name="include_roles"
                label="一级名单带出的角色"
                initialValue={['一级培训师', '部门负责人', '安全员']}
                className="mb-4"
              >
                <Checkbox.Group
                  options={['一级培训师', '部门负责人', '安全员'].map((r) => ({ label: r, value: r }))}
                  onChange={() => {
                    const depts: string[] = form.getFieldValue('trainee_departments') || []
                    if (depts.includes('厂级')) loadEmployees(depts)
                  }}
                />
              </Form.Item>
              <Form.Item
                name="level1_all_departments"
                label="全员参加一级培训的部门（其余部门走二级转训）"
                tooltip="已预勾「无在职一级培训师」的部门（无法开展二级转训），可手动调整；调整后名单自动重新合成"
              >
                <Select
                  mode="multiple"
                  showSearch
                  optionFilterProp="label"
                  loading={level1Loading}
                  placeholder="选择全员集中参加一级培训的部门"
                  options={factoryDeptOptions.map((d) => ({
                    label: level1Suggestions.includes(d.value) ? `${d.label}（建议）` : d.label,
                    value: d.value,
                  }))}
                  className="w-full"
                  onChange={() => {
                    // 勾选变化 → 一级名单需要重新合成
                    const depts: string[] = form.getFieldValue('trainee_departments') || []
                    if (depts.includes('厂级')) loadEmployees(depts)
                  }}
                />
              </Form.Item>
            </>
          )}

          <Form.Item
            name="variety_filter"
            label="品种关键词筛选（可选，多选）"
          >
            <Select
              mode="multiple"
              showSearch
              placeholder="选择品种关键词，未命中的员工自动屏蔽"
              options={(varieties || []).map(v => ({ label: v, value: v }))}
              className="w-full"
              allowClear
              filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())}
              onChange={(vals: string[]) => {
                // 品种关键词筛选：体现品种/兼任品种命中关键词即保留，未命中自动屏蔽
                const filtered = allDeptEmployees.filter((e: any) =>
                  vals.length === 0 || vals.some((v: string) =>
                    (e.variety || '').includes(v) || (e.concurrent_variety || '').includes(v)
                  )
                )
                // 按「姓名+工号」复合键去重后回填（与下拉 option value 一致，同名不同工号各自成行）
                const dedupeKey = (e: any) => `${e.name}::${e.employee_number || ''}`
                const names = Array.from(new Map(filtered.map((e: any) => [dedupeKey(e), e])).values())
                  .map((e: any) => dedupeKey(e))
                form.setFieldsValue({
                  employee_names: withoutTrainer(names, form.getFieldValue('trainer')),
                  variety_filter: vals,
                })
                // 请假人数按「拉取的人员」归口（2026-12-18 用户口径）：品种筛选收窄后，
                // 病假/产假/事假人数只在命中品种关键词的人里数（跨部门去重），清空筛选恢复部门口径
                setLeaveCounts(countLeaveScoped(Object.values(fullRosterRef.current).flat(), vals))
              }}
            />
          </Form.Item>

          <Form.Item
            name="employee_names"
            label={`应出席受训人员（${(watchedNames || []).length}人）`}
            extra="授课人不是学员：这里不列、也勾不回来"
          >
            <Select
              mode="multiple"
              placeholder="选择应出席受训人员"
              // 与授课人同名的人置灰并标出来，不能再勾回应出席
              options={employees.map((o) =>
                trainerNames.has(nameOfKey(o.value)) ? { ...o, disabled: true, label: `${o.label}（授课人）` } : o,
              )}
              className="w-full"
            />
          </Form.Item>
          {previewNames.length > 0 && (
            <p className="text-gray-500 text-sm -mt-4 mb-4">
              已选 {previewNames.length} 人
              {previewNames.length > signInPageSize && (
                <span>，签到表将分为 {Math.ceil(previewNames.length / signInPageSize)} 页</span>
              )}
            </p>
          )}

          <Form.Item>
            <Space wrap>
              <Button
                type="primary"
                icon={<DownloadOutlined />}
                onClick={handleExportWord}
                loading={submittingWord}
              >
                导出培训通知
              </Button>
              <Button
                icon={<FileExcelOutlined />}
                onClick={handleExportExcel}
                loading={submittingExcel}
              >
                导出签到表
              </Button>
              <Button
                icon={<FileTextOutlined />}
                onClick={handleExportEvaluation}
                loading={submittingEval}
              >
                导出效果评估表
              </Button>
              <Button
                icon={<FormOutlined />}
                onClick={() => {
                  if (!subjectValue) return message.warning('请先填写培训主题')
                  if (previewNames.length === 0) return message.warning('请先选择出席受训人员')
                  setScoreModalOpen(true)
                }}
              >
                导出成绩单
              </Button>
              {/* 问答考核的台账走考核矩阵「同步到台账」（带考核成绩），通用按钮置灰防重复写 */}
              <Tooltip
                title={assessmentMethodWatch === '问答'
                  ? '问答考核请使用下方考核矩阵的「同步到台账」，台账会带上考核成绩'
                  : undefined}
              >
                <Button
                  type="default"
                  icon={<BookOutlined />}
                  onClick={handleAddToLedger}
                  loading={addingToLedger}
                  disabled={assessmentMethodWatch === '问答'}
                >
                  添加到培训台账
                </Button>
              </Tooltip>
            </Space>
          </Form.Item>
        </Form>
      </Card>

      {/* 实操考核矩阵：考核方式选"问答"后出现 */}
      {assessmentMethodWatch === '问答' && subjectValue && deptValue && (
        <Card title="考核矩阵（选题 → 录成绩 → 同步台账）" className="mt-4">
          <AssessmentFlow
            subject={subjectValue}
            department={docDepartment(traineeDepts, deptValue)}
            trainingDate={
              firstSlotDate ? firstSlotDate.format('YYYY-MM-DD') : ''
            }
            trainingMethod={trainingMethodWatch || ''}
            trainer={trainerWatch}
            trainees={previewNames.map((key) => ({ key, name: nameOfKey(key), number: nameToNumberMap[key] }))}
            // 厂级培训：建考核场次时把培训对象这句存下来，考核矩阵和考核历史导出记录表/评估表照它写
            traineeTarget={traineeDepts.includes('厂级') ? previewTraineeText : undefined}
            // 厂级培训：培训执行批次上设置过的考核题目带过来，和一级材料上印的是同一套题
            presetQuestions={
              traineeDepts.includes('厂级') ? factoryBatchLink.batch?.assessment_questions : undefined
            }
          />
        </Card>
      )}

      {/* Print preview area */}
      {hasBasicInfo && (
        <div id="print-area" className="space-y-6">
          {/* 培训通知预览 — 匹配 Word 模板布局 */}
          <Card>
            <div className="max-w-4xl mx-auto text-sm leading-relaxed">
              {/* 公司抬头 */}
              <div className="text-center mb-4">
                <p className="text-base font-bold">丽珠集团福州福兴医药有限公司</p>
                <p className="text-xs font-bold">LIVZON GROUP FUZHOU FUXING PHARMACEUTICAL CO., LTD.</p>
                <p className="text-xl font-bold mt-2">培训通知书</p>
                <p className="text-sm font-bold">Training Notification Form</p>
                <p className="text-xs mt-1 text-gray-500">
                  附件10/Annex 10&nbsp;&nbsp;SOP.01.1102.017
                </p>
              </div>

              {/* 信息表 — 匹配模板 */}
              <table className="w-full border-collapse border border-gray-700 text-center" style={{ tableLayout: 'fixed' }}>
                <colgroup>
                  <col style={{ width: '18%' }} />
                  <col style={{ width: '32%' }} />
                  <col style={{ width: '15%' }} />
                  <col style={{ width: '35%' }} />
                </colgroup>
                <tbody>
                  {/* 培训内容 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                      培训内容<br /><span className="text-xs font-normal">Training content</span>
                    </td>
                    <td className="border border-gray-700 p-2" colSpan={3}>
                      {topicStr || '___'}
                    </td>
                  </tr>
                  {/* 培训日期 + 课时 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                      培训日期<br /><span className="text-xs font-normal">Training date</span>
                    </td>
                    <td className="border border-gray-700 p-2">{dateStr}</td>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50">课时<br /><span className="text-xs font-normal">Hours</span></td>
                    <td className="border border-gray-700 p-2">{evalHours || '___'}</td>
                  </tr>
                  {/* 培训方式 + 授课人 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                      培训方式<br /><span className="text-xs font-normal">Training method</span>
                    </td>
                    <td className="border border-gray-700 p-2">{trainingMethodValue || '___'}</td>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50">授课人<br /><span className="text-xs font-normal">Trainer</span></td>
                    <td className="border border-gray-700 p-2">{trainerText || '___'}</td>
                  </tr>
                  {/* 培训对象 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                      培训对象<br /><span className="text-xs font-normal">Trainees</span>
                    </td>
                    <td className="border border-gray-700 p-2" colSpan={3}>
                      {previewTraineeText}
                    </td>
                  </tr>
                  {/* 培训地点 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                      培训地点<br /><span className="text-xs font-normal">Training place</span>
                    </td>
                    <td className="border border-gray-700 p-2" colSpan={3}>
                      {locationValue || '___'}
                    </td>
                  </tr>
                  {/* 考核方式 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                      考核方式<br /><span className="text-xs font-normal">Assessment way</span>
                    </td>
                    <td className="border border-gray-700 p-2" colSpan={3}>
                      {assessmentMethodValue || '___'}
                    </td>
                  </tr>
                  {/* 注意事项 */}
                  <tr>
                    <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '60px' }}>
                      注意事项<br /><span className="text-xs font-normal">Precautions</span>
                    </td>
                    <td className="border border-gray-700 p-2 text-left text-xs" colSpan={3}>
                      1. 请培训人员自带笔记本、笔，做好笔记。<br />
                      2. 请部门安排好参训人员的工作时间，做到培训工作两不误。<br />
                      3. 不得无故缺席、迟到，到场签到，有特殊情况须提前请假。
                    </td>
                  </tr>
                </tbody>
              </table>

              {/* 底部签发：落款日期留空，签发日期由员工手写 */}
              <div className="flex justify-between items-end mt-4 text-sm px-2">
                <p>
                  部门/Dept：<span className="border-b border-gray-800 px-4 min-w-[100px] inline-block">{issuerValue || '___'}</span>
                  &nbsp;&nbsp;&nbsp;&nbsp;签发人/Issued by：<span className="border-b border-gray-800 px-4 min-w-[80px] inline-block"></span>
                </p>
                <p>
                  <span className="border-b border-gray-800 px-2 inline-block text-center min-w-[60px]">____</span>年
                  <span className="border-b border-gray-800 px-2 inline-block text-center min-w-[30px]">__</span>月
                  <span className="border-b border-gray-800 px-2 inline-block text-center min-w-[30px]">__</span>日
                </p>
              </div>
            </div>
          </Card>

          {/* 签到表预览 — 匹配 Word 模板布局 */}
          {signInPages.map((pageNames, pageIdx) => {
            const totalPages = signInPages.length
            return (
              <Card key={pageIdx} className="mt-6 print:break-before-page">
                <div className="max-w-4xl mx-auto text-sm leading-relaxed">
                  {/* 公司抬头 — 匹配模板页眉 */}
                  <div className="text-center mb-4">
                    <p className="text-base font-bold">丽珠集团福州福兴医药有限公司</p>
                    <p className="text-xs font-bold">LIVZON GROUP FUZHOU FUXING PHARMACEUTICAL CO., LTD.</p>
                    <p className="text-xl font-bold mt-2">员工培训签到表</p>
                    <p className="text-sm font-bold">Employee Training Attendance Form</p>
                    <p className="text-xs mt-1 text-gray-500">
                      附件5/Annex 5&nbsp;&nbsp;SOP.01.1102.017（1/1）&nbsp;&nbsp;&nbsp;&nbsp;
                      第 {pageIdx + 1} 页 / page，共 {totalPages} 页 / in total
                    </p>
                  </div>

                  {/* 信息表 — 匹配模板 Table */}
                  <table className="w-full border-collapse border border-gray-700 text-center" style={{ tableLayout: 'fixed' }}>
                    <colgroup>
                      <col style={{ width: '20%' }} />
                      <col style={{ width: '31%' }} />
                      <col style={{ width: '18%' }} />
                      <col style={{ width: '31%' }} />
                    </colgroup>
                    <tbody>
                      {/* Row 1: 培训内容 */}
                      <tr>
                        <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                          培训内容<br /><span className="text-xs font-normal">Training content</span>
                        </td>
                        <td className="border border-gray-700 p-2" colSpan={3}>
                          {topicStr || '___'}
                        </td>
                      </tr>
                      {/* Row 2: 培训对象 + 培训方式 */}
                      <tr>
                        <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                          培训对象<br /><span className="text-xs font-normal">Trainees</span>
                        </td>
                        <td className="border border-gray-700 p-2">
                          {previewTraineeText}
                        </td>
                        <td className="border border-gray-700 p-2 font-bold bg-gray-50">
                          培训方式<br /><span className="text-xs font-normal">Training method</span>
                        </td>
                        <td className="border border-gray-700 p-2">
                          {trainingMethodValue || '___'}
                        </td>
                      </tr>
                      {/* Row 3: 培训课时 + 考核方式 */}
                      <tr>
                        <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                          培训课时<br /><span className="text-xs font-normal">Training hours</span>
                        </td>
                        <td className="border border-gray-700 p-2">
                          {evalHours || '___'}
                        </td>
                        <td className="border border-gray-700 p-2 font-bold bg-gray-50">
                          考核方式<br /><span className="text-xs font-normal">Assessment method</span>
                        </td>
                        <td className="border border-gray-700 p-2">
                          {assessmentMethodValue || '___'}
                        </td>
                      </tr>
                      {/* Row 4: 培训日期 */}
                      <tr>
                        <td className="border border-gray-700 p-2 font-bold bg-gray-50" style={{ height: '40px' }}>
                          培训日期<br /><span className="text-xs font-normal">Training date</span>
                        </td>
                        <td className="border border-gray-700 p-2" colSpan={3}>
                          {dateStr || '****.**.**'}
                        </td>
                      </tr>
                      {/* Row 5: 表头 */}
                      <tr className="bg-gray-100 font-bold">
                        <td className="border border-gray-700 p-2" style={{ height: '36px' }}>
                          姓名<br /><span className="text-xs">Name</span>
                        </td>
                        <td className="border border-gray-700 p-2" colSpan={2}>
                          部门<br /><span className="text-xs">Dept.</span>
                        </td>
                        <td className="border border-gray-700 p-2">
                          签名+日期<br /><span className="text-xs">Signature + date</span>
                        </td>
                      </tr>
                        {/* Employee rows */}
                        {Array.from({ length: signInPageSize }).map((_, ri) => (
                        <tr key={ri} style={{ height: '28px' }}>
                          <td className="border border-gray-400 p-1 text-center">
                            {pageNames[ri] ? nameOfKey(pageNames[ri]) : ''}
                          </td>
                          <td className="border border-gray-400 p-1 text-center" colSpan={2}>
                            {pageNames[ri] ? (nameToDeptMap[pageNames[ri]] || traineeDepts[0] || deptValue) : ''}
                          </td>
                          <td className="border border-gray-400 p-1"></td>
                        </tr>
                      ))}
                      {/* Footer: 培训师签名 — 仅最后一页显示 */}
                      {pageIdx === totalPages - 1 && (
                        <>
                          <tr>
                            <td className="border border-gray-700 p-2 font-bold bg-gray-50" colSpan={2} style={{ height: '40px' }}>
                              培训师/培训组织者 签名/日期<br /><span className="text-xs font-normal">Trainer/training organizer&apos;s signature/date</span>
                            </td>
                            <td className="border border-gray-700 p-2" colSpan={2}></td>
                          </tr>
                          <tr>
                            <td className="border border-gray-400 p-2" colSpan={2}></td>
                            <td className="border border-gray-400 p-2" colSpan={2}></td>
                          </tr>
                        </>
                      )}
                    </tbody>
                  </table>

                  {/* 页码指示 */}
                  {totalPages > 1 && (
                    <p className="text-center text-xs text-gray-400 mt-2">
                      — 第 {pageIdx + 1} / {totalPages} 页 —
                    </p>
                  )}
                </div>
              </Card>
            )
          })}

          <Card className="mt-6">
            <EvaluationPreview
              topicStr={topicStr} dateStr={dateStr}
              trainingMethodValue={trainingMethodValue} trainerValue={trainerText}
              assessmentMethodValue={assessmentMethodValue} deptValue={deptValue}
              traineeDepts={traineeDepts} previewNames={previewNames}
              // 厂级培训：预览的培训对象与导出同一句（其余培训沿用受训部门）
              traineeText={traineeDepts.includes('厂级') ? previewTraineeText : undefined}
              evalDurationHours={evalDurationHours}
              sickLeave={leaveCounts.sick} maternityLeave={leaveCounts.maternity}
              personalLeave={leaveCounts.personal}
              stats={evalStats} onChange={setEvalStats} issue={evalIssue}
            />
          </Card>
        </div>
      )}

      {!hasBasicInfo && (
        <div className="flex flex-col items-center justify-center py-20 text-gray-400">
          <BellOutlined className="text-5xl mb-4" />
          <p>填写主办部门、培训日期和培训主题后预览培训通知、签到表和效果评估表</p>
        </div>
      )}

      {/* 生成考核材料 Modal */}
      <Modal
        title={assessmentMethodWatch === '笔试' ? '生成笔试试卷' : '生成问答实操'}
        open={assessmentModalOpen}
        footer={null}
        mask={{ closable: false }}
        onCancel={guardCloseAssessment}
        width={900}
      >
        <div className="space-y-4">
          {/* 未生成考题时：上传区 / 题库选题 */}
          {!assessmentQuestions && (
            <>
              <p className="text-gray-500">
                {assessmentMethodWatch === '笔试'
                  ? '上传培训材料文件（支持 .docx / .txt），AI 自动生成考题；或从题库直接选题。'
                  : '请从题库直接选题。'}
              </p>
              <Space wrap>
                {assessmentMethodWatch === '笔试' && (
                  <Upload accept=".docx,.txt" maxCount={1} beforeUpload={(file) => { setAssessmentFile(file); return false }} onRemove={() => setAssessmentFile(null)}>
                    <Button icon={<UploadOutlined />}>选择文件</Button>
                  </Upload>
                )}
                <Button icon={<SearchOutlined />} loading={loadingBank} onClick={async () => {
                  setLoadingBank(true)
                  try {
                    const d = await fetchQuestionBank({ page_size: 500 })
                    setBankQuestions(d.data || [])
                  } catch { message.error('加载题库失败') }
                  finally { setLoadingBank(false) }
                }}>从题库选题</Button>
              </Space>
              {assessmentMethodWatch === '笔试' && assessmentFile && (
                <p className="text-sm text-green-600">已选择：{assessmentFile.name}</p>
              )}
              {assessmentMethodWatch === '笔试' && (
                <Button type="primary" loading={generatingAssessment} onClick={handleAssessmentFileUpload} disabled={!assessmentFile}>
                  AI 开始生成
                </Button>
              )}

              {/* 题库列表 */}
              {bankQuestions.length > 0 && (
                <div className="border rounded p-3 max-h-80 overflow-y-auto">
                  <div className="flex items-center justify-between mb-2">
                    <span className="font-bold">题库 (共{bankQuestions.length}题，已选{selectedBankIds.size}题)</span>
                    <Space>
                      <Button size="small" onClick={() => setSelectedBankIds(new Set(bankQuestions.map((q: any) => q.id)))}>全部</Button>
                      <Button size="small" onClick={() => setSelectedBankIds(new Set())}>清空</Button>
                      {(() => {
                        const filtered = bankQuestions.filter((q: any) => {
                          if (!bankSearch) return true
                          const kw = bankSearch.toLowerCase()
                          return (q.file_no || '').toLowerCase().includes(kw) || (q.question || '').toLowerCase().includes(kw)
                        })
                        const start = (bankPage - 1) * BANK_PAGE_SIZE
                        const pageItems = filtered.slice(start, start + BANK_PAGE_SIZE)
                        const pageIds = new Set(pageItems.map((q: any) => q.id))
                        const allPageSelected = pageItems.length > 0 && pageItems.every((q: any) => selectedBankIds.has(q.id))
                        return (<Button size="small" onClick={() => {
                          const next = new Set(selectedBankIds)
                          if (allPageSelected) { for (const id of pageIds) next.delete(id) }
                          else { for (const id of pageIds) next.add(id) }
                          setSelectedBankIds(next)
                        }}>{allPageSelected ? '取消本页' : '本页全选'}</Button>)
                      })()}
                      <Button type="primary" size="small" disabled={selectedBankIds.size === 0} onClick={() => {
                        const selected = bankQuestions.filter((q: any) => selectedBankIds.has(q.id))
                        const questions = selected.map((q: any) => ({
                          file_no: q.file_no || '',
                          question: q.question || '',
                          answer: q.answer || '',
                          score: q.score || 10,
                        }))
                        const totalScore = questions.reduce((s: number, q: any) => s + (q.score || 0), 0)
                        setAssessmentQuestions({ questions, total_score: totalScore, title: '题库选题' })
                        setBankQuestions([])
                        setSelectedBankIds(new Set())
                        setBankSearch('')
                      }}>确认选题 ({selectedBankIds.size}题)</Button>
                    </Space>
                  </div>
                  <Input prefix={<SearchOutlined />} placeholder="搜索题目或文件编号" size="small" className="mb-2"
                    value={bankSearch} onChange={e => { setBankSearch(e.target.value); setBankPage(1) }} allowClear />
                  {(() => {
                    const filtered = bankQuestions.filter((q: any) => {
                      if (!bankSearch) return true
                      const kw = bankSearch.toLowerCase()
                      return (q.file_no || '').toLowerCase().includes(kw) || (q.question || '').toLowerCase().includes(kw)
                    })
                    const totalPages = Math.ceil(filtered.length / BANK_PAGE_SIZE)
                    const start = (bankPage - 1) * BANK_PAGE_SIZE
                    const pageItems = filtered.slice(start, start + BANK_PAGE_SIZE)
                    return (<>
                      {pageItems.map((q: any) => (
                        <div key={q.id} className={`flex items-center gap-2 py-1 px-2 cursor-pointer rounded ${selectedBankIds.has(q.id) ? 'bg-blue-50' : ''}`}
                          onClick={() => {
                            const next = new Set(selectedBankIds)
                            if (next.has(q.id)) next.delete(q.id)
                            else next.add(q.id)
                            setSelectedBankIds(next)
                          }}>
                          <input type="checkbox" checked={selectedBankIds.has(q.id)} readOnly className="shrink-0" />
                          <span className="text-xs text-gray-400 w-16 truncate">{q.file_no || '-'}</span>
                          <span className="text-sm flex-1 truncate">{q.question}</span>
                          <Tag color="green" className="text-xs">{q.score || 10}分</Tag>
                        </div>
                      ))}
                      {totalPages > 1 && (
                        <div className="flex justify-center items-center gap-2 pt-2 border-t mt-2">
                          <Button size="small" disabled={bankPage <= 1} onClick={() => setBankPage(p => p - 1)}>上一页</Button>
                          <span className="text-sm text-gray-500">{bankPage} / {totalPages} (共{filtered.length}题)</span>
                          <Button size="small" disabled={bankPage >= totalPages} onClick={() => setBankPage(p => p + 1)}>下一页</Button>
                        </div>
                      )}
                    </>)
                  })()}
                </div>
              )}
            </>
          )}

          {/* 生成后：题目预览 + 学员评分表 */}
          {assessmentQuestions && (
            <>
              <div className="border rounded p-4 max-h-64 overflow-y-auto">
                <h3 className="font-bold mb-2">
                  考题 (共{assessmentQuestions.questions?.length || 0}题，满分{assessmentQuestions.total_score || 100}分)
                </h3>
                {(assessmentQuestions.questions || []).map((q: any, i: number) => (
                  <div key={i} className="mb-2 border-b pb-1 text-sm">
                    <span className="font-medium">{i + 1}. </span>
                    <span>{q.question || q.content}</span>
                    {q.answer && <span className="text-green-600 ml-2">(答案：{q.answer})</span>}
                  </div>
                ))}
            </div>

            {/* 学员评分区 */}
            {assessmentQuestions && (() => {
              const traineeNames: string[] = form.getFieldValue('employee_names') || []
              const maxScore = (assessmentQuestions.questions || []).reduce((s: number, q: any) => s + (q.score || 10), 0)
              return traineeNames.length > 0 ? (
                <div className="border rounded p-4">
                  <h3 className="font-bold mb-1">学员评分 (满分{maxScore}分，点击题号标记错题)</h3>
                  <p className="text-xs text-gray-400 mb-3">默认全对满分，点击题号变红即为错题，自动扣分</p>
                  {(() => {
                    const questions = assessmentQuestions.questions || []
                    const totalPages = Math.ceil(traineeNames.length / TRAINEE_PAGE_SIZE)
                    const start = (traineePage - 1) * TRAINEE_PAGE_SIZE
                    const pageNames = traineeNames.slice(start, start + TRAINEE_PAGE_SIZE)
                    return (<>
                      <div className="overflow-x-auto">
                        <table className="w-full text-sm border-collapse">
                          <thead>
                            <tr className="bg-gray-50">
                              <th className="border px-2 py-1 text-left">学员</th>
                              {questions.map((q: any, qi: number) => (
                                <th key={qi} className="border px-1 py-1 text-center w-10" title={q.question}>{qi + 1}</th>
                              ))}
                              <th className="border px-2 py-1 text-center w-14">得分</th>
                            </tr>
                          </thead>
                          <tbody>
                            {pageNames.map((name: string) => {
                              const data = traineeScoreMap[name] || { wrongIndices: [], score: maxScore }
                              const computedScore = maxScore - data.wrongIndices.reduce((s: number, i: number) => s + (questions[i]?.score || 10), 0)
                              return (
                                <tr key={name}>
                                  <td className="border px-2 py-1 font-medium whitespace-nowrap">{nameOfKey(name)}</td>
                                  {questions.map((q: any, qi: number) => {
                                    const isWrong = data.wrongIndices.includes(qi)
                                    return (
                                      <td key={qi} className="border px-1 py-1 text-center">
                                        <span className={`inline-flex items-center justify-center w-6 h-6 rounded-full text-xs cursor-pointer font-bold select-none ${isWrong ? 'bg-red-100 text-red-600' : 'bg-green-100 text-green-600'}`}
                                          onClick={() => {
                                            const cur = traineeScoreMap[name] || { wrongIndices: [], score: maxScore }
                                            const idx = cur.wrongIndices.indexOf(qi)
                                            const newWrong = idx >= 0 ? cur.wrongIndices.filter((i: number) => i !== qi) : [...cur.wrongIndices, qi].sort((a: number, b: number) => a - b)
                                            setTraineeScoreMap(prev => ({ ...prev, [name]: { ...cur, wrongIndices: newWrong, score: 0 } }))
                                          }} title={isWrong ? '点击取消错题' : '点击标记错题'}>
                                          {isWrong ? '✗' : '✓'}
                                        </span>
                                      </td>
                                    )
                                  })}
                                  <td className="border px-2 py-1 text-center font-bold">
                                    <span className={computedScore < maxScore * 0.6 ? 'text-red-500' : 'text-green-600'}>{computedScore}</span>
                                  </td>
                                </tr>
                              )
                            })}
                          </tbody>
                        </table>
                      </div>
                      {totalPages > 1 && (
                        <div className="flex justify-center items-center gap-2 pt-2">
                          <Button size="small" disabled={traineePage <= 1} onClick={() => setTraineePage(p => p - 1)}>上一页</Button>
                          <span className="text-sm text-gray-500">{traineePage} / {totalPages} (共{traineeNames.length}人)</span>
                          <Button size="small" disabled={traineePage >= totalPages} onClick={() => setTraineePage(p => p + 1)}>下一页</Button>
                        </div>
                      )}
                    </>)
                  })()}
                </div>
              ) : null
            })()}

            {/* 底部操作 */}
            {assessmentQuestions && (
              <Space wrap className="w-full justify-end">
                <Button onClick={guardCloseAssessment}>关闭</Button>
                {assessmentMethodWatch === '笔试' && (
                  <Button loading={assessmentBusy} onClick={async () => {
                    setAssessmentBusy(true)
                    try {
                      const v = form.getFieldsValue()
                      const questions = (assessmentQuestions?.questions || []).map((q: any) => ({ type: q.type || 'choice', question: q.question || q.content || '', options: q.options || [], answer: q.answer || '', score: q.score || 5 }))
                      const counts: Record<string, number> = {}
                      questions.forEach((q: any) => { counts[q.type] = (counts[q.type] || 0) + 1 })
                      await saveExamPaper({ subject: [v.subject, v.content].filter(Boolean).join(' - ') || '笔试试卷', department: docDepartment(v.trainee_departments, v.department) || undefined, training_date: getTrainingDate(v), training_method: v.training_method, questions, full_score: assessmentQuestions?.total_score || 100, choice_count: counts.choice || 0, true_false_count: counts.true_false || 0, multi_choice_count: counts.multi_choice || 0, fill_blank_count: counts.fill_blank || 0 })
                      message.success('考卷已保存，可在资料下载中查看')
                    } catch (err: any) { message.error(err.message || '保存考卷失败') }
                    finally { setAssessmentBusy(false) }
                  }}>保存考卷</Button>
                )}
                <Button loading={assessmentBusy} onClick={async () => {
                  setAssessmentBusy(true)
                  const v = form.getFieldsValue()
                  const questions = (assessmentQuestions?.questions || []).map((q: any) => ({ file_no: q.file_no || '', question: q.question || q.content || '', answer: q.answer || '', score: q.score || 10 }))
                  const traineeNames = v.employee_names || []
                  const maxScore = questions.reduce((s: number, q: any) => s + (q.score || 0), 0)
                  const scores = traineeNames.map((name: string) => {
                    const data = traineeScoreMap[name] || { wrongIndices: [], score: maxScore }
                    return { name: nameOfKey(name), department: nameToDeptMap[name] || docDepartment(v.trainee_departments, v.department), wrong_questions: data.wrongIndices, total_score: maxScore - data.wrongIndices.reduce((s: number, i: number) => s + (questions[i]?.score || 0), 0) }
                  })
                  try {
                    const r = await exportScoreReport({
                      training_content: [v.subject, v.content].filter(Boolean).join(' - '),
                      training_date: getTrainingDate(v) || '',
                      training_department: docDepartment(v.trainee_departments, v.department),
                      scores_json: JSON.stringify(scores),
                    })
                    downloadBase64File(r.base64, r.filename)
                    message.success('成绩单已导出')
                  } catch (err: any) { message.error(err.message || '导出失败') }
                  finally { setAssessmentBusy(false) }
                }}>导出成绩单</Button>
                <Button type="primary" loading={assessmentBusy} onClick={async () => {
                  setAssessmentBusy(true)
                  const v = form.getFieldsValue()
                  const questions = (assessmentQuestions?.questions || []).map((q: any) => ({ file_no: q.file_no || '', question: q.question || q.content || '', answer: q.answer || '', score: q.score || 10 }))
                  const traineeNames = v.employee_names || []
                  const maxScore = questions.reduce((s: number, q: any) => s + (q.score || 0), 0)
                  const scores = traineeNames.map((name: string) => {
                    const data = traineeScoreMap[name] || { wrongIndices: [], score: maxScore }
                    const computed = maxScore - data.wrongIndices.reduce((s: number, i: number) => s + (questions[i]?.score || 0), 0)
                    return { name: nameOfKey(name), wrong_questions: data.wrongIndices, total_score: computed }
                  })
                  try {
                    const r = await exportQaRecordWithScores({
                      training_content: [v.subject, v.content].filter(Boolean).join(' - '),
                      training_date: getTrainingDate(v) || '',
                      training_method: v.training_method || '问答',
                      training_department: docDepartment(v.trainee_departments, v.department),
                        questions_json: JSON.stringify(questions),
                        trainee_names_json: JSON.stringify(traineeNames.map(nameOfKey)),
                      scores_json: JSON.stringify(scores),
                      // 厂级一级培训：培训对象与通知/签到/评估表同一句
                      ...factoryTargetField(v.trainee_departments, v),
                    })
                    downloadBase64File(r.base64, r.filename)
                    message.success('导出成功')
                  } catch (err: any) { message.error(err.message || '导出失败') }
                  finally { setAssessmentBusy(false) }
                }}>
                  导出实操记录表（含错题）
                </Button>
              </Space>
            )}
          </>
          )}
        </div>
      </Modal>

      {/* 成绩单导出弹窗 */}
      <Modal
        title="导出考核成绩单"
        open={scoreModalOpen}
        onCancel={() => setScoreModalOpen(false)}
        mask={{ closable: false }}
        width={500}
        footer={[
          <Button key="cancel" onClick={() => setScoreModalOpen(false)}>取消</Button>,
          <Button key="export" type="primary" loading={exportingScore} onClick={async () => {
            const scores = previewNames.map(name => ({
              name: nameOfKey(name),
              department: nameToDeptMap[name] || traineeDepts[0] || deptValue || '',
              score: scoreMap[name] || 0,
            }))
            setExportingScore(true)
            try {
              const r = await exportTrainingAssessmentScores({
                training_content: subjectValue,
                training_date: firstSlotDate ? firstSlotDate.format('YYYY-MM-DD') : '',
                department: traineeDepts.join('、') || deptValue || '',
                scores,
              })
              downloadBase64File(r.base64, r.filename)
              message.success('成绩单已导出')
            } catch { message.error('导出失败') }
            finally { setExportingScore(false) }
          }}>导出 Word</Button>,
        ]}
      >
        <p className="text-sm text-gray-500 mb-3">
          培训内容：{subjectValue}<br />
          培训部门：{traineeDepts.join('、') || deptValue}
        </p>
        <div style={{ maxHeight: 400, overflow: 'auto' }}>
          <table className="w-full border-collapse border border-gray-300 text-sm">
            <thead>
              <tr className="bg-gray-50">
                <th className="border p-2">序号</th>
                <th className="border p-2">姓名</th>
                <th className="border p-2">部门</th>
                <th className="border p-2">成绩</th>
              </tr>
            </thead>
            <tbody>
              {previewNames.map((name, idx) => (
                <tr key={idx}>
                  <td className="border p-2 text-center">{idx + 1}</td>
                  <td className="border p-2">{nameOfKey(name)}</td>
                  <td className="border p-2">{nameToDeptMap[name] || traineeDepts[0] || deptValue}</td>
                  <td className="border p-1">
                    <InputNumber min={0} max={100} size="small" className="w-full"
                      value={scoreMap[name]} onChange={v => setScoreMap(prev => ({ ...prev, [name]: v || 0 }))} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Modal>

      <style jsx global>{`
        @media print {
          body * {
            visibility: hidden;
          }
          #print-area,
          #print-area * {
            visibility: visible;
          }
          #print-area {
            position: absolute;
            left: 0;
            top: 0;
            width: 100%;
          }
          /* 评估表统计的工具条只在工作页面显示，打印/另存 PDF 时不带 */
          .eval-stats-editor {
            display: none !important;
          }
          .ant-card-head {
            border-bottom: 1px solid #000 !important;
          }
        }
      `}</style>
    </div>
  )
}
