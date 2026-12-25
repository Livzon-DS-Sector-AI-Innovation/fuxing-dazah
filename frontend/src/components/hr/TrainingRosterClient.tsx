'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, App, Button, DatePicker, Drawer, Form, Input, Modal, Select, Space, Table, Tabs, Tag, Tooltip, Upload,
} from 'antd'
import { DatabaseOutlined, DownloadOutlined, DragOutlined, EditOutlined, ImportOutlined, ReloadOutlined, SettingOutlined, TagsOutlined } from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import dayjs, { Dayjs } from 'dayjs'
import {
  createEmployeeClassification,
  fetchDepartmentsAction,
  fetchEmployeeClassifications,
  fetchTrainingRoster,
  fetchTrainingRosterEditOptions,
  fetchTrainingRosterFilterOptions,
  exportTrainingRoster,
  saveEmployeeTag,
  updateTrainingRosterEntry,
} from '@/actions/hr'
import type { TrainingRosterRow } from '@/actions/hr/employeeSync'
import { usePermission } from '@/hooks/usePermission'
import { useHasPermission, useUnsavedConfirm } from '@/hooks/hr'
import { usePermissionStore } from '@/stores/permission'
import { downloadBase64File, EMPLOYEE_STATUS_TAG_COLORS, classificationChipColors, ORPHAN_TAG_CHIP_COLOR, sortByTrainingDepartment } from '@/lib/hr'
import type { Department, EmployeeClassification, TrainingRosterFilterOptions, TrainingRosterFilters } from '@/types/hr'
import PageHeader from './PageHeader'
import { PageGuideButton } from './shared/PageGuideButton'
import RosterTagCell from './training-roster/RosterTagCell'
import ClassificationManagerDrawer from './training-roster/ClassificationManagerDrawer'
import RosterFollowSettingsDrawer from './training-roster/RosterFollowSettingsDrawer'
import RosterOrderDrawer from './training-roster/RosterOrderDrawer'
import { applyRosterColumnFilters, RosterFilterChips } from './training-roster/rosterColumnFilters'
import { VarietyPanel } from './varieties'
import { importRosterVarieties } from '@/lib/api/hr'

/** 固定选项（口径与员工档案表单一致） */
const FIXED_OPTIONS: Record<string, { value: string; label: string }[]> = {
  // 职类随新数据源值域（源表「职能分类」文本列）
  job_category: [
    { value: '生产', label: '生产' },
    { value: '生产辅助', label: '生产辅助' },
    { value: '职能管理', label: '职能管理' },
    { value: '研发', label: '研发' },
    { value: '后勤辅助', label: '后勤辅助' },
  ],
  education: [
    { value: '博士', label: '博士' }, { value: '硕士', label: '硕士' },
    { value: '本科', label: '本科' }, { value: '大专', label: '大专' },
    { value: '中专', label: '中专' }, { value: '中专/中技', label: '中专/中技' },
    { value: '高中', label: '高中' }, { value: '初中', label: '初中' },
    { value: '其他', label: '其他' },
  ],
  // 用工性质随新数据源值域（源表「员工性质」单选）
  status_category: [
    { value: '转正员工', label: '转正员工' },
    { value: '试用期', label: '试用期' },
    { value: '实习转试用', label: '实习转试用' },
    { value: '实习生', label: '实习生' },
    { value: '退休返聘', label: '退休返聘' },
  ],
  // 员工状态：默认在岗，另外三项是产假/病假/事假。只在名单维护，不随员工档案
  work_status: [
    { value: '在岗', label: '在岗' },
    { value: '产假', label: '产假' },
    { value: '病假', label: '病假' },
    { value: '事假', label: '事假' },
  ],
}


function dateText(v?: string | null): string {
  return v ? v.slice(0, 10) : '-'
}

function listText(v?: string[] | null): string {
  return v && v.length ? v.join('、') : '-'
}

interface EditFormValues {
  [key: string]: string | string[] | Dayjs | null | undefined
}

/** 编辑表单字段分组
 * type: readonly=只读展示（工号是名单的关联键，谁都不能改，放在表单里只为让人看见它是灰的）/
 * date=日期选择 / department=部门下拉 / position=岗位下拉 / options=固定选项 /
 * variety=品种下拉（品种 / 兼任品种共用一份选项 = 名单上出现过的值，「——」也是其中一项）/
 * list=逗号转数组 / work_status=员工状态下拉（默认在岗、不可清空）；缺省=文本。
 * 姓名、实际部门恒跟随员工档案、对谁都只读（见 LOCKED_FOLLOW_FIELDS） */
