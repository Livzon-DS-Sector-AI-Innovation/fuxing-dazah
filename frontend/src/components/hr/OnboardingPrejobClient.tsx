'use client'

import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { Alert, App, Button, Card, Empty, Input, Modal, Select, Space, DatePicker, Spin, Switch, Tag, Typography } from 'antd'
import { CloseOutlined, DownloadOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { TrainingCandidate } from '@/types/hr'
import { downloadBase64File } from '@/lib/hr'
import { fetchSopPositionDetail, fetchSopPositions, fetchSopSectionDetail, fetchSopSections } from '@/lib/api/hr/sopDirectory'
import {
  fetchTrainingCandidates,
  fetchTrainers,
  downloadPrejobTrainingPlan,
  downloadEmployeeTrainingRecord,
  downloadWorkPermit,
  checkExistingTrainingLedgers,
  createTrainingLedger,
} from '@/actions/hr'

const CELL = { border: '1px solid #999', padding: '6px 10px', fontSize: '13px' } as const
const LABEL = { ...CELL, background: '#f5f5f5', fontWeight: 600, textAlign: 'center' as const, width: '15%' }
const VALUE = { ...CELL }

// 培训内容行：引用岗位在新目录里关联的 SOP（逐份一行），培训管理员可在表格里删行/补自定义行。
interface PlanRow {
  id: string
  sop_number: string
  file_name: string
  /** 适用对象分组名（品种/车间等），自定义行为「自定义」 */
  group_label?: string
  department: string
  trainer?: string | null
  training_method?: string | null
}

interface SopRowProps {
  item: PlanRow
  index: number
  planDate?: string
  trainer?: string
  method?: string
  trainerOptions: { value: string; label: string }[]
  onRemove: (id: string) => void
  onPlanDateChange: (id: string, value: string) => void
  onTrainerChange: (id: string, value: string) => void
  onMethodChange: (id: string, value: string) => void
}

/** 培训内容行（review 2nd-8）：React.memo——行数多时填一格只重渲染这一行，
 *  回调全部由父组件给稳定的按 id 函数，避免整表每次重渲染。 */
const SopTrainingRow = memo(function SopTrainingRow({
  item, index, planDate, trainer, method, trainerOptions,
  onRemove, onPlanDateChange, onTrainerChange, onMethodChange,
}: SopRowProps) {
  return (
    <tr>
      <td style={{...CELL, textAlign: 'center'}}>
        {index + 1}
        <Button
          className="no-print"
          type="text"
          size="small"
          icon={<CloseOutlined />}
          title="从本次计划移除（不影响岗位目录里的关联）"
          onClick={() => onRemove(item.id)}
        />
      </td>
      <td style={CELL} colSpan={4}>
        {item.group_label && <Tag style={{ marginInlineEnd: 4 }}>{item.group_label}</Tag>}
        {item.sop_number ? `${item.sop_number} ` : ''}{item.file_name || ''}
      </td>
      <td style={CELL} colSpan={2}>
        <DatePicker size="small" style={{ width: '100%' }} placeholder="完成期限"
          value={planDate ? dayjs(planDate) : null}
          onChange={(d) => onPlanDateChange(item.id, d ? d.format('YYYY-MM-DD') : '')} />
      </td>
      <td style={CELL} colSpan={2}>
        <Select size="small" value={trainer || undefined}
          onChange={v => onTrainerChange(item.id, v)}
          options={trainerOptions} placeholder="选培训师" style={{ width: '100%' }}
          showSearch filterOption={(input, option) => (option?.label||'').toLowerCase().includes(input.toLowerCase())} />
      </td>
      <td style={CELL}>
        <Select size="small" value={method || undefined}
          onChange={v => onMethodChange(item.id, v)}
          options={[{value:'面授',label:'面授'},{value:'自学',label:'自学'},{value:'自学+面授',label:'自学+面授'}]}
          placeholder="选择" style={{ width: '100%' }} />
      </td>
      <td style={CELL}></td><td style={CELL}></td><td style={CELL}></td>
    </tr>
  )
})

export default function OnboardingPrejobClient() {
  const { message, modal } = App.useApp()
  const [employees, setEmployees] = useState<TrainingCandidate[]>([])
  const [loading, setLoading] = useState(false)
  const [selectedEmployeeId, setSelectedEmployeeId] = useState<string | null>(null)
  // 已选员工单独保存：再次搜索会整体替换 employees，不能只靠 employees.find 取当前员工
  const [selectedEmployee, setSelectedEmployee] = useState<TrainingCandidate | null>(null)
  // 与入职台账页同口径：默认只列当年的在职员工（入职年份或最近职位变动年份命中）；
  // 已完成入职培训的默认隐藏。转岗/晋升者由后端自动重置回待培训名单
  const [hireYear, setHireYear] = useState<number | undefined>(new Date().getFullYear())
  const [showCompleted, setShowCompleted] = useState(false)
  const [hireYears, setHireYears] = useState<number[]>([])
  const [downloadingWord, setDownloadingWord] = useState(false)
  const [downloadingRecord, setDownloadingRecord] = useState(false)
  const [downloadingPermit, setDownloadingPermit] = useState(false)
  const [selectedSops, setSelectedSops] = useState<PlanRow[]>([])
  // 培训岗位：岗位目录里该部门挂了板块的岗位（检验员这类真岗位），手动下拉选择（档案岗位名与
  // 岗位目录是两套体系，不自动匹配）；一个都没挂时回退到文件板块（板块兜底，培训内容=该板块全部文件）
  interface TrainingOption { key: string; name: string; id: string; isSection: boolean }
  const [trainingOptions, setTrainingOptions] = useState<TrainingOption[]>([])
  const [trainingPosition, setTrainingPosition] = useState<string | undefined>(undefined)
  // Select 的 value 是选项 key（p:岗位id / s:板块id）；写进表格与导出文件的是岗位名
  const trainingPositionName = trainingOptions.find((o) => o.key === trainingPosition)?.name
  const [positionsLoading, setPositionsLoading] = useState(false)
  // 岗位培训内容（关联的 SOP 明细）加载中
  const [sopsLoading, setSopsLoading] = useState(false)
  // 自定义培训内容行（SOP 清单之外补一行，如公司制度等）
  const [customRowOpen, setCustomRowOpen] = useState(false)
  const [customRowName, setCustomRowName] = useState('')
  const [trainers, setTrainers] = useState<{value:string,label:string}[]>([])

  // 请求序号守卫：慢响应回来时若已有更新的查询，丢弃旧结果
  const loadSeq = useRef(0)
  const keywordRef = useRef<string | undefined>(undefined)
  // 已选员工的同步镜像：刷新名单时要把它保留在选项里，但不能因此触发重新查询
  const selectedRef = useRef<TrainingCandidate | null>(null)
  // 培训内容请求序号守卫：快速切换岗位时丢弃旧岗位的响应
  const sopLoadSeq = useRef(0)

  // 转岗/晋升员工按最近一次异动的目标部门/岗位取培训口径（transfers 降序，[0] 最近一次）。
  // 异动记录不回写员工档案，档案同步跟进前以异动目标为准
  const latestTransfer = selectedEmployee?.transfers[0] ?? null
  const effectiveDepartment = latestTransfer?.to_department || selectedEmployee?.department || ''
  const effectivePosition = latestTransfer?.to_position || selectedEmployee?.position || ''

  const loadEmployees = useCallback(async (keyword?: string) => {
    keywordRef.current = keyword
    const seq = ++loadSeq.current
    setLoading(true)
    try {
      const d = await fetchTrainingCandidates({ keyword, year: hireYear, includeCompleted: showCompleted })
      if (seq !== loadSeq.current) return
      // 年份选项随候选人一起下发（入职年份 ∪ 最近异动年份）：与候选人是同一批人、同一个数据范围。
      // 以前另调入职台账的筛选选项接口，那个接口要入职台账读权限，纯培训角色拿不到
      if (d.meta?.years) setHireYears(d.meta.years)
      const list = d.data || []
      // 已选员工不在新名单里（写入台账后被隐藏、或搜索词不匹配）时保留其选项，否则下拉框只能显示原始 id
      const sel = selectedRef.current
      setEmployees(sel && !list.some((e) => e.id === sel.id) ? [sel, ...list] : list)
    } catch (err) {
      if (seq === loadSeq.current) {
        message.error('加载失败: ' + (err instanceof Error ? err.message : '未知错误'))
      }
    } finally { if (seq === loadSeq.current) setLoading(false) }
  }, [hireYear, showCompleted, message])

  // 首次加载及年份/开关变化时重新查询，沿用当前搜索词
  useEffect(() => { loadEmployees(keywordRef.current) }, [loadEmployees])

  const handleSearch = async (keyword: string) => {
    loadEmployees(keyword.trim() || undefined)
  }

  // 选中员工后，按其（异动后）部门加载岗位目录里的培训岗位供手动选择；
  // 该部门一个挂了板块的岗位都没有时，回退列出文件板块（板块兜底，给岗位勾上板块后自然切回岗位）。
  // 员工再次切换后丢弃上一次请求的响应，避免把上一名员工的培训内容填进来
  // （加载态在 handleSelectEmployee 里进入，effect 只负责回填结果）
  useEffect(() => {
    if (!selectedEmployee) return
    const dept = effectiveDepartment
    let outdated = false
    const load = async () => {
      const posRes = await fetchSopPositions({ department: dept })
      // 只列挂了板块的岗位：岗位目录同时是培训名单的职位来源（存量职位从人事职位表同步进来），
      // 没挂板块的岗位带不出培训内容，列出来选了是空的
      const positions = (posRes.data || []).filter((p) => p.section_count > 0)
      if (positions.length > 0) {
        return positions.map((p) => ({ key: `p:${p.id}`, name: p.name, id: p.id, isSection: false }))
      }
      const secRes = await fetchSopSections({ department: dept }).catch(() => ({ data: [] }))
      return (secRes.data || []).map((sec) => ({ key: `s:${sec.id}`, name: sec.name, id: sec.id, isSection: true }))
    }
    load()
      .then((options) => {
        if (!outdated) setTrainingOptions(options)
      })
      .catch((err) => {
        if (outdated) return
        message.error('加载培训岗位失败: ' + (err instanceof Error ? err.message : '未知错误'))
      })
      .finally(() => { if (!outdated) setPositionsLoading(false) })
    return () => { outdated = true }
  }, [selectedEmployeeId])

  // 加载培训师列表（只取名字和部门拼下拉标签，挂载时拉一次）
  useEffect(() => {
    fetchTrainers({ page_size: 200 })
      .then(res => setTrainers(((res.data || []) as { name?: string; department?: string }[]).map((t) => ({ value: t.name || '', label: `${t.name}(${t.department})` }))))
      .catch(() => {})
  }, [])

  const [sopMethods, setSopMethods] = useState<Record<string, string>>({})
  const [sopTrainers, setSopTrainers] = useState<Record<string, string>>({})
  const [sopPlanDates, setSopPlanDates] = useState<Record<string, string>>({})

  // 切换员工：清空上一名员工残留的培训方式/培训师/完成期限及培训明细
  const handleSelectEmployee = (id: string) => {
    const emp = employees.find((e) => e.id === id) || null
    setSelectedEmployeeId(emp ? id : null)
    setSelectedEmployee(emp)
    selectedRef.current = emp
    setSelectedSops([])
    setTrainingOptions([])
    setTrainingPosition(undefined)
    // 选中即进入「加载培训岗位」状态，结果由下面的 effect 回填
    setPositionsLoading(!!emp)
    setSopMethods({})
    setSopTrainers({})
    setSopPlanDates({})
    // review 2nd-5：让上一位员工的在途培训内容请求失效——否则 A 的响应会把 A 的
    // 培训内容填进 B 的计划表（此前序号守卫只在切换岗位时递增，换员工不失效）
    sopLoadSeq.current += 1
    setSopsLoading(false)
  }

  // 切换培训岗位：岗前培训计划只列大类（板块，如「产品标准」「物料标准」），每行一个大类；
  // 明细（SOP 编号）不进计划表，归「岗位清单目录」。上一岗位填过的培训方式/培训师/完成期限一并清空
  const handleTrainingPositionChange = (key: string) => {
    setTrainingPosition(key)
    setSopMethods({})
    setSopTrainers({})
    setSopPlanDates({})
    const option = trainingOptions.find((o) => o.key === key)
    if (!option || !selectedEmployee) {
      setSelectedSops([])
      return
    }
    const seq = ++sopLoadSeq.current
    setSopsLoading(true)
    const loadDetail = option.isSection
      ? fetchSopSectionDetail(option.id)
      : fetchSopPositionDetail(option.id)
    loadDetail
      .then((res) => {
        if (seq !== sopLoadSeq.current) return
        // 大类（板块）去重成行：岗位挂的板块（兜底板块=它自己），每行一个大类，
        // 标签上带该大类的文件数；SOP 明细归岗位清单目录
        const sectionCounts = new Map<string, number>()
        for (const group of res.data.groups || []) {
          const name = 'section_name' in group && group.section_name
            ? group.section_name
            : option.isSection
              ? option.name
              : group.label
          sectionCounts.set(name, (sectionCounts.get(name) ?? 0) + (group.items || []).length)
        }
        const rows: PlanRow[] = [...sectionCounts].map(([name, count]) => ({
          id: `section-${name}`,
          sop_number: '',
          file_name: name,
          group_label: `${count} 份文件`,
          department: effectiveDepartment,
        }))
        setSelectedSops(rows)
        if (!rows.length) {
          message.info(
            option.isSection
              ? `「${option.name}」板块下还没有文件，请先在 SOP 目录的「文件板块」里添加`
              : `「${option.name}」还没有关联板块，请先在 SOP 目录的「岗位目录」里给该岗位勾选文件板块`,
          )
        }
      })
      .catch((err) => {
        if (seq !== sopLoadSeq.current) return
        setSelectedSops([])
        message.error('加载培训内容失败: ' + (err instanceof Error ? err.message : '未知错误'))
      })
      .finally(() => { if (seq === sopLoadSeq.current) setSopsLoading(false) })
  }

  // 删掉一行培训内容：引用的行只是从本次计划中移除，不影响岗位目录里的关联
  // （review 2nd-8：行级回调全部稳定引用，配合 React.memo 行组件只重渲染改动行）
  const handleRemoveRow = useCallback((rowId: string) => {
    setSelectedSops((prev) => prev.filter((s) => s.id !== rowId))
    setSopMethods((prev) => { const next = { ...prev }; delete next[rowId]; return next })
    setSopTrainers((prev) => { const next = { ...prev }; delete next[rowId]; return next })
    setSopPlanDates((prev) => { const next = { ...prev }; delete next[rowId]; return next })
  }, [])
  const handlePlanDateChange = useCallback((id: string, value: string) => {
    setSopPlanDates(prev => ({ ...prev, [id]: value }))
  }, [])
  const handleTrainerChange = useCallback((id: string, value: string) => {
    setSopTrainers(prev => ({ ...prev, [id]: value }))
  }, [])
  const handleMethodChange = useCallback((id: string, value: string) => {
    setSopMethods(prev => ({ ...prev, [id]: value }))
  }, [])

  // 加一行自定义培训内容（不在 SOP 清单里的事项，如公司制度等）
  const addCustomRow = () => {
    const name = customRowName.trim()
    if (!name) {
      message.warning('请输入培训内容名称')
      return
    }
    setSelectedSops((prev) => [...prev, {
      id: `custom-${Date.now()}`,
      sop_number: '',
      file_name: name,
      group_label: '自定义',
      department: effectiveDepartment,
    }])
    setCustomRowOpen(false)
    setCustomRowName('')
  }

  const buildItems = () => selectedSops.map(s => ({
    sop_number: s.sop_number || '',
    file_name: s.file_name || '',
    content: s.file_name || '',
    method: sopMethods[s.id] || '',
    trainer: sopTrainers[s.id] || '',
    plan_date: sopPlanDates[s.id] || '',
  }))

  const handleExportPlan = async () => {
    if (!selectedEmployee) return message.warning('请先选择员工')
    setDownloadingWord(true)
    try {
      const r = await downloadPrejobTrainingPlan(
        selectedEmployee.employee_id || selectedEmployee.id,
        selectedEmployee.name || 'employee',
        buildItems(),
        trainingPositionName,
      )
      downloadBase64File(r.base64, r.filename)
      message.success('导出成功')
    } catch (err) { message.error((err as Error)?.message || '导出失败') }
    finally { setDownloadingWord(false) }
  }

  const handleExportRecord = async () => {
    if (!selectedEmployee) return message.warning('请先选择员工')
    setDownloadingRecord(true)
    try {
      const items = buildItems()
      const r = await downloadEmployeeTrainingRecord(
        selectedEmployee.employee_number,
        selectedEmployee.name,
        items,
        trainingPositionName,
      )
      downloadBase64File(r.base64, r.filename)
      message.success('导出成功')
      // 与培训台账联动：导出的培训记录顺势写入台账（此前纯下载零联动）
      const ledgerItems = items.filter((it) => it.plan_date && it.content)
      const skipped = items.length - ledgerItems.length
      if (ledgerItems.length === 0) {
        if (items.length > 0) {
          message.info('培训内容均未填「完成期限」，无法写入培训台账（台账需培训日期）')
        }
        return
      }
      // 写入前查重：同日期同主题已有记录的条目不再创建（创建接口本身不查重，重复导出会产生重复记录）
      const dupKeys = new Set<string>()
      const groups = Array.from(new Set(ledgerItems.map((it) => `${it.plan_date}\u0000${it.content}`)))
      try {
        const checks = await Promise.all(groups.map(async (g) => {
          const [training_date, training_subject] = g.split('\u0000')
          const r = await checkExistingTrainingLedgers({
            training_date, training_subject, employee_numbers: [selectedEmployee.employee_number],
          })
          return r.data?.employee_numbers?.length ? g : null
        }))
        checks.filter((g): g is string => !!g).forEach((g) => dupKeys.add(g))
      } catch {
        // 查重失败不阻断流程（按「无重复」继续）
      }
      const freshItems = ledgerItems.filter((it) => !dupKeys.has(`${it.plan_date}\u0000${it.content}`))
      if (freshItems.length === 0) {
        message.info('这些培训记录当天已在培训台账中，无需重复写入')
        return
      }
      const dupCount = ledgerItems.length - freshItems.length

      modal.confirm({
        title: '写入培训台账',
        content: `是否将本次导出的 ${freshItems.length} 条培训记录写入培训台账？${
          skipped > 0 ? `（${skipped} 条缺完成期限将跳过）` : ''
        }${dupCount > 0 ? `（${dupCount} 条当天已有同主题记录，将跳过）` : ''}`,
        okText: '写入台账',
        cancelText: '仅导出',
        onOk: async () => {
          let ok = 0
          for (const it of freshItems) {
            try {
              await createTrainingLedger({
                employee_number: selectedEmployee.employee_number,
                training_date: it.plan_date,
                training_subject: it.content,
                training_method: it.method || undefined,
                trainer: it.trainer || undefined,
                source_type: 'prejob_export',
                remarks: '入职培训记录表导出写入',
              })
              ok += 1
            } catch { /* 逐条容错，失败汇总 */ }
          }
          if (ok === freshItems.length) {
            message.success(`已写入培训台账 ${ok} 条；该员工已完成入职培训，默认不再出现在待培训名单`)
          } else {
            message.warning(`写入台账 ${ok}/${freshItems.length} 条，失败的条目请到台账页手动补录`)
          }
          // 写入即视为完成入职培训：刷新名单使其默认隐藏（已选员工仍保留在选项里，可继续导出）
          if (ok > 0) loadEmployees(keywordRef.current)
        },
      })
    } catch (err) { message.error((err as Error)?.message || '导出失败') }
    finally { setDownloadingRecord(false) }
  }

  const handleExportPermit = async () => {
    if (!selectedEmployee) return message.warning('请先选择员工')
    setDownloadingPermit(true)
    try {
      const r = await downloadWorkPermit(
        selectedEmployee.employee_number,
        selectedEmployee.name,
        buildItems(),
      )
      downloadBase64File(r.base64, r.filename)
      message.success('导出成功')
    } catch (err) { message.error((err as Error)?.message || '导出失败') }
    finally { setDownloadingPermit(false) }
  }

  return (
    <div className="space-y-4">
      <Card>
        <Space wrap size="middle">
          <Select
            showSearch
            placeholder="输入工号或姓名搜索员工"
            value={selectedEmployeeId || undefined}
            onChange={handleSelectEmployee}
            options={employees.map((e) => ({
              value: e.id,
              label: (
                <span className="flex items-center gap-1.5">
                  {/* 文字可截断，标签固定在右侧，不会被行尾省略号吞掉 */}
                  <span className="min-w-0 flex-1 truncate">
                    {`${e.employee_number} - ${e.name} (${e.department}) [${e.source || '新入职'}]`}
                  </span>
                  {/* 转岗/晋升等职位变动后需重新培训：异动员工在待培训名单里带标记 */}
                  {!e.prejob_completed && e.transfers.length > 0 && (
                    <Tag color="orange" style={{ marginInlineEnd: 0 }}>{e.transfers[0].transfer_type}重训</Tag>
                  )}
                  {e.prejob_completed && <Tag color="green" style={{ marginInlineEnd: 0 }}>已完成</Tag>}
                </span>
              ),
            }))}
            onSearch={handleSearch}
            loading={loading}
            filterOption={false}
            // 固定宽度：只设最小宽度时会随选中项文字长度变宽，工具栏跟着跳行
            style={{ width: 320 }}
          />
          <Select
            placeholder="年份"
            allowClear
            value={hireYear}
            onChange={setHireYear}
            // 年份语义：入职年份或最近职位变动年份（异动重训的老员工按异动年份命中）
            options={Array.from(new Set([new Date().getFullYear(), ...hireYears]))
              .sort((a, b) => b - a)
              .map((y) => ({ value: y, label: `${y} 年` }))}
            style={{ width: 130 }}
          />
          <label className="flex items-center gap-1.5 whitespace-nowrap text-sm">
            <Switch size="small" checked={showCompleted} onChange={setShowCompleted} />
            显示已完成培训
          </label>
          <Button type="primary" icon={<DownloadOutlined />} onClick={handleExportPlan} loading={downloadingWord} disabled={!selectedEmployee}>导出岗前培训计划</Button>
          <Button icon={<DownloadOutlined />} onClick={handleExportRecord} loading={downloadingRecord} disabled={!selectedEmployee}>导出培训记录</Button>
          <Button icon={<DownloadOutlined />} onClick={handleExportPermit} loading={downloadingPermit} disabled={!selectedEmployee}>导出上岗证</Button>
        </Space>
      </Card>

      {/* 选中员工有职位变动时提示需重新培训（transfers 按生效日期降序，[0] 为最近一次；打印时隐藏） */}
      {selectedEmployee && selectedEmployee.transfers.length > 0 && (
        <Alert
          className="no-print"
          type="warning"
          showIcon
          title={`该员工于 ${selectedEmployee.transfers[0].effective_date || '—'} 由 ${selectedEmployee.transfers[0].from_department || '—'} / ${selectedEmployee.transfers[0].from_position || '—'} ${selectedEmployee.transfers[0].transfer_type}至 ${selectedEmployee.transfers[0].to_department || '—'} / ${selectedEmployee.transfers[0].to_position || '—'}，按新岗位需重新参加入职培训。`}
        />
      )}

      {/* 未选员工时的空状态（打印时隐藏） */}
      {!selectedEmployee && (
        <Card className="no-print">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="请先选择员工" />
        </Card>
      )}

      {selectedEmployee && (
        <div id="print-area" className="space-y-6">
          {/* ===== Part I: 员工概况 (匹配模板) ===== */}
          <Card className="no-print-padding">
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <colgroup>
                <col style={{ width: '16%' }} /><col style={{ width: '17%' }} />
                <col style={{ width: '16%' }} /><col style={{ width: '17%' }} />
                <col style={{ width: '16%' }} /><col style={{ width: '18%' }} />
              </colgroup>
              <tbody>
                <tr>
                  <td colSpan={6} style={{...CELL, textAlign: 'center', fontWeight: 700, background: '#e8e8e8'}}>
                    第一部分：员工概况 Part I: Description of the employee
                  </td>
                </tr>
                <tr>
                  <td style={LABEL}>姓名<br/>Name</td><td style={VALUE}>{selectedEmployee.name}</td>
                  <td style={LABEL}>学历<br/>Education</td><td style={VALUE}>{selectedEmployee.education || ''}</td>
                  <td style={LABEL}>类别<br/>Type</td><td style={VALUE}>{latestTransfer ? latestTransfer.transfer_type : (selectedEmployee.source || '新入职')}</td>
                </tr>
                <tr>
                  <td style={LABEL}>毕业院校<br/>Graduation school</td><td style={VALUE}>{selectedEmployee.school || ''}</td>
                  <td style={LABEL}></td><td style={VALUE}></td>
                  <td style={LABEL}>毕业时间<br/>Graduation time</td><td style={VALUE}>{selectedEmployee.graduation_date || ''}</td>
                </tr>
                <tr>
                  <td style={LABEL}>部门<br/>Dept.</td><td style={VALUE}>{effectiveDepartment}</td>
                  {/* 与导出文件一致：选了培训岗位写培训岗位，否则写实际岗位 */}
                  <td style={LABEL}>拟定岗位<br/>Intended post</td><td style={VALUE}>{trainingPositionName || effectivePosition}</td>
                  <td style={LABEL}>职称<br/>Title</td><td style={VALUE}></td>
                </tr>
                <tr>
                  <td style={LABEL}>报到日期<br/>Entry date</td><td style={VALUE}>{selectedEmployee.hire_date || ''}</td>
                  <td style={LABEL}>预定培训期<br/>Training period</td><td style={{...VALUE}} colSpan={3}></td>
                </tr>
              </tbody>
            </table>
          </Card>

          {/* ===== Part II & IV: 培训计划 + 完成确认 (匹配模板) ===== */}
          <Card className="no-print-padding">
            {/* 培训岗位：岗位目录里该部门挂了板块的岗位（一个都没挂时回退列板块），手动选择；培训内容=岗位挂的板块文件并集 */}
            <div className="no-print mb-3 flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium">培训岗位</span>
              <Select
                showSearch
                placeholder={positionsLoading ? '正在加载培训岗位…' : trainingOptions.length ? '请选择培训岗位' : '该部门暂无培训岗位'}
                value={trainingPosition}
                onChange={handleTrainingPositionChange}
                loading={positionsLoading}
                disabled={!trainingOptions.length}
                options={trainingOptions.map((o) => ({ value: o.key, label: o.name }))}
                optionFilterProp="label"
                style={{ width: 200 }}
              />
              {sopsLoading && <Spin size="small" />}
              <Button size="small" icon={<PlusOutlined />} disabled={!trainingPosition} onClick={() => { setCustomRowOpen(true); setCustomRowName('') }}>
                添加培训内容
              </Button>
              <Typography.Text type="secondary">
                {latestTransfer
                  ? `按异动后岗位培训：${effectivePosition || '-'}（${effectiveDepartment}）`
                  : `本人岗位：${selectedEmployee.position || '-'}（${selectedEmployee.department}）`}
              </Typography.Text>
              {!positionsLoading && !trainingOptions.length && (
                <Typography.Text type="warning">
                  请先在 SOP 目录的「岗位目录」里给该部门的岗位勾上板块（或上传「文件板块」兜底）
                </Typography.Text>
              )}
              {trainingOptions.length > 0 && !trainingPosition && (
                <Typography.Text type="warning">请选择培训岗位</Typography.Text>
              )}
            </div>
            {/* 岗位文件多时屏幕上滚动查看，打印时展开全文 */}
            <div className="plan-table-wrap">
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <colgroup>
                <col style={{ width: '4%' }} /><col style={{ width: '10%' }} /><col style={{ width: '10%' }} />
                <col style={{ width: '10%' }} /><col style={{ width: '10%' }} />
                <col style={{ width: '10%' }} /><col style={{ width: '10%' }} />
                <col style={{ width: '8%' }} /><col style={{ width: '8%' }} /><col style={{ width: '8%' }} />
                <col style={{ width: '10%' }} /><col style={{ width: '10%' }} /><col style={{ width: '10%' }} />
              </colgroup>
              <tbody>
                {/* 标题行 */}
                <tr>
                  <td colSpan={10} style={{...CELL, textAlign: 'center', fontWeight: 700, background: '#e8e8e8'}}>
                    第二部分：培训计划/内容 Part II: Training plans/content
                  </td>
                  <td colSpan={3} style={{...CELL, textAlign: 'center', fontWeight: 700, background: '#e8e8e8'}}>
                    第四部分：培训完成情况确认 Part IV: Training completion
                  </td>
                </tr>
                {/* 表头 */}
                <tr style={{ background: '#f5f5f5' }}>
                  <td style={CELL}></td>
                  <td style={CELL} colSpan={4}>培训内容 Training items</td>
                  <td style={CELL} colSpan={2}>计划完成期限 Plan date</td>
                  <td style={CELL} colSpan={2}>培训师 Trainer</td>
                  <td style={CELL}>培训方式 Method</td>
                  <td style={CELL}>培训日期 Date</td>
                  <td style={CELL}>员工/日期</td>
                  <td style={CELL}>培训师/日期</td>
                </tr>
                {/* 培训明细行：每行=岗位关联的一份 SOP（可移除），也可以补自定义行 */}
                {selectedSops.length > 0 ? selectedSops.map((item, i) => (
                  <SopTrainingRow
                    key={item.id}
                    item={item}
                    index={i}
                    planDate={sopPlanDates[item.id]}
                    trainer={sopTrainers[item.id]}
                    method={sopMethods[item.id]}
                    trainerOptions={trainers}
                    onRemove={handleRemoveRow}
                    onPlanDateChange={handlePlanDateChange}
                    onTrainerChange={handleTrainerChange}
                    onMethodChange={handleMethodChange}
                  />
                )) : (
                  <tr><td style={CELL} colSpan={13}>
                    {positionsLoading
                      ? '正在加载培训岗位…'
                      : sopsLoading
                        ? '正在加载培训内容…'
                        : trainingOptions.length
                          ? '请选择培训岗位，加载岗位关联的培训内容'
                          : `「${effectiveDepartment}」暂无培训岗位，请先在 SOP 目录的「岗位目录」里给该部门的岗位勾上板块`}
                  </td></tr>
                )}
                {/* Part III: 审核批准 */}
                <tr>
                  <td colSpan={10} style={{...CELL, textAlign: 'center', fontWeight: 700, background: '#e8e8e8'}}>
                    第三部分：培训计划审核批准 Part III: Training plans review and approval
                  </td>
                  <td colSpan={3} style={{...CELL, textAlign: 'center', fontWeight: 700, background: '#e8e8e8'}}>
                    备注 Remarks
                  </td>
                </tr>
                <tr>
                  <td style={LABEL} colSpan={3}>部门/日期<br/>Dept./Date</td>
                  <td style={VALUE} colSpan={2}></td>
                  <td style={LABEL} colSpan={2}>HR/日期<br/>HR/Date</td>
                  <td style={VALUE} colSpan={3}></td>
                  <td style={LABEL}>QA/日期<br/>QA/Date</td>
                  <td style={VALUE} colSpan={2}></td>
                  <td style={VALUE} colSpan={3}></td>
                </tr>
              </tbody>
            </table>
            </div>
          </Card>
        </div>
      )}

      <Modal
        title="添加培训内容"
        open={customRowOpen}
        onOk={addCustomRow}
        onCancel={() => setCustomRowOpen(false)}
        okText="添加"
        cancelText="取消"
        width={420}
      >
        <Input
          placeholder="培训内容名称（如：公司制度宣贯）"
          value={customRowName}
          onChange={(e) => setCustomRowName(e.target.value)}
          onPressEnter={addCustomRow}
          autoFocus
        />
      </Modal>
      <style>{`
        /* 培训内容行多时屏幕上滚动查看；打印时去掉滚动、展开全文分页 */
        .plan-table-wrap { max-height: 480px; overflow-y: auto; }
        @media print {
          .no-print { display: none !important; }
          .no-print-padding .ant-card-body { padding: 0 !important; }
          .plan-table-wrap { max-height: none; overflow: visible; }
        }
      `}</style>
    </div>
  )
}
