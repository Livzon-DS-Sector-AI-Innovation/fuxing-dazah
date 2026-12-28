'use client'

import { useEffect, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useDebouncedCallback } from '@/hooks/hr'
import { usePermission } from '@/hooks/usePermission'
import {
  App,
  Button,
  Card,
  DatePicker,
  Spin,
  Input,
  Select,
  Space,
  Popconfirm,
  Statistic,
  Row,
  Col,
  Table,
  Tooltip,
} from 'antd'
import {
  ArrowLeftOutlined,
  PrinterOutlined,
  PlusOutlined,
  DeleteOutlined,
  SaveOutlined,
  EditOutlined,
  ExportOutlined,
  ReloadOutlined,
  ImportOutlined,
  FileZipOutlined,
} from '@ant-design/icons'
import { downloadBase64File, downloadBlob, sortTrainingDepartments } from '@/lib/hr'
import { exportAnnualTrainingSummary } from '@/lib/api/hr/training'
import Link from 'next/link'
import dayjs from 'dayjs'
import { TrainingLedgerRecord } from '@/types/hr'
import {
  fetchTrainingLedgerPerson,
  fetchTrainingRoster,
  fetchTrainingLedgers,
  fetchTrainingLedgersAdmin,
  batchUpdateScores,
  batchDeleteTrainingLedgers,
  fetchTrainingLedgerStats,
  fetchLedgerDepartments,
  fetchLedgerSubjects,
  fetchDepartmentsAction,
  exportTrainingEvaluationReport,
  exportTrainingLedger,
  createTrainingLedger,
  updateTrainingLedger,
  deleteTrainingLedger,
} from '@/actions/hr'
import { LedgerImportModal } from '@/components/hr'

interface TrainingLedgerClientProps {
  employeeNumber: string
  /** 来源类型收窄（SOP 专属台账页传 ['sop_training']；通用台账不传） */
  sourceTypes?: string[]
  /** 员工个人台账的跳转路径（SOP 专属台账页传 '/hr/training/sop-ledger'） */
  ledgerBasePath?: string
}

interface AdminRecord {
  id: string
  employee_number: string
  employee_name: string
  department: string
  training_date: string
  training_subject: string
  training_method: string | null
  duration_hours: number | null
  location: string | null
  trainer: string | null
  assessment_result: string | null
  source_type: string
  remarks: string | null
}

interface StatsData {
  total_count: number
  assessed_count: number
  qualified_count: number
  unqualified_count: number
  pass_rate: string
  avg_score: number | null
}

// 台账表头的人员信息：与导出的 Excel 同一份后端数据，取自培训人员名单
type LedgerPerson = Awaited<ReturnType<typeof fetchTrainingLedgerPerson>>['data']

const METHOD_OPTIONS = ['面授', '函授', '远程教育', '自学', '其他']

// 台账来源类型 → 展示文案（表里没有的类型一律显示「手动」）
const SOURCE_TYPE_LABELS: Record<string, string> = {
  notification: '培训通知',
  qa_assessment: '问答考核',
  prejob: '入职培训',
  prejob_export: '入职培训',
  factory_l1: '厂级培训',
  factory_l2: '厂级培训',
  sop_training: 'SOP培训',
}