const EDIT_GROUPS: { title: string; fields: { name: keyof TrainingRosterRow; label: string; type?: 'readonly' | 'date' | 'department' | 'position' | 'options' | 'variety' | 'list' | 'work_status' }[] }[] = [
  {
    title: '基本信息',
    fields: [
      { name: 'employee_number', label: '工号', type: 'readonly' },
      { name: 'name', label: '姓名' },
      { name: 'department', label: '体现部门', type: 'department' },
      { name: 'actual_department', label: '实际部门', type: 'department' },
      { name: 'status_category', label: '用工性质', type: 'options' },
      { name: 'work_status', label: '员工状态', type: 'work_status' },
    ],
  },
  {
    title: '岗位信息',
    fields: [
      { name: 'position', label: '职位', type: 'position' },
      // 「职务」已下线（列、列头筛选、编辑弹窗都不出）：排序认组长 / 班长仍读 duty，数据照常留着
      { name: 'job_category', label: '岗位类别', type: 'options' },
      { name: 'concurrent_departments', label: '兼任部门' },
      { name: 'variety', label: '品种', type: 'variety' },
      { name: 'concurrent_variety', label: '兼任品种', type: 'variety' },
    ],
  },
  {
    title: '教育信息',
    fields: [
      { name: 'education', label: '学历', type: 'options' },
      { name: 'graduation_date', label: '毕业时间', type: 'date' },
      // 学校/专业（2026-12-18 用户口径）：名单独立维护、可编辑；专业可留空（高中学历没有专业）
      { name: 'school', label: '学校' },
      { name: 'major', label: '专业' },
    ],
  },
  {
    title: '日期信息',
    fields: [
      { name: 'hire_date', label: '入职日期', type: 'date' },
      { name: 'work_start_date', label: '参加工作时间', type: 'date' },
      { name: 'factory_entry_date', label: '进厂时间', type: 'date' },
      { name: 'livo_entry_date', label: '入丽珠时间', type: 'date' },
      { name: 'departure_date', label: '离职时间', type: 'date' },
    ],
  },
  {
    title: '培训信息',
    fields: [
      { name: 'training_id', label: '培训编号' },
      { name: 'dept_head_trainer', label: '部门负责人/一级培训师' },
      { name: 'safety_training_date', label: '入职安全培训日期', type: 'date' },
      { name: 'safety_training_score', label: '入职安全培训成绩' },
      { name: 'culture_training_date', label: '企业文化培训日期', type: 'date' },
      { name: 'gmp_training_date', label: 'GMP基础培训时间', type: 'date' },
      { name: 'certificates', label: '证书' },
      { name: 'qualifications', label: '资格（逗号分隔）', type: 'list' },
    ],
  },
]

/** 恒跟随员工档案的字段：姓名、实际部门镜像档案的值（后端每轮对账自动同步，同人员状态；
 *  与后端 employee_sync/config.py 的 ROSTER_MIRRORED_FIELDS 对应）。不走「跟随设置」
 *  开关、例外挡不住，名单上一律不可改——要改请到员工档案（同步启用期在源表改）。
 *  （12-09 那条「受限管理员姓名置灰」的口径已被「恒跟随对所有人只读」取代） */
const LOCKED_FOLLOW_FIELDS: readonly string[] = ['name', 'actual_department']

function isReadonlyField(name: string): boolean {
  return name === 'employee_number'
}

function isLockedFollowField(name: string): boolean {
  return LOCKED_FOLLOW_FIELDS.includes(name)
}