export default function TrainingLedgerClient({
  employeeNumber,
  sourceTypes,
  ledgerBasePath = '/hr/training/ledger',
}: TrainingLedgerClientProps) {
  const isAdminMode = !employeeNumber
  const router = useRouter()
  const { message, modal } = App.useApp()
  // 导入是写操作，按培训台账写权限显隐（只读用户点了只会得到 403）
  const { hasPermission } = usePermission()
  const canImport = hasPermission('hr:training:manage')
  // review 15：生成年度总结导出走 hr:training:export（后端同权限），只读账号不显示按钮
  const canExportSummary = hasPermission('hr:training:export')
  // 员工切换跳转（替代 window.location.href 整页刷新，保持 SPA 体验）
  const goEmployeeLedger = (val: string | undefined) => {
    // 员工模式下清空搜索框 = 返回台账列表（管理模式 value 恒空，不会触发清空）
    if (!val) {
      if (!isAdminMode) router.push(ledgerBasePath)
      return
    }
    router.push(`${ledgerBasePath}?employee_number=${val}`)
  }

  // ─── Employee mode state ───
  const [person, setPerson] = useState<LedgerPerson | null>(null)
  const [records, setRecords] = useState<TrainingLedgerRecord[]>([])
  const [loading, setLoading] = useState(true)
  const [dateFrom, setDateFrom] = useState<string | null>(null)
  const [dateTo, setDateTo] = useState<string | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editForm, setEditForm] = useState<Partial<TrainingLedgerRecord>>({})
  const [saving, setSaving] = useState(false)
  const [searching, setSearching] = useState(false)
  const [searchOptions, setSearchOptions] = useState<{ value: string; label: string }[]>([])

  // ─── Admin mode state ───
  const [adminRecords, setAdminRecords] = useState<AdminRecord[]>([])
  const [adminLoading, setAdminLoading] = useState(false)
  const [stats, setStats] = useState<StatsData | null>(null)
  const [departments, setDepartments] = useState<string[]>([])
  const [subjects, setSubjects] = useState<string[]>([])
  const [filterDept, setFilterDept] = useState<string | undefined>(undefined)
  const [filterSubject, setFilterSubject] = useState<string | undefined>(undefined)
  const [adminDateRange, setAdminDateRange] = useState<[string, string] | null>(null)
  const [adminPage, setAdminPage] = useState(1)
  const [adminPageSize, setAdminPageSize] = useState(20)
  const [adminTotal, setAdminTotal] = useState(0)
  const [adminEditMap, setAdminEditMap] = useState<Record<string, string>>({})
  const [adminDirtyIds, setAdminDirtyIds] = useState<Set<string>>(new Set())
  const [adminSaving, setAdminSaving] = useState(false)
  const [adminSelectedIds, setAdminSelectedIds] = useState<string[]>([])
  const [adminDeleting, setAdminDeleting] = useState(false)
  const [evalExporting, setEvalExporting] = useState(false)
  const [importOpen, setImportOpen] = useState(false)

  // ─── Employee mode: data loading ───
  // 远程搜索：防抖（300ms）+ 序号守卫丢弃过期响应
  const employeeSearchSeq = useRef(0)
  const handleEmployeeSearch = async (keyword: string) => {
    if (!keyword || keyword.length < 1) { setSearchOptions([]); return }
    const seq = ++employeeSearchSeq.current
    setSearching(true)
    try {
      const res = await fetchTrainingRoster({ keyword, page_size: 20 })
      if (seq !== employeeSearchSeq.current) return
      const emps = res.data || []
      setSearchOptions(emps.map((e: any) => ({
        value: e.employee_number,
        label: `${e.employee_number} — ${e.name} (${e.department || ''})`,
      })))
    } catch { if (seq === employeeSearchSeq.current) setSearchOptions([]) }
    finally { if (seq === employeeSearchSeq.current) setSearching(false) }
  }
  const { run: debouncedEmployeeSearch } = useDebouncedCallback(handleEmployeeSearch, 300)

  // 个人台账请求序号守卫：员工/日期切换后，慢响应回来时若已不是最新请求则丢弃
  const ledgerReqSeq = useRef(0)

  const loadEmployeeData = async () => {
    const seq = ++ledgerReqSeq.current
    setLoading(true)
    try {
      if (employeeNumber) {
        // 表头读培训人员名单（与导出同一份）；不在名单时走下面的报错，台账记录不展示
        const personRes = await fetchTrainingLedgerPerson(employeeNumber)
        if (seq !== ledgerReqSeq.current) return
        setPerson(personRes.data)
      }
      if (!employeeNumber) {
        setRecords([])
        setLoading(false)
        return
      }
      // 从第 1 页开始循环取（每页 100），直到本页不足 100 条，避免只显示前 100 条
      const LEDGER_PAGE_SIZE = 100
      const allRecords: TrainingLedgerRecord[] = []
      for (let page = 1; ; page += 1) {
        const ledgerRes = await fetchTrainingLedgers({
          employee_number: employeeNumber,
          source_types: sourceTypes,
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
          page,
          page_size: LEDGER_PAGE_SIZE,
        })
        if (seq !== ledgerReqSeq.current) return
        const pageRecords = ledgerRes.data || []
        allRecords.push(...pageRecords)
        if (pageRecords.length < LEDGER_PAGE_SIZE) break
      }
      setRecords(allRecords)
    } catch (err: any) {
      if (seq !== ledgerReqSeq.current) return
      message.error('加载数据失败: ' + (err.message || '未知错误'))
    } finally {
      if (seq === ledgerReqSeq.current) setLoading(false)
    }
  }

  useEffect(() => {
    if (!isAdminMode) loadEmployeeData()
  }, [employeeNumber, dateFrom, dateTo])

  // ─── Admin mode: data loading ───
  useEffect(() => {
    if (isAdminMode) {
      loadAdminDepartments()
      loadAdminData()
      loadAdminStats()
    }
  }, [isAdminMode])

  useEffect(() => {
    if (isAdminMode) {
      if (filterDept) loadAdminSubjects(filterDept)
      else setSubjects([])
    }
  }, [filterDept, isAdminMode])

  const loadAdminDepartments = async () => {
    try {
      const res = await fetchLedgerDepartments(sourceTypes)
      setDepartments(res.data || [])
    } catch {
      try {
        const res = await fetchDepartmentsAction({ page_size: 200 })
        // 接口没取到时退回部门表，顺序仍按培训系统的部门顺序
        setDepartments(sortTrainingDepartments((res.data || []).map((d: any) => d.name)))
      } catch { /* ignore */ }
    }
  }

  const loadAdminSubjects = async (dept?: string) => {
    try {
      const res = await fetchLedgerSubjects(dept, sourceTypes)
      setSubjects(res.data || [])
    } catch { /* ignore */ }
  }

  // 管理端请求序号：连点筛选/翻页时慢响应晚归要丢弃，防止旧筛选的数据盖到新筛选下
  const adminSeqRef = useRef(0)
  const loadAdminData = async () => {
    const seq = ++adminSeqRef.current
    setAdminLoading(true)
    try {
      const res = await fetchTrainingLedgersAdmin({
        department: filterDept,
        training_subject: filterSubject,
        date_from: adminDateRange ? adminDateRange[0] : undefined,
        date_to: adminDateRange ? adminDateRange[1] : undefined,
        source_types: sourceTypes,
        page: adminPage,
        page_size: adminPageSize,
      })
      if (seq !== adminSeqRef.current) return
      setAdminRecords(res.data || [])
      setAdminTotal(res.meta?.total || 0)
      setAdminEditMap({})
      setAdminDirtyIds(new Set())
    } catch (err: any) {
      if (seq === adminSeqRef.current) message.error(err.message || '加载失败')
    } finally {
      if (seq === adminSeqRef.current) setAdminLoading(false)
    }
  }

  const loadAdminStats = async () => {
    const seq = adminSeqRef.current
    try {
      const res = await fetchTrainingLedgerStats({
        department: filterDept,
        training_subject: filterSubject,
        date_from: adminDateRange ? adminDateRange[0] : undefined,
        date_to: adminDateRange ? adminDateRange[1] : undefined,
        source_types: sourceTypes,
      })
      if (seq !== adminSeqRef.current) return
      setStats(res.data)
    } catch { /* ignore */ }
  }

  useEffect(() => {
    if (isAdminMode) { loadAdminData(); loadAdminStats() }
  }, [filterDept, filterSubject, adminDateRange, adminPage, adminPageSize])

  // ─── Admin: score editing ───
  // 翻页/筛选/刷新会重置行内成绩编辑，有未保存修改时先确认，避免静默丢工作
  const confirmDiscardDirty = (action: () => void) => {
    if (adminDirtyIds.size === 0) { action(); return }
    modal.confirm({
      title: '有未保存的成绩修改',
      content: `当前有 ${adminDirtyIds.size} 条成绩已修改尚未保存，继续操作将丢失这些修改。`,
      okText: '放弃修改并继续',
      okButtonProps: { danger: true },
      cancelText: '返回保存',
      onOk: action,
    })
  }

  const handleAdminScoreChange = (recordId: string, value: string) => {
    setAdminEditMap((prev) => ({ ...prev, [recordId]: value }))
    setAdminDirtyIds((prev) => new Set(prev).add(recordId))
  }

  const handleAdminBatchSave = async () => {
    if (adminDirtyIds.size === 0) {
      message.info('没有需要保存的修改')
      return
    }
    const batchRecords = Array.from(adminDirtyIds).map((id) => ({
      id,
      assessment_result: adminEditMap[id] || '',
    }))
    setAdminSaving(true)
    try {
      await batchUpdateScores({ records: batchRecords })
      message.success(`成功保存 ${batchRecords.length} 条成绩`)
      setAdminDirtyIds(new Set())
      loadAdminData()
      loadAdminStats()
    } catch (err: any) {
      message.error(err.message || '保存失败')
    } finally {
      setAdminSaving(false)
    }
  }

  const handleAdminBatchDelete = async () => {
    if (adminSelectedIds.length === 0) return
    setAdminDeleting(true)
    try {
      const res = await batchDeleteTrainingLedgers(adminSelectedIds)
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(res.message || `已删除 ${res.data.deleted} 条台账记录`)
      setAdminSelectedIds([])
      loadAdminData()
      loadAdminStats()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    } finally {
      setAdminDeleting(false)
    }
  }

  const handleExportEvaluation = async () => {
    if (!filterDept) {
      message.warning('请先选择部门')
      return
    }
    if (!filterSubject) {
      message.warning('请先选择培训主题')
      return
    }
    if (adminTotal === 0) {
      message.warning('当前筛选条件下没有可导出的记录')
      return
    }
    setEvalExporting(true)
    try {
      // 按当前筛选条件拉取全量记录（非仅当前页），避免评估表人数/成绩统计失真
      // 后端 page_size 上限为 200，超过一页时按每页 200 循环累加取全
      const EXPORT_PAGE_SIZE = 200
      const records: AdminRecord[] = []
      for (let page = 1; ; page += 1) {
        const pageRes = await fetchTrainingLedgersAdmin({
          department: filterDept,
          training_subject: filterSubject,
          date_from: adminDateRange ? adminDateRange[0] : undefined,
          date_to: adminDateRange ? adminDateRange[1] : undefined,
          source_types: sourceTypes,
          page,
          page_size: EXPORT_PAGE_SIZE,
        })
        const pageRecords = pageRes.data || []
        records.push(...pageRecords)
        if (pageRecords.length < EXPORT_PAGE_SIZE) break
      }
      const uniqueEmployees = [...new Set(records.map(r => r.employee_number))]
      const scores = records.filter(r => r.assessment_result).map(r => ({ name: r.employee_name || r.employee_number, result: r.assessment_result }))
      // 成绩是自由文本（可填「合格/免考」等），非数字的归入「未分级」并提示：
      // NaN 比较全为 false，此前这类记录哪个档都不进，三档人数与考试人数对不上且无告警
      const numeric = scores.filter(s => !Number.isNaN(Number(s.result)))
      const unclassified = scores.length - numeric.length
      if (unclassified > 0) {
        message.warning(`有 ${unclassified} 条成绩不是数字（如「合格/免考」），未计入优秀/合格/不合格三档统计`)
      }
      const excellentCount = numeric.filter(s => Number(s.result) >= 90).length
      const qualifiedCount = numeric.filter(s => Number(s.result) >= 60 && Number(s.result) < 90).length
      const unqualifiedCount = numeric.filter(s => Number(s.result) < 60).length

      const r = await exportTrainingEvaluationReport({
        department: filterDept,
        training_subject: filterSubject,
        training_date: adminDateRange ? adminDateRange[0] : (records[0]?.training_date || undefined),
        training_method: records[0]?.training_method || '',
        trainer_name: records[0]?.trainer || '',
        expected_count: uniqueEmployees.length,
        actual_count: uniqueEmployees.length,
        exam_count: scores.length,
        excellent_count: excellentCount,
        qualified_count: qualifiedCount,
        unqualified_count: unqualifiedCount,
      })
      downloadBase64File(r.base64, r.filename)
      message.success(`评估表已导出（含 ${records.length} 条记录）`)
    } catch (err: any) {
      message.error(err.message || '导出失败')
    } finally {
      setEvalExporting(false)
    }
  }

  // ─── 一键生成年度培训总结（正文 + 附件 zip，按部门×品种切分） ───
  const handleExportAnnualSummary = () => {
    const year = dayjs().year()
    modal.confirm({
      title: `一键生成 ${year} 年度培训总结？`,
      content: (
        <div>
          <p>按当前账号授权范围生成：每个部门各一份（部门内有品种的按品种再切分），每份含正文与附件两份 Word，生成后打包 zip 下载。</p>
          <p>统计范围为部门自行组织的培训（二级转训、SOP 登记、部门自行登记）；SOP 培训只计入正文数字，不进附件明细。叙述段落保留模板原文，请在下载后用 Word 按当年实际情况修改。</p>
        </div>
      ),
      okText: '生成',
      onOk: async () => {
        try {
          const { blob, filename } = await exportAnnualTrainingSummary({ year })
          downloadBlob(blob, filename)
          message.success('年度培训总结已生成')
        } catch (err: any) {
          // review 15：无导出权限 / 后端 400（如没有可生成人员）要给到错误提示，别让确认框挂住
          message.error(err?.message || '生成年度培训总结失败')
        }
      },
    })
  }

  // ─── Employee: CRUD handlers ───
  const handlePrint = () => { window.print() }

  const handleExport = async () => {
    try {
      // 按来源过滤的页面（SOP 台账）导出同一来源口径，别把别的来源混进 Excel（review 15）
      const r = await exportTrainingLedger(employeeNumber, sourceTypes)
      downloadBase64File(r.base64, r.filename)
      message.success('导出成功')
    } catch (err: any) {
      message.error(err.message || '导出失败')
    }
  }

  const handleAdd = () => {
    const newRecord: TrainingLedgerRecord = {
      id: `new-${Date.now()}`,
      employee_number: employeeNumber,
      training_date: dayjs().format('YYYY-MM-DD'),
      training_subject: '',
      training_method: '',
      duration_hours: undefined,
      location: '',
      trainer: '',
      assessment_result: '',
      source_type: 'manual',
      remarks: '',
    }
    setRecords([newRecord, ...records])
    setEditingId(newRecord.id)
    setEditForm(newRecord)
  }

  const handleEdit = (record: TrainingLedgerRecord) => {
    // 切到别的行编辑时，未保存的 new- 草稿行一并移除，别留在列表里当幽灵空行
    setRecords((prev) => prev.filter((r) => !r.id.startsWith('new-') || r.id === record.id))
    setEditingId(record.id)
    setEditForm({ ...record })
  }

  const handleCancel = () => {
    setEditingId(null)
    setEditForm({})
    setRecords((prev) => prev.filter((r) => !r.id.startsWith('new-')))
  }

  const handleSave = async (record: TrainingLedgerRecord) => {
    if (!editForm.training_date || !editForm.training_subject) {
      message.warning('培训日期和培训课程不能为空')
      return
    }
    setSaving(true)
    try {
      const payload = {
        employee_number: employeeNumber,
        training_date: editForm.training_date!,
        training_subject: editForm.training_subject!,
        training_method: editForm.training_method || undefined,
        duration_hours: editForm.duration_hours || undefined,
        location: editForm.location || undefined,
        trainer: editForm.trainer || undefined,
        assessment_result: editForm.assessment_result || undefined,
        remarks: editForm.remarks || undefined,
      }

      if (record.id.startsWith('new-')) {
        const res = await createTrainingLedger(payload)
        setRecords((prev) => prev.map((r) => (r.id === record.id ? res.data : r)))
        message.success('创建成功')
      } else {
        const res = await updateTrainingLedger(record.id, payload)
        setRecords((prev) => prev.map((r) => (r.id === record.id ? res.data : r)))
        message.success('更新成功')
      }
      setEditingId(null)
      setEditForm({})
    } catch (err: any) {
      message.error(err.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async (record: TrainingLedgerRecord) => {
    if (record.id.startsWith('new-')) {
      setRecords((prev) => prev.filter((r) => r.id !== record.id))
      setEditingId(null)
      return
    }
    try {
      const r = await deleteTrainingLedger(record.id)
      if (!r.ok) {
        message.error(r.error)
        return
      }
      setRecords((prev) => prev.filter((r) => r.id !== record.id))
      message.success('删除成功')
    } catch (err: any) {
      message.error(err.message || '删除失败')
    }
  }

  const isEditing = (record: TrainingLedgerRecord) => editingId === record.id

  // ─── Employee view ───
  const displayRows = [...records]
  while (displayRows.length < 12) {
    displayRows.push({
      id: `blank-${displayRows.length}`,
      employee_number: employeeNumber,
      training_date: '',
      training_subject: '',
      source_type: 'manual',
    } as TrainingLedgerRecord)
  }

  // ══════════════════════════════════════════════════
  // Admin Mode
  // ══════════════════════════════════════════════════
  if (isAdminMode) {
    return (
      <div className="space-y-4">
        {/* 员工搜索入口 + 新建个人台账（原孤儿页 ledger/new 的入口） */}
        <div className="flex items-center gap-3">
          <Select
            showSearch
            placeholder="输入工号或姓名搜索员工，查看个人台账"
            value={undefined}
              style={{ width: 360 }}
              filterOption={false}
              onSearch={debouncedEmployeeSearch}
              onChange={(val) => { confirmDiscardDirty(() => goEmployeeLedger(val)) }}
            notFoundContent={searching ? <Spin size="small" /> : null}
            options={searchOptions}
            allowClear
          />
          {!sourceTypes?.length && (
            <Link href="/hr/training/ledger/new">
              <Button icon={<PlusOutlined />}>新建台账</Button>
            </Link>
          )}
        </div>

        {/* 筛选栏 */}
        <Card size="small">
          <Space wrap>
            <Select
              showSearch
              allowClear
              placeholder="部门筛选"
              value={filterDept}
              onChange={(v) => confirmDiscardDirty(() => { setFilterDept(v); setFilterSubject(undefined); setAdminPage(1) })}
              options={departments.map((d) => ({ label: d, value: d }))}
              style={{ width: 180 }}
            />
            <Select
              showSearch
              allowClear
              placeholder="培训内容筛选"
              value={filterSubject}
              onChange={(v) => confirmDiscardDirty(() => { setFilterSubject(v); setAdminPage(1) })}
              options={subjects.map((s) => ({ label: s, value: s }))}
              style={{ width: 240 }}
            />
            <DatePicker.RangePicker
              placeholder={['日期起', '日期止']}
              onChange={(dates) => confirmDiscardDirty(() => {
                if (dates && dates[0] && dates[1]) {
                  setAdminDateRange([dates[0].format('YYYY-MM-DD'), dates[1].format('YYYY-MM-DD')])
                } else { setAdminDateRange(null) }
                setAdminPage(1)
              })}
            />
            <Button icon={<ReloadOutlined />} onClick={() => confirmDiscardDirty(() => { loadAdminData(); loadAdminStats() })}>
              刷新
            </Button>
          </Space>
        </Card>

        {/* 统计卡片 */}
        {stats && (
          <Card size="small">
            <Row gutter={16}>
              <Col span={4}><Statistic title="总记录数" value={stats.total_count} /></Col>
              <Col span={4}><Statistic title="实到人数" value={stats.assessed_count} /></Col>
              <Col span={4}><Statistic title="合格人数" value={stats.qualified_count} styles={{ content: { color: '#3f8600' } }} /></Col>
              <Col span={4}><Statistic title="不合格人数" value={stats.unqualified_count} styles={{ content: { color: stats.unqualified_count > 0 ? '#cf1322' : undefined } }} /></Col>
              <Col span={4}><Statistic title="合格率" value={stats.pass_rate} /></Col>
              <Col span={4}><Statistic title="平均分" value={stats.avg_score ?? '-'} precision={1} /></Col>
            </Row>
          </Card>
        )}

        {/* 操作栏 */}
        <div className="flex justify-between items-center">
          <span className="text-gray-500 text-sm">
            共 {adminTotal} 条记录{adminDirtyIds.size > 0 ? `，${adminDirtyIds.size} 条已修改` : ''}
          </span>
          <Space>
            <Button type="primary" icon={<SaveOutlined />} onClick={handleAdminBatchSave}
              loading={adminSaving} disabled={adminDirtyIds.size === 0}>
              批量保存成绩
            </Button>
            {canImport && (
              <Popconfirm
                title={`确定删除选中的 ${adminSelectedIds.length} 条台账记录？`}
                description="删除后列表与统计中将不再显示"
                okButtonProps={{ danger: true }}
                onConfirm={handleAdminBatchDelete}
              >
                <Button danger icon={<DeleteOutlined />}
                  loading={adminDeleting} disabled={adminSelectedIds.length === 0}>
                  删除选中{adminSelectedIds.length > 0 ? ` (${adminSelectedIds.length})` : ''}
                </Button>
              </Popconfirm>
            )}
            {canImport && !sourceTypes?.length && (
              <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>导入</Button>
            )}
            <Button icon={<ExportOutlined />} onClick={handleExportEvaluation} disabled={!filterDept} loading={evalExporting}>
              导出效果评估表
            </Button>
            {!sourceTypes?.length && canExportSummary && (
              <Tooltip title="按当前账号授权范围，每个部门（品种）各一份正文 + 附件，打包 zip">
                <Button icon={<FileZipOutlined />} onClick={handleExportAnnualSummary}>
                  生成年度总结
                </Button>
              </Tooltip>
            )}
          </Space>
        </div>

        {/* 台账表格 */}
        <Table
          dataSource={adminRecords}
          rowKey="id"
          loading={adminLoading}
          size="small"
          scroll={{ x: 1000 }}
          rowSelection={canImport ? {
            selectedRowKeys: adminSelectedIds,
            onChange: (keys) => setAdminSelectedIds(keys as string[]),
            preserveSelectedRowKeys: true,
          } : undefined}
          pagination={{
            current: adminPage,
            pageSize: adminPageSize,
            total: adminTotal,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50', '100'],
            onChange: (p, ps) => confirmDiscardDirty(() => { setAdminPage(p); setAdminPageSize(ps) }),
            showTotal: (t) => `共 ${t} 条`,
          }}
          columns={[
            { title: '工号', dataIndex: 'employee_number', width: 90 },
            { title: '姓名', dataIndex: 'employee_name', width: 70 },
            { title: '部门', dataIndex: 'department', width: 100, ellipsis: true },
            { title: '培训日期', dataIndex: 'training_date', width: 100 },
            { title: '培训内容', dataIndex: 'training_subject', width: 180, ellipsis: true },
            { title: '培训方式', dataIndex: 'training_method', width: 80 },
            { title: '课时', dataIndex: 'duration_hours', width: 60, render: (v: number | null) => v ?? '' },
            { title: '培训师', dataIndex: 'trainer', width: 100, ellipsis: true },
            {
              title: '考核成绩', dataIndex: 'assessment_result', width: 120,
              render: (v: string | null, record: AdminRecord) => (
                <Input
                  size="small"
                  placeholder="成绩"
                  value={adminEditMap[record.id] ?? v ?? ''}
                  onChange={(e) => handleAdminScoreChange(record.id, e.target.value)}
                  style={adminDirtyIds.has(record.id) ? { borderColor: '#faad14' } : undefined}
                />
              ),
            },
            { title: '来源', dataIndex: 'source_type', width: 80, render: (v: string | null | undefined) => SOURCE_TYPE_LABELS[v ?? ''] ?? '手动' },
          ]}
        />
      </div>
    )
  }

  // ══════════════════════════════════════════════════
  // Employee Mode (原有逻辑)
  // ══════════════════════════════════════════════════
  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <Spin size="large" description="加载中..." />
      </div>
    )
  }

  if (!person && employeeNumber) {
    return (
      <div className="space-y-4">
        <Button icon={<ArrowLeftOutlined />} onClick={() => router.push(ledgerBasePath)}>
          返回台账列表
        </Button>
        <div className="flex flex-col items-center justify-center py-10 text-gray-400">
          <p>培训人员名单里找不到工号为 {employeeNumber} 的员工，请重新搜索</p>
        </div>
        <div className="max-w-md mx-auto">
          <Select showSearch placeholder="输入工号或姓名搜索员工" style={{ width: '100%' }}
            value={undefined}
              filterOption={false}
              onSearch={debouncedEmployeeSearch}
            onChange={(val) => { goEmployeeLedger(val) }}
              notFoundContent={searching ? <Spin size="small" /> : null}
            options={searchOptions} />
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* 返回台账列表 + 搜索员工 */}
      <div className="flex flex-wrap items-center gap-4">
        <Button icon={<ArrowLeftOutlined />} onClick={() => router.push(ledgerBasePath)}>
          返回台账列表
        </Button>
        <Select
          showSearch
          placeholder="输入工号或姓名搜索员工"
          value={employeeNumber || undefined}
            style={{ width: 320 }}
            filterOption={false}
            onSearch={debouncedEmployeeSearch}
            onChange={(val) => { goEmployeeLedger(val) }}
            notFoundContent={searching ? '搜索中...' : null}
          options={searchOptions}
          allowClear
        />
      </div>

      <div className="no-print flex flex-wrap items-center gap-4">
        <Button icon={<PrinterOutlined />} onClick={handlePrint}>打印</Button>
        <Button icon={<ExportOutlined />} onClick={handleExport}>导出</Button>
        {!sourceTypes?.length && (
          <Button type="primary" icon={<PlusOutlined />} onClick={handleAdd} disabled={!!editingId}>
            添加培训记录
          </Button>
        )}
        <Space>
          <DatePicker placeholder="日期起" value={dateFrom ? dayjs(dateFrom) : null}
            onChange={(d) => setDateFrom(d ? d.format('YYYY-MM-DD') : null)} />
          <span>~</span>
          <DatePicker placeholder="日期止" value={dateTo ? dayjs(dateTo) : null}
            onChange={(d) => setDateTo(d ? d.format('YYYY-MM-DD') : null)} />
        </Space>
      </div>

      <div id="print-area" className="print-area">
        <Card className="training-ledger-preview" variant="borderless">
          <table className="w-full border-collapse text-sm" style={{ tableLayout: 'fixed' }}>
            <colgroup>
              <col style={{ width: '10%' }} /><col style={{ width: '30%' }} /><col style={{ width: '10%' }} />
              <col style={{ width: '10%' }} /><col style={{ width: '20%' }} /><col style={{ width: '10%' }} />
              <col style={{ width: '10%' }} />
            </colgroup>
            <tbody>
              <tr><td colSpan={7} className="text-xs text-gray-500 text-right py-1">QR.SOP.PM.003/18（格式）P6/12</td></tr>
              <tr><td colSpan={7} className="text-center text-lg font-bold border border-gray-300 py-2">丽珠集团福州福兴医药有限公司</td></tr>
              <tr><td colSpan={7} className="text-center text-base font-semibold border border-gray-300 py-2">员工培训台账</td></tr>
              <tr>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">姓　名</td>
                <td className="border border-gray-300 px-2 py-2 text-center">{person?.name || ''}</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">性　别</td>
                <td className="border border-gray-300 px-2 py-2 text-center">{person?.gender || ''}</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">工 作 卡 号</td>
                <td colSpan={2} className="border border-gray-300 px-2 py-2 text-center">{person?.employee_number || ''}</td>
              </tr>
              <tr>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">部　门</td>
                <td className="border border-gray-300 px-2 py-2 text-center">{person?.department || ''}</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">岗 位/职 务</td>
                <td className="border border-gray-300 px-2 py-2 text-center">{person?.position || ''}</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">入 厂 时 间</td>
                {/* 入厂时间与导出同一口径：入厂日期优先，名单里没有入厂日期时用入职日期 */}
                <td colSpan={2} className="border border-gray-300 px-2 py-2 text-center">{person?.factory_entry_date || person?.hire_date || ''}</td>
              </tr>
              <tr>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">岗 位 变 动</td>
                <td colSpan={6} rowSpan={2} className="border border-gray-300 px-2 py-2 align-top">{person?.transfer_history || '无'}</td>
              </tr>
              <tr><td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">记　录</td></tr>
              <tr>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">年月日</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">培训课程</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">培训方式</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">课 时</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">培训单位/培训师</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center">考核成绩</td>
                <td className="bg-gray-50 font-medium border border-gray-300 px-2 py-2 text-center no-print">操作</td>
              </tr>
              {displayRows.map((record) => {
                const editing = isEditing(record)
                const isBlank = record.id.startsWith('blank-')
                return (
                  <tr key={record.id}>
                    <td className="border border-gray-300 px-1 py-1">
                      {editing ? (
                        <DatePicker size="small" style={{ width: '100%' }}
                          value={editForm.training_date ? dayjs(editForm.training_date) : null}
                          onChange={(d) => setEditForm((prev) => ({ ...prev, training_date: d ? d.format('YYYY-MM-DD') : '' }))} />
                      ) : (<span className="px-1">{record.training_date || ''}</span>)}
                    </td>
                    <td className="border border-gray-300 px-1 py-1">
                      {editing ? (
                        <Input size="small" value={editForm.training_subject || ''}
                          onChange={(e) => setEditForm((prev) => ({ ...prev, training_subject: e.target.value }))} />
                      ) : (<span className="px-1">{record.training_subject || ''}</span>)}
                    </td>
                    <td className="border border-gray-300 px-1 py-1">
                      {editing ? (
                        <Select size="small" style={{ width: '100%' }} value={editForm.training_method || undefined}
                          onChange={(val) => setEditForm((prev) => ({ ...prev, training_method: val }))}
                          options={METHOD_OPTIONS.map((m) => ({ label: m, value: m }))} allowClear />
                      ) : (<span className="px-1">{record.training_method || ''}</span>)}
                    </td>
                    <td className="border border-gray-300 px-1 py-1">
                      {editing ? (
                        <Input size="small" type="number" step={0.5} value={editForm.duration_hours ?? ''}
                          onChange={(e) => setEditForm((prev) => ({ ...prev, duration_hours: e.target.value ? parseFloat(e.target.value) : undefined }))} />
                      ) : (<span className="px-1">{record.duration_hours ?? ''}</span>)}
                    </td>
                    <td className="border border-gray-300 px-1 py-1">
                      {editing ? (
                        <Input size="small" value={editForm.trainer || ''}
                          onChange={(e) => setEditForm((prev) => ({ ...prev, trainer: e.target.value }))} />
                      ) : (<span className="px-1">{record.trainer || ''}</span>)}
                    </td>
                    <td className="border border-gray-300 px-1 py-1">
                      {editing ? (
                        <Input size="small" value={editForm.assessment_result || ''}
                          onChange={(e) => setEditForm((prev) => ({ ...prev, assessment_result: e.target.value }))} />
                      ) : (<span className="px-1">{record.assessment_result || ''}</span>)}
                    </td>
                    <td className="border border-gray-300 px-1 py-1 text-center no-print">
                      {isBlank ? null : editing ? (
                        <Space size="small">
                          <Tooltip title="保存">
                            <Button type="primary" size="small" icon={<SaveOutlined />} loading={saving} onClick={() => handleSave(record)} aria-label="保存" />
                          </Tooltip>
                          <Button size="small" onClick={handleCancel}>取消</Button>
                        </Space>
                      ) : (
                        <Space size="small">
                          <Tooltip title="编辑">
                            <Button size="small" icon={<EditOutlined />} onClick={() => handleEdit(record)} aria-label="编辑" />
                          </Tooltip>
                          <Popconfirm title="确认删除？" onConfirm={() => handleDelete(record)}>
                            <Tooltip title="删除">
                              <Button size="small" danger icon={<DeleteOutlined />} aria-label="删除" />
                            </Tooltip>
                          </Popconfirm>
                        </Space>
                      )}
                    </td>
                  </tr>
                )
              })}
              <tr><td colSpan={7} className="border border-gray-300 px-2 py-2 text-xs text-gray-500">备注：笔试考核设置为满分100分，考试合格线为80分。</td></tr>
            </tbody>
          </table>
        </Card>
      </div>

      <style jsx global>{`
        @media print { body * { visibility: hidden; } #print-area, #print-area * { visibility: visible; } #print-area { position: absolute; left: 0; top: 0; width: 100%; } .no-print { display: none !important; } .ant-card { border: none !important; box-shadow: none !important; } .ant-card-body { padding: 0 !important; } }
      `}</style>

      <LedgerImportModal
        open={importOpen}
        ledger="training"
        label="培训台账"
        onClose={() => setImportOpen(false)}
        onSuccess={() => confirmDiscardDirty(() => { loadAdminData(); loadAdminStats() })}
      />
    </div>
  )
}