export default function TrainingRosterClient() {
  const { message } = App.useApp()
  const [rows, setRows] = useState<TrainingRosterRow[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  // ── 列头筛选（字段 → 值）：与部门页签 / 关键词是「并且」，「下载名单」沿用同一组条件 ──
  const [filters, setFilters] = useState<TrainingRosterFilters>({})
  // 各可筛列的下拉选项 = 这一列在名单上出现过的取值，进页面取一次
  const [filterOptions, setFilterOptions] = useState<TrainingRosterFilterOptions>({})
  const [activeTab, setActiveTab] = useState('all')
  // 部门页签用的部门名，按培训系统的部门顺序排
  const [departments, setDepartments] = useState<string[]>([])
  const [scopedDepartments, setScopedDepartments] = useState<string[] | null>(null)
  // 数据范围受限（部门培训管理员）：只影响「能改谁」（只能编辑授权部门的人员），
  // 弹窗里不再有按范围置灰的字段——姓名、实际部门对谁都恒跟随只读
  const restricted = scopedDepartments !== null
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState<TrainingRosterRow | null>(null)
  // 编辑弹窗「职位」下拉的选项：SOP 目录「岗位目录」里全部部门的岗位（培训的岗位主数据，不读人事的
  // 职位表），按表单里选中的体现部门带出该部门的那几个
  const [editPositions, setEditPositions] = useState<{ name: string; department: string }[]>([])
  // 编辑弹窗「品种 / 兼任品种」下拉的选项：名单上出现过的品种收敛成一份（两列共用），随编辑选项一起取
  const [varieties, setVarieties] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  // 编辑弹窗打开期间是否有字段被改动过（打开时重置）
  const [editTouched, setEditTouched] = useState(false)
  const [form] = Form.useForm()
  const seqRef = useRef(0)
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:training:manage')
  // 跟随设置是影响全员的规则，走系统配置权限；订阅 store 的版本做条件渲染（水合安全）
  // 后端 _require_full_scope 只放行全量范围：受限管理员点开会立即 403，按钮按范围隐藏
  const hrDataScope = usePermissionStore((s) => s.dataScopes['hr'])
  // 品种字典是全局数据（改名/停用/删除影响所有部门）：权限 + 全量数据范围才能维护（2026-12-21 评审口径）
  const canManageVarieties = hrDataScope === 'all'
    && hasPermission('hr:training:manage', 'hr:training:variety:manage')
  const canConfigure = useHasPermission('hr:settings:manage') && hrDataScope === 'all'

  // ── 跟随员工档案的字段（全局规则）；行上的 follow_mode 是按人例外，优先于全局 ──
  const [followFields, setFollowFields] = useState<string[]>([])
  // 可跟随的字段范围（后端下发）：档案里没有来源的字段（品种/培训字段…）无论怎么设
  // 都只能在名单维护；实际部门恒跟随（见 LOCKED_FOLLOW_FIELDS），也不在这份清单里
  const [followableFields, setFollowableFields] = useState<string[]>([])
  const [followOpen, setFollowOpen] = useState(false)
  // 品种字典抽屉（收纳品种管理，见 VarietyPanel）
  const [varietyOpen, setVarietyOpen] = useState(false)
  // 名单品种批量导入（服务器恢复数据用）：Excel 按工号写回品种/兼任品种
  const [rosterImportOpen, setRosterImportOpen] = useState(false)
  const [rosterImportFile, setRosterImportFile] = useState<File | null>(null)
  const [rosterImporting, setRosterImporting] = useState(false)
  const [rosterImportResult, setRosterImportResult] = useState<
    { updated: number; not_found: string[]; invalid: { employee_number: string }[]; varieties_added: string[] } | null
  >(null)
  // 品种字典改动后 bump 一版：编辑弹窗的品种下拉随版本重取
  const [varietiesVersion, setVarietiesVersion] = useState(0)

  // ── 人员分类（培训专用，挂在名单上；按创建人隔离） ──
  // 标签本身随名单行下发（row.tags），这里只维护分类清单：它决定胶囊配色与可勾选项
  const [classifications, setClassifications] = useState<EmployeeClassification[]>([])
  const [classDrawerOpen, setClassDrawerOpen] = useState(false)

  // 「调整顺序」抽屉：打开时才捕获部门（null=关着），抽屉按打开那一刻的页签部门取整部门名单
  const [orderDept, setOrderDept] = useState<string | null>(null)

  const loadClassifications = useCallback(async () => {
    try {
      const r = await fetchEmployeeClassifications()
      setClassifications(r.data || [])
    } catch (err) {
      setClassifications([])
      message.error(err instanceof Error ? err.message : '获取分类清单失败')
    }
  }, [message])

  const chipColors = useMemo(
    () => classificationChipColors(classifications.map((c) => c.name)),
    [classifications],
  )
  const colorOf = useCallback(
    (name: string) => chipColors[name] ?? ORPHAN_TAG_CHIP_COLOR,
    [chipColors],
  )

  /** 某人的分类变化：先乐观更新，再逐项保存；没保存成功的那几项还原，成功的保留 */
  const handleTagsChange = useCallback(async (employeeNumber: string, nextTags: string[]) => {
    const prev = rows.find((r) => r.employee_number === employeeNumber)?.tags ?? []
    const added = nextTags.filter((t) => !prev.includes(t))
    const removed = prev.filter((t) => !nextTags.includes(t))
    if (!added.length && !removed.length) return

    const apply = (tags: string[]) => {
      setRows((rs) => rs.map((r) => (r.employee_number === employeeNumber ? { ...r, tags } : r)))
    }
    apply(nextTags)
    // 结构化返回后 action 不再抛错：fulfilled 但 ok:false（如「该标签由其他账号创建，
    // 当前账号不能移除」）同样算保存失败，还原那几项
    const results = await Promise.allSettled([
      ...added.map((tag_name) =>
        saveEmployeeTag({ employee_number: employeeNumber, tag_name, action: 'add' })),
      ...removed.map((tag_name) =>
        saveEmployeeTag({ employee_number: employeeNumber, tag_name, action: 'remove' })),
    ])
    let final = prev
    let failed = 0
    let firstError = ''
    results.forEach((res, i) => {
      if (res.status !== 'fulfilled') {
        failed += 1
        if (!firstError && res.reason instanceof Error) firstError = res.reason.message
        return
      }
      if (!res.value.ok) {
        failed += 1
        if (!firstError) firstError = res.value.error
        return
      }
      if (i < added.length) final = [...final, added[i]]
      else final = final.filter((t) => t !== removed[i - added.length])
    })
    if (failed) {
      apply(final)
      // 失败原因带出来（如「该标签由其他账号创建，当前账号不能移除」），否则只说保存失败
      message.error(firstError || `${failed} 项分类保存失败，已还原`)
    }
    void loadClassifications()
  }, [loadClassifications, message, rows])

  /** 勾选面板里就地新建分类：成功返回 true，调用方随即把它勾给当前人员 */
  const handleCreateClassification = useCallback(async (name: string): Promise<boolean> => {
    try {
      await createEmployeeClassification(name)
      await loadClassifications()
      return true
    } catch (err) {
      message.error(err instanceof Error ? err.message : '新增失败')
      return false
    }
  }, [loadClassifications, message])

  const activeDepartment = useMemo(
    () => (activeTab === 'all' || activeTab === 'uncategorized'
      ? ''
      : departments.find(name => name === activeTab) || ''),
    [activeTab, departments],
  )
  const tabDepartment = activeTab === 'uncategorized' ? '未分类' : activeDepartment

  const load = useCallback(async (p: number, ps: number, kw: string, dept: string, fieldFilters: TrainingRosterFilters = {}) => {
    const seq = ++seqRef.current
    setLoading(true)
    try {
      const res = await fetchTrainingRoster({
        page: p, page_size: ps,
        keyword: kw || undefined,
        department: dept || undefined,
        filters: fieldFilters,
        // 名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入
        include_no_variety: true,
      })
      if (seq !== seqRef.current) return
      setRows(res.data || [])
      setTotal(res.meta?.total || 0)
      setScopedDepartments(res.meta?.scoped_departments ?? null)
      setFollowFields(res.meta?.follow_fields ?? [])
      setFollowableFields(res.meta?.followable_fields ?? [])
    } catch (err) {
      if (seq === seqRef.current) message.error(err instanceof Error ? err.message : '加载失败')
    } finally {
      if (seq === seqRef.current) setLoading(false)
    }
  }, [message])

  // 初次加载也走 load 的 seqRef 序号协议：与快速切部门/搜索的请求统一竞态，
  // 旧的未过滤响应不会再覆盖新筛选结果（loading 初值即 true，effect 内无同步 setState）
  useEffect(() => {
    void load(1, 20, '', '')
  }, [load])

  // 列头筛选的下拉选项：与名单同权限、同数据范围。取不到时提示一声（下拉会停在没有可选值上），
  // 不静默——否则筛选用不了却看不出原因
  useEffect(() => {
    let cancelled = false
    fetchTrainingRosterFilterOptions({ include_no_variety: true })
      .then((o) => { if (!cancelled) setFilterOptions(o) })
      .catch((err: unknown) => {
        if (cancelled) return
        setFilterOptions({})
        message.error(err instanceof Error ? err.message : '加载名单筛选选项失败')
      })
    return () => { cancelled = true }
  }, [message])

  // 部门页签 + 编辑弹窗的「体现部门 / 职位」下拉（实际部门恒跟随档案、只读展示，用不到下拉）。
  // 权限是异步载入的，按 canManage 分两路：
  // 能编辑名单的人取「名单编辑选项」——全量、不按数据范围过滤（数据范围只管能改谁，培训管理员
  // 可以把人改到任何部门），也不依赖组织架构读权限（纯培训角色调部门表接口是 403，下拉是空的）；
  // 只读的人不编辑名单，部门页签照旧取部门表。
  useEffect(() => {
    let cancelled = false
    const showDepartments = (names: string[]) => { if (!cancelled) setDepartments(names) }
    if (canManage) {
      fetchTrainingRosterEditOptions()
        .then(r => {
          if (!cancelled) setEditPositions(r.data.positions)
          if (!cancelled) setVarieties(r.data.varieties ?? [])
          showDepartments(r.data.departments)
        })
        .catch(() => {
          if (cancelled) return
          setDepartments([])
          setEditPositions([])
          setVarieties([])
        })
    } else {
      fetchDepartmentsAction({ page_size: 100 })
        // 顺序与其它培训下拉一致
        .then(d => showDepartments(
          sortByTrainingDepartment(d.data || [], (dept: Department) => dept.name).map(dept => dept.name),
        ))
        .catch(() => showDepartments([]))
    }
    return () => { cancelled = true }
  }, [canManage, varietiesVersion])

  /** 某人的某字段是否跟随员工档案：按人例外优先于全局字段规则，
   *  但都只作用于可跟随字段——「全部跟随」不代表档案里没有的字段也变只读 */
  const isFollowed = useCallback(
    (row: TrainingRosterRow, attr: string) => {
      if (!followableFields.includes(attr)) return false
      if (row.follow_mode === 'follow') return true
      return row.follow_mode !== 'manual' && followFields.includes(attr)
    },
    [followFields, followableFields],
  )

  /** 例外标记只在「与全局规则不同」时才显示：全部跟随，或全局有跟随字段时的全部手动
   *  （否则部门设了「全部手动」会让整个部门的人都挂一个没意义的标记） */
  const showFollowTag = useCallback(
    (r: TrainingRosterRow) => r.follow_mode === 'follow' || (followFields.length > 0 && !!r.follow_mode),
    [followFields],
  )

  /** 页头说明里列出的跟随字段中文名 */
  const followedLabels = useMemo(() => {
    const labelOf = new Map<string, string>(
      EDIT_GROUPS.flatMap((g) => g.fields.map((f) => [String(f.name), f.label] as [string, string])),
    )
    // 级别不外显，但报表用职级由它计算；职务不在编辑弹窗里（列也已隐藏），但仍可设为跟随档案——
    // 页头的跟随字段清单要叫得出它的中文名
    labelOf.set('level', '级别（报表用职级）')
    labelOf.set('duty', '职务')
    return followFields.map((attr) => labelOf.get(attr)).filter((label): label is string => !!label)
  }, [followFields])

  // 分类清单决定胶囊配色与可勾选项：进页面拉一次（分类列仅管理权限可见）
  useEffect(() => {
    if (!canManage) return
    let cancelled = false
    fetchEmployeeClassifications()
      .then((r) => { if (!cancelled) setClassifications(r.data || []) })
      .catch(() => { if (!cancelled) setClassifications([]) })
    return () => { cancelled = true }
  }, [canManage])

  const handleSearch = useCallback((value: string) => {
    setKeyword(value)
    setPage(1)
    void load(1, pageSize, value, tabDepartment, filters)
  }, [filters, load, pageSize, tabDepartment])

  const handleTabChange = useCallback((key: string) => {
    setActiveTab(key)
    setPage(1)
    const dept = key === 'all' || key === 'uncategorized'
      ? (key === 'uncategorized' ? '未分类' : '')
      : departments.find(name => name === key) || ''
    void load(1, pageSize, keyword, dept, filters)
  }, [departments, filters, keyword, load, pageSize])

  const handlePageChange = useCallback((p: number, ps: number) => {
    setPage(p)
    setPageSize(ps)
    void load(p, ps, keyword, tabDepartment, filters)
  }, [filters, keyword, load, tabDepartment])

  /** 列头筛选变化（选中 / 清除都走这里）：回到第一页按新条件取，与切页签 / 搜索同一套竞态协议 */
  const handleFiltersChange = useCallback((next: TrainingRosterFilters) => {
    setFilters(next)
    setPage(1)
    void load(1, pageSize, keyword, tabDepartment, next)
  }, [keyword, load, pageSize, tabDepartment])

  // ── 名单下载（按当前搜索 / 部门页签 / 列头筛选导出全量） ──

  const [exporting, setExporting] = useState(false)
  const handleDownload = useCallback(async () => {
    setExporting(true)
    try {
      // server action 只取数；window 触发下载必须在客户端做
      const { base64, filename } = await exportTrainingRoster({
        keyword: keyword || undefined,
        department: tabDepartment || undefined,
        filters,
        // 与列表同一份可见集（名单页管理口径）
        include_no_variety: true,
      })
      downloadBase64File(base64, filename || '培训人员名单.xlsx')
      message.success('名单已下载')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '下载失败')
    } finally {
      setExporting(false)
    }
  }, [filters, keyword, message, tabDepartment])

  // ── 编辑弹窗 ──

  // 有未保存修改时，关闭（× / Esc / 取消）需先确认；弹窗关闭后不算 dirty，避免误挂刷新拦截
  const guardCloseEdit = useUnsavedConfirm(editing !== null && editTouched, () => setEditing(null))

  const openEdit = useCallback((row: TrainingRosterRow) => {
    const values: EditFormValues = {}
    for (const group of EDIT_GROUPS) {
      for (const f of group.fields) {
        const raw = row[f.name]
        if (f.type === 'date') {
          values[f.name] = raw ? dayjs(String(raw).slice(0, 10)) : null
        } else if (f.type === 'list') {
          values[f.name] = Array.isArray(raw) ? raw.join(',') : (raw ?? '')
        } else if (f.type === 'work_status') {
          // 行上没带值（新旧版本交错的那一下）按默认「在岗」带出，下拉不停在空上
          values[f.name] = raw || '在岗'
        } else if (f.type === 'variety') {
          // 空白按「没选」带出；其余照旧带出——「——」是保留的选项（没有品种），原样带出、原样存回，
          // 不按没选处理。哪怕是选项里没有的值（名单上后来才写入的，选项是进页面时取的、还没跟上）
          // 也照旧带出，清掉再保存就把人家的品种抹了
          const text = String(raw ?? '').trim()
          values[f.name] = text ? text : null
        } else {
          values[f.name] = (raw ?? '') as string
        }
      }
    }
    form.setFieldsValue(values)
    setEditTouched(false)
    setEditing(row)
  }, [form])

  const watchedDept = Form.useWatch('department', form)
  const departmentOptions = departments.map(name => ({ value: name, label: name }))
  const positionOptions = (watchedDept
    ? editPositions.filter(p => p.department === watchedDept)
    : editPositions
  ).map(p => ({ value: p.name, label: p.name }))
  const varietyOptions = varieties.map(name => ({ value: name, label: name }))

  const handleSave = async () => {
    if (!editing) return
    const values = await form.validateFields()
    setSaving(true)
    try {
      const payload: Record<string, unknown> = {}
      for (const group of EDIT_GROUPS) {
        for (const f of group.fields) {
          // 恒跟随字段（实际部门）/跟随档案的字段不可手改：不入参（后端同样会忽略）
          if (isFollowed(editing, String(f.name)) || isLockedFollowField(String(f.name))) continue
          // 只读字段（工号）不入参：后端同样不收；姓名、实际部门是恒跟随字段，上面已剔除
          const v = values[f.name]
          if (f.type === 'date') {
            payload[f.name] = v ? (v as Dayjs).format('YYYY-MM-DD') : null
          } else if (f.type === 'list') {
            payload[f.name] = String(v || '')
              .split(/[,，、]/).map(s => s.trim()).filter(Boolean)
          } else {
            // 清空后的下拉在表单值里是 undefined（输入框清空是 ''）：都按 null 提交，
            // 否则序列化时这个字段整个被丢掉——「清空」存不上，页面却提示已保存
            payload[f.name] = v === '' || v === undefined ? null : v
          }
        }
      }
      const result = await updateTrainingRosterEntry(
        editing.employee_number, payload as Partial<TrainingRosterRow>,
      )
      if (!result.ok) throw new Error(result.error)
      message.success('已保存（不会被员工档案同步覆盖）')
      setEditing(null)
      void load(page, pageSize, keyword, tabDepartment, filters)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  // ── 列定义（白名单列序与总台账一致） ──

  const columns: ColumnsType<TrainingRosterRow> = useMemo(() => {
    const base: ColumnsType<TrainingRosterRow> = [
      { title: '工号', dataIndex: 'employee_number', key: 'employee_number', width: 100, fixed: 'left' },
      {
        title: '姓名', dataIndex: 'name', key: 'name', width: 90, fixed: 'left',
        // 跟随例外（来自本人或所在部门）：让人一眼看出这人的字段为什么不可手改
        //（标签另起一行，不挤占列宽）
        render: (v: string, r: TrainingRosterRow) => (showFollowTag(r) ? (
          <span className="inline-flex flex-col items-start gap-0.5">
            {v}
            <Tooltip title={r.follow_source === 'department'
              ? (r.follow_mode === 'follow'
                ? '所在部门已设为全部跟随员工档案（跟随设置里的部门例外）'
                : '所在部门已设为全部手动，不跟随员工档案（跟随设置里的部门例外）')
              : (r.follow_mode === 'follow'
                ? '已设为全部跟随员工档案（跟随设置里的人员例外）'
                : '已设为全部手动，不跟随员工档案（跟随设置里的人员例外）')}
            >
              <Tag color={r.follow_mode === 'follow' ? 'blue' : 'default'} className="mr-0">
                {r.follow_mode === 'follow' ? '全部跟随' : '全部手动'}
              </Tag>
            </Tooltip>
          </span>
        ) : v),
      },
      ...(canManage ? [{
        title: '分类', key: 'tags', width: 168,
        render: (_: unknown, r: TrainingRosterRow) => (
          <RosterTagCell
            employeeNumber={r.employee_number}
            employeeName={r.name}
            tags={r.tags ?? []}
            classifications={classifications}
            colorOf={colorOf}
            onTagsChange={handleTagsChange}
            onCreateClassification={handleCreateClassification}
          />
        ),
      }] : []),
      { title: '体现部门', dataIndex: 'department', key: 'department', width: 130 },
      { title: '实际部门', dataIndex: 'actual_department', key: 'actual_department', width: 130 },
      { title: '职位', dataIndex: 'position', key: 'position', width: 110 },
      // 「职务」列已隐藏：接口仍带 duty，编辑弹窗也已下线这个字段（见 EDIT_GROUPS）；
      // 排序认组长 / 班长仍读它，数据别删（列头筛选同步隐藏，见 rosterColumnFilters.tsx）
      {
        title: '报表用职级', dataIndex: 'report_level', key: 'report_level', width: 120,
        render: (v: string | null | undefined) => v || '其他人员',
      },
      { title: '岗位类别', dataIndex: 'job_category', key: 'job_category', width: 100 },
      { title: '品种', dataIndex: 'variety', key: 'variety', width: 90, render: (v: string | null) => v || '-' },
      { title: '兼任品种', dataIndex: 'concurrent_variety', key: 'concurrent_variety', width: 110, ellipsis: true, render: (v: string | null) => v || '-' },
      { title: '学历', dataIndex: 'education', key: 'education', width: 80 },
      { title: '毕业时间', dataIndex: 'graduation_date', key: 'graduation_date', width: 110, render: dateText },
      { title: '学校', dataIndex: 'school', key: 'school', width: 130, ellipsis: true, render: (v: string | null | undefined) => v || '-' },
      { title: '专业', dataIndex: 'major', key: 'major', width: 110, ellipsis: true, render: (v: string | null | undefined) => v || '-' },
      { title: '用工性质', dataIndex: 'status_category', key: 'status_category', width: 90 },
      // 「人员状态」（在职/离职/试用期…）不在名单上显示：接口仍带 status（统计靠它），这里不出列
      {
        title: '员工状态',
        dataIndex: 'work_status', key: 'work_status', width: 100,
        render: (v: string | null | undefined) => (
          <Tag color={EMPLOYEE_STATUS_TAG_COLORS[v || ''] || 'default'}>{v || '在岗'}</Tag>
        ),
      },
      { title: '入职日期', dataIndex: 'hire_date', key: 'hire_date', width: 110, render: dateText },
      { title: '离职时间', dataIndex: 'departure_date', key: 'departure_date', width: 110, render: dateText },
      { title: '证书', dataIndex: 'certificates', key: 'certificates', width: 120, ellipsis: true },
      { title: '资格', dataIndex: 'qualifications', key: 'qualifications', width: 120, ellipsis: true, render: listText },
      { title: '培训编号', dataIndex: 'training_id', key: 'training_id', width: 100 },
      { title: '部门负责人/一级培训师', dataIndex: 'dept_head_trainer', key: 'dept_head_trainer', width: 150, ellipsis: true },
      { title: '入职安全培训日期', dataIndex: 'safety_training_date', key: 'safety_training_date', width: 130, render: dateText },
      { title: '入职安全培训成绩', dataIndex: 'safety_training_score', key: 'safety_training_score', width: 120 },
      { title: '企业文化培训日期', dataIndex: 'culture_training_date', key: 'culture_training_date', width: 130, render: dateText },
      { title: 'GMP基础培训时间', dataIndex: 'gmp_training_date', key: 'gmp_training_date', width: 130, render: dateText },
    ]
    if (canManage) {
      base.push({
        title: '操作', key: 'action', width: 80, fixed: 'right',
        render: (_: unknown, record: TrainingRosterRow) => (
          <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(record)}>
            编辑
          </Button>
        ),
      })
    }
    // 列头筛选：可筛的列在列头上带漏斗，选中即生效（见 rosterColumnFilters）
    // eslint-disable-next-line react-hooks/refs -- 回调只在用户点选时执行（事件处理器内经 seqRef 丢弃过期响应，非渲染期读写）
    return applyRosterColumnFilters(base, { options: filterOptions, filters, onChange: handleFiltersChange })
  }, [canManage, openEdit, classifications, colorOf, handleTagsChange, handleCreateClassification, showFollowTag, filterOptions, filters, handleFiltersChange])

  const visibleDepartments = scopedDepartments
    ? departments.filter(name => scopedDepartments.includes(name))
    : departments
  const tabItems = [
    { key: 'all', label: '全部' },
    ...visibleDepartments.map(name => ({ key: name, label: name })),
    // 「未分类」兜底页签（2026-12-21 起受限管理员也有）：体现部门未分类、实际部门在授权
    // 范围内的人在这里管理（改体现部门/品种）；部门表里已有「未分类」时不重复追加
    ...(visibleDepartments.includes('未分类')
      ? []
      : [{ key: 'uncategorized', label: '未分类' }]),
  ]

  /** 分类管理抽屉里的写操作：改名/删除/增减人员都会改变名单上的标签，清单和当前页一起刷新 */
  const handleRosterImport = async () => {
    if (!rosterImportFile) return message.warning('请选择 Excel 文件')
    setRosterImporting(true)
    try {
      const result = await importRosterVarieties(rosterImportFile)
      setRosterImportResult(result)
      message.success(`已更新 ${result.updated} 人的品种`)
      void load(page, pageSize, keyword, tabDepartment, filters)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入失败')
    } finally {
      setRosterImporting(false)
    }
  }

  const closeRosterImport = () => {
    setRosterImportOpen(false)
    setRosterImportFile(null)
    setRosterImportResult(null)
  }

  const handleClassificationChanged = useCallback(async () => {
    await loadClassifications()
    void load(page, pageSize, keyword, tabDepartment, filters)
  }, [filters, loadClassifications, load, page, pageSize, keyword, tabDepartment])

  return (
    <div className="space-y-4">
      <PageHeader
        title="培训人员名单"
        description="培训管理专用的人员名册（脱敏，可独立编辑）"
        actions={
          <Space>
            <Input.Search
              placeholder="搜索姓名或工号"
              allowClear
              style={{ width: 260 }}
              onSearch={handleSearch}
            />
            {canManage && (
              <Button icon={<TagsOutlined />} onClick={() => setClassDrawerOpen(true)}>分类管理</Button>
            )}
            {canManageVarieties && (
              <Button icon={<DatabaseOutlined />} onClick={() => setVarietyOpen(true)}>品种管理</Button>
            )}
            {canManageVarieties && (
              <Button icon={<ImportOutlined />} onClick={() => setRosterImportOpen(true)}>导入品种</Button>
            )}
            {canConfigure && (
              <Button icon={<SettingOutlined />} onClick={() => setFollowOpen(true)}>跟随设置</Button>
            )}
            {canManage && !restricted && (
              <Tooltip title={activeTab === 'all' ? '请先选择部门页签，再调整该部门的顺序' : ''}>
                {/* 顺序是部门级资产（整部门快照），只有看得到全部门的全量账号可调；
                    「全部」页签跨部门，不支持 */}
                <Button
                  icon={<DragOutlined />}
                  disabled={activeTab === 'all'}
                  onClick={() => { if (tabDepartment) setOrderDept(tabDepartment) }}
                >
                  调整顺序
                </Button>
              </Tooltip>
            )}
            <Button
              icon={<DownloadOutlined />}
              onClick={() => { void handleDownload() }}
              loading={exporting}
            >
              下载名单
            </Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => load(page, pageSize, keyword, tabDepartment, filters)}
              loading={loading}
            >
              刷新
            </Button>
            <PageGuideButton />
          </Space>
        }
      />

      <Alert
        type="info"
        showIcon
        closable
        title={scopedDepartments ? `独立维护的脱敏名册（当前可见部门：${scopedDepartments.join('、')}）` : '独立维护的脱敏名册'}
        description={<>
          {followedLabels.length
          ? `人员随员工档案自动增减；「${followedLabels.join('、')}」跟随档案自动同步、不可手改（跟随设置可调），其余字段由培训管理独立编辑。身份证、联系方式、合同等个人信息不在此出现；「员工状态」在行内「编辑」维护；非在岗的人仍出在「员工花名册」（备注列写员工状态），不出在通知/签到表，人数记入评估表「缺席原因」。`
          : '独立维护的脱敏名册：人员随员工档案自动增减，名单信息由培训管理独立编辑、不被同步覆盖；身份证、联系方式、合同等个人信息不在此出现；「员工状态」在行内「编辑」维护；非在岗的人仍出在「员工花名册」（备注列写员工状态），不出在通知/签到表，人数记入评估表「缺席原因」。'}
          {/* 姓名、实际部门恒跟随员工档案（2026-12-10）：对谁都不可改，这里说明一句 */}
          {'「姓名」「实际部门」跟随员工档案自动同步，名单上不可修改；要修改请到员工档案维护。'}
          {/* 数据范围受限的培训管理员：只影响能改谁，这里说明一句 */}
          {restricted ? '数据范围受限的人只能编辑授权部门的人员。' : ''}
        </>}
      />

      {/* 已启用的列头筛选：列头图标只在看得到那一列时才知道筛了什么，这里列出来、可单独清除 */}
      <RosterFilterChips filters={filters} onChange={handleFiltersChange} />

      <Tabs
        activeKey={activeTab}
        onChange={handleTabChange}
        items={tabItems.map(t => ({
          key: t.key,
          label: t.label,
          children: activeTab === t.key ? (
            <Table<TrainingRosterRow>
              rowKey="employee_number"
              columns={columns}
              dataSource={rows}
              loading={loading}
              scroll={{ x: 2630 }}
              pagination={{
                current: page,
                pageSize,
                total,
                showSizeChanger: true,
                showTotal: t => `共 ${t} 人`,
                // eslint-disable-next-line react-hooks/refs -- 事件处理器内经 seqRef 丢弃过期响应（非渲染期读写）
                onChange: handlePageChange,
              }}
            />
          ) : null,
        }))}
      />

      <Modal
        title={editing ? `编辑：${editing.name}（${editing.employee_number}）` : '编辑'}
        open={editing !== null}
        onCancel={guardCloseEdit}
        mask={{ closable: false }}
        onOk={handleSave}
        confirmLoading={saving}
        okText="保存"
        cancelText="取消"
        width={720}
        destroyOnHidden
      >
        {editing && (
          <Form form={form} layout="vertical" className="max-h-[60vh] overflow-auto pr-2"
            onValuesChange={() => setEditTouched(true)}>
            {EDIT_GROUPS.map(group => (
              <div key={group.title}>
                <div className="text-[14px] font-medium mb-2 mt-1 pb-1 border-b border-[var(--color-hairline)]">
                  {group.title}
                </div>
                <div className="grid grid-cols-2 md:grid-cols-3 gap-x-4">
                  {group.fields.map(f => {
                    // 跟随档案的字段置只读：手改也会在下一轮同步被档案覆盖，容易被误当成「保存丢失」
                    const followed = editing ? isFollowed(editing, String(f.name)) : false
                    // 恒跟随字段（姓名、实际部门）：对所有人都只读，不走「跟随设置」
                    const lockedFollow = isLockedFollowField(String(f.name))
                    // 只读字段（工号）置灰不可编辑
                    const locked = isReadonlyField(String(f.name))
                    const disabled = followed || lockedFollow || locked
                    // 工号谁都改不了，不用解释；恒跟随字段标签上说明原因
                    const label = lockedFollow ? (
                      <span className="inline-flex items-center gap-1">
                        {f.label}
                        <Tooltip title="该字段恒跟随员工档案，自动同步、名单上不可修改（要修改请到员工档案维护）">
                          <Tag color="blue" className="mr-0">跟随档案</Tag>
                        </Tooltip>
                      </span>
                    ) : followed ? (
                      <span className="inline-flex items-center gap-1">
                        {f.label}
                        <Tooltip title="该字段已设为跟随员工档案，名单上不可修改（可在「跟随设置」里调整）">
                          <Tag color="blue" className="mr-0">跟随档案</Tag>
                        </Tooltip>
                      </span>
                    ) : f.label
                    return (
                      <Form.Item key={String(f.name)} name={f.name as string} label={label}>
                        {f.type === 'readonly' ? (
                          <Input disabled />
                        ) : f.type === 'date' ? (
                          <DatePicker className="w-full" allowClear disabled={disabled} />
                        ) : f.type === 'department' ? (
                          <Select options={departmentOptions} allowClear showSearch disabled={disabled}
                            filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())} />
                        ) : f.type === 'position' ? (
                          <Select options={positionOptions} allowClear showSearch disabled={disabled}
                            filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())} />
                        ) : f.type === 'options' ? (
                          <Select options={FIXED_OPTIONS[String(f.name)] || []} allowClear showSearch disabled={disabled}
                            filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())} />
                        ) : f.type === 'variety' ? (
                          // 只能从名单上已有的值里选（「——」= 没有品种，也在下拉里）；可清空 = 同样是没有品种。
                          // 下拉高度放宽到 450：默认的 256 在这套主题下只放得下 6 项，现有 10 项（9 个品种 + 「——」）要滚才看全
                          <Select options={varietyOptions} allowClear showSearch disabled={disabled}
                            placeholder="请选择" listHeight={450}
                            filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())} />
                        ) : f.type === 'work_status' ? (
                          // 不给清空：默认就是在岗，没有「空」这一说（后端也不收空值）
                          <Select options={FIXED_OPTIONS.work_status} disabled={disabled} />
                        ) : (
                          <Input allowClear autoComplete="off" disabled={disabled} />
                        )}
                      </Form.Item>
                    )
                  })}
                </div>
              </div>
            ))}
          </Form>
        )}
      </Modal>

      <ClassificationManagerDrawer
        open={classDrawerOpen}
        classifications={classifications}
        colorOf={colorOf}
        onClose={() => setClassDrawerOpen(false)}
        onChanged={handleClassificationChanged}
      />

      <Modal
        title="导入名单品种"
        open={rosterImportOpen}
        okText="导入"
        cancelText="关闭"
        confirmLoading={rosterImporting}
        okButtonProps={{ disabled: !!rosterImportResult }}
        onOk={() => void handleRosterImport()}
        onCancel={closeRosterImport}
        destroyOnHidden
      >
        <Upload
          accept=".xlsx"
          maxCount={1}
          beforeUpload={(file) => { setRosterImportFile(file); setRosterImportResult(null); return false }}
          onRemove={() => setRosterImportFile(null)}
          fileList={rosterImportFile ? [{ uid: 'roster-import', name: rosterImportFile.name }] : []}
        >
          <Button icon={<ImportOutlined />}>选择 Excel（.xlsx）</Button>
        </Upload>
        <p className="text-xs text-[var(--color-steel)] mt-2 mb-3">
          按「工号」匹配，写回「品种」「兼任品种」两列：文件里有内容的才更新，空白不动；
          「——」按没有品种写回。姓名、部门仅供核对，不参与匹配。
        </p>
        {rosterImportResult && (
          <Alert
            type="success"
            showIcon
            title={`已更新 ${rosterImportResult.updated} 人`}
            description={
              (rosterImportResult.varieties_added.length
                ? `品种字典补充：${rosterImportResult.varieties_added.join('、')}；` : '') +
              (rosterImportResult.not_found.length
                ? `工号不在名单：${rosterImportResult.not_found.join('、')}；` : '') +
              (rosterImportResult.invalid.length
                ? `非法行：${rosterImportResult.invalid.map((i) => i.employee_number).join('、')}` : '')
            }
          />
        )}
      </Modal>

      <Drawer
        title="品种管理"
        size={560}
        open={varietyOpen}
        onClose={() => setVarietyOpen(false)}
        destroyOnHidden
      >
        <VarietyPanel onChanged={() => setVarietiesVersion(v => v + 1)} />
      </Drawer>

      {orderDept && (
        <RosterOrderDrawer
          department={orderDept}
          onClose={() => setOrderDept(null)}
          onChanged={() => { void load(page, pageSize, keyword, tabDepartment, filters) }}
        />
      )}

      {followOpen && (
        <RosterFollowSettingsDrawer
          onClose={() => setFollowOpen(false)}
          onApplied={() => { void load(page, pageSize, keyword, tabDepartment, filters) }}
        />
      )}
    </div>
  )
}
