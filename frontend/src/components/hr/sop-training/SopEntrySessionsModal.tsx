'use client'

/**
 * 安排场次弹窗（SOP培训二级表，按登记记录 + 部门）：场次按行列，日期不同即为不同场次。
 *
 * 每行 = 转训日期 + 人员来源（分类标签 / 单独点人，可混合取并集；都空 = 该部门全量人员），
 * 行尾「+ 添加一场」虚线按钮加新场（同培训通知添加时段的交互）。保存时整批提交
 * PUT /entry-sessions：按标签/点选把人算好快照进各场人员（保存后名单变化不影响已存的
 * 场次）、场次名留空的由服务端自动命名「第一批…」、列表里删掉的行会删除对应条目
 * （2026-12-25「做错可纠」：已生成/已写台账的场次也能改能删，删的场次连带清掉它写的台账行）。
 * 转训日期会落到生成的材料与写台账的默认日期上。
 * 2026-12-23 培训时间规则：T（面授）场次每行可选钟点（选开始时间后按登记的课时时长自动算出
 * 结束时间，可手动微调）；R（自学）不涉及钟点。
 * 2026-12-29 培训方式按场次自选：每行可把培训方式改成 R（自学）/ T（面授），默认跟随一级
 * （登记记录的值）；钟点选择跟着该行生效方式走——改了 T 的行才显示钟点。
 * 2026-12-25 日期下限：场次日期只能选一级培训日期（登记表课时/完成时间日期，回落登记表
 * 培训日期）之后（含当天），对齐厂级二级；登记表还没填日期时日期不可选、先补一级日期。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Button, DatePicker, Modal, Select, Space, Tag, TimePicker, Tooltip, message } from 'antd'
import { MinusCircleOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { fetchAllTrainingRoster, fetchSopClassifications, fetchSopPersonnel, syncSopEntrySessions } from '@/actions/hr'
import type { TrainingRosterRow } from '@/actions/hr'
import { isAttendee } from '@/lib/hr'
import type { SopTrainingEntry } from '@/types/hr'

interface Props {
  open: boolean
  recordId: string
  /** 弹窗标题用的登记文件名 */
  recordLabel: string
  department: string
  /** 登记记录（一级）的培训方式（R=自学 / T=面授）：「跟随一级」的默认值与钟点自动算时长
   *  都以它为基准——别传条目的生效值（那是自选覆盖后的结果） */
  method: string | null
  /** 登记记录的「课时/完成时间」原串：T 场次选开始时间后按它的时长自动算结束时间 */
  recordCompleteTime: string | null
  /** 登记记录的一级培训日期（2026-12-25）：场次日期只能选它之后（含当天），对齐厂级二级 */
  recordLevel1Date: string | null
  /** 该登记该部门现有条目（接口排序原样），挂载时铺成行 */
  entries: SopTrainingEntry[]
  onClose: () => void
  /** 保存成功后回调（调用方刷新列表） */
  onSaved: () => void
}
interface SessionRow {
  key: number
  entryId: string | null
  /** 已有场次保留原名；新场留空，由服务端自动命名「第一批…」 */
  sessionName: string | null
  date: Dayjs | null
  /** 该场培训方式（2026-12-29 自选）：R/T 覆盖一级；null=跟随一级（默认） */
  method: string | null
  /** 该场面授开始钟点（2026-12-23 培训时间规则：生效方式为 T 的场次可选；R 不涉及） */
  timeStart: Dayjs | null
  /** 该场面授结束钟点（选开始时间时按登记的课时时长自动算出，可手动微调） */
  timeEnd: Dayjs | null
  /** 人员来源：分类标签；空 = 全量人员（与单独点选并列取并集） */
  tags: string[]
  /** 单独点选的工号（2026-12-18）；与标签取并集，都空 = 全量人员 */
  manualNumbers: string[]
  /** 打开时该场已存的标签（跨账号拦截与人数显示用，2026-12-22） */
  originalTags: string[]
  /** 打开时该场已存的点选工号 */
  originalManualNumbers: string[]
}

// 登记的「课时/完成时间」串格式（与 SopRecordFormModal 的 COMPLETE_RE 一致）：
// T（面授）= YYYY.MM.DD(HH:mm-HH:mm)；R（自学）= YYYY.MM.DD
const COMPLETE_RANGE_RE = /^(\d{4})\.(\d{2})\.(\d{2})\((\d{2}:\d{2})-(\d{2}:\d{2})\)$/

// 「跟随一级」选项的哨兵值（2026-12-29 培训方式按场次自选）：不落库，提交时转回 null
const METHOD_FOLLOW = '__follow__'

let rowSeq = 0

export default function SopEntrySessionsModal({
  open, recordId, recordLabel, department, method, recordCompleteTime, recordLevel1Date,
  entries, onClose, onSaved,
}: Props) {
  // 乐观锁基线（review 5）：打开时该部门条目最新的 updated_at；后端保存时发现之后有变更会 400
  const openedAt = useMemo(() => {
    const times = entries.map((e) => e.updated_at).filter((t): t is string => !!t)
    return times.length ? times.reduce((a, b) => (a > b ? a : b)) : null
  }, [entries])
  const [rows, setRows] = useState<SessionRow[]>(() => entries.map((e) => {
    const originalTags = (e.classification || '').split('；').map((t) => t.trim()).filter(Boolean)
    const originalManualNumbers = (e.manual_personnel ?? []).map((p) => p.employee_number)
    return {
      key: ++rowSeq,
      entryId: e.id,
      sessionName: e.session_name,
      date: e.training_date ? dayjs(e.training_date) : null,
      // 2026-12-29 场次自选：own_method 是条目自己选的（null=跟随一级）
      method: e.own_method ?? null,
      timeStart: e.time_start ? dayjs(`2000-01-01 ${e.time_start}`) : null,
      timeEnd: e.time_end ? dayjs(`2000-01-01 ${e.time_end}`) : null,
      tags: [...originalTags],
      manualNumbers: [...originalManualNumbers],
      originalTags,
      originalManualNumbers,
    }
  }))
  // 2026-12-23 培训时间规则：T（面授）场次才显示钟点；结束时间自动算用的时长取登记的
  // 「课时」时段（complete_time），没有时段就不自动算、由管理员手动选
  const isFaceToFace = (method || '').trim() === 'T'
  // 2026-12-29 培训方式按场次自选：该行生效方式 = 行自己选的（null=跟随一级登记的值）；
  // 钟点选择跟着生效方式走，一级改了方式后「跟随一级」的行自动跟着变
  const rowIsFaceToFace = (row: SessionRow): boolean =>
    ((row.method ?? method) || '').trim() === 'T'
  const methodOptions = [
    {
      value: METHOD_FOLLOW,
      label: `跟随一级（${isFaceToFace ? 'T·面授' : 'R·自学'}）`,
    },
    { value: 'R', label: 'R·自学（记完成时间）' },
    { value: 'T', label: 'T·面授（记课时）' },
  ]
  const recordHours = useMemo(() => {
    const m = (recordCompleteTime || '').match(COMPLETE_RANGE_RE)
    if (!m) return null
    const diffMinutes = dayjs(`2000-01-01 ${m[5]}`).diff(dayjs(`2000-01-01 ${m[4]}`), 'minute', true)
    return diffMinutes > 0 ? diffMinutes : null
  }, [recordCompleteTime])
  const [tagOptions, setTagOptions] = useState<{ tag_name: string; count: number }[]>([])
  /** 部门全量人员（能出席：非离职 / 待审批且员工状态在岗，试用期也算），全量人数与单独点人选项用 */
  const [deptRoster, setDeptRoster] = useState<TrainingRosterRow[]>([])
  /** 每组标签拉到的人员（按标签集合缓存），行尾人数与悬浮名单用 */
  const [peopleByTags, setPeopleByTags] = useState<Record<string, { employee_number: string; name: string }[]>>({})
  const [saving, setSaving] = useState(false)
  // 拉人请求发出去了的标签集合（防重复拉；放 ref 里不进渲染）
  const fetchingRef = useRef<Set<string>>(new Set())

  // 分类选项 + 部门全量人员（异步回来不进渲染帧；父组件条件渲染，重开=重新挂载）
  useEffect(() => {
    fetchSopClassifications()
      .then((r) => setTagOptions(r.data || []))
      .catch(() => { /* 选项加载失败不阻塞 */ })
    fetchAllTrainingRoster({ department })
      .then((res) => {
        setDeptRoster((res.data || [])
          .filter((e) => isAttendee(e.status, e.work_status) && !!e.employee_number))
      })
      .catch(() => { /* 全量人员拉不到就不显示，不阻塞 */ })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 标签变化后拉人（按标签集合缓存；接口本身已过滤范围/在岗）；失败移出在途集合，行内人数会触发重试
  useEffect(() => {
    for (const row of rows) {
      if (!row.tags.length) continue
      const cacheKey = [...row.tags].sort().join('；')
      if (cacheKey in peopleByTags || fetchingRef.current.has(cacheKey)) continue
      fetchingRef.current.add(cacheKey)
      fetchSopPersonnel(cacheKey.split('；'))
        .then((r) => {
          setPeopleByTags((prev) => ({
            ...prev,
            [cacheKey]: (r.data || []).map((p) => ({ employee_number: p.employee_number, name: p.name })),
          }))
        })
        .catch(() => {
          fetchingRef.current.delete(cacheKey)
          message.error('按分类拉人失败')
        })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows])

  const patchRow = (key: number, patch: Partial<SessionRow>) => {
    setRows((prev) => prev.map((r) => (r.key === key ? { ...r, ...patch } : r)))
  }

  /** 2026-12-23 培训时间规则：选了开始时间，结束按登记的课时时长自动算出（可手动微调）；
   * 登记没填时段或清空了开始时间：结束留空由管理员手动选 */
  const handleRowTimeStart = (key: number, val: Dayjs | null) => {
    setRows((prev) => prev.map((r) => {
      if (r.key !== key) return r
      return {
        ...r,
        timeStart: val,
        timeEnd: val && recordHours != null ? val.add(recordHours, 'minute') : (val ? r.timeEnd : null),
      }
    }))
  }

  /** 两个工号/标签数组是否同一集合（顺序无关） */
  const sameSet = (a: string[], b: string[]): boolean => {
    const sa = [...a].sort()
    const sb = [...b].sort()
    return sa.length === sb.length && sa.every((v, i) => v === sb[i])
  }

  /** 该行标签没动过且有原标签：人数/名单显示已存快照（2026-12-22）——其他账号建的标签
   *  在当前账号拉不到人、同名标签拉到的也不是原名单，显示实时拉取会误导 */
  const showsStoredSnapshot = (row: SessionRow): boolean =>
    row.originalTags.length > 0 && sameSet(row.tags, row.originalTags)

  const storedPersonnelOf = (row: SessionRow) => {
    const entry = entries.find((e) => e.id === row.entryId)
    return entry?.personnel ?? []
  }

  const deptCount = deptRoster.length
  const manualOptions = deptRoster.map((r) => ({
    label: `${r.name}（${r.employee_number}）`,
    value: r.employee_number,
  }))

  const peopleCountOf = (row: SessionRow): number | null => {
    if (showsStoredSnapshot(row)) return storedPersonnelOf(row).length
    // 标签与点选都没有 = 全量人员（deptRoster 是异步来的，没拉到前是 0 人）
    if (!row.tags.length && !row.manualNumbers.length) return deptCount
    if (row.tags.length) {
      const cached = peopleByTags[[...row.tags].sort().join('；')]
      if (!cached) return null // 拉到了就显示（0 人也照写），没拉到才是「统计中…」
      const numbers = new Set<string>(row.manualNumbers)
      cached.forEach((p) => numbers.add(p.employee_number))
      return numbers.size
    }
    return row.manualNumbers.length
  }

  const peopleNamesOf = (row: SessionRow): string[] => {
    if (showsStoredSnapshot(row)) return storedPersonnelOf(row).map((p) => p.name)
    const names = new Set<string>()
    if (row.tags.length) {
      (peopleByTags[[...row.tags].sort().join('；')] || []).forEach((p) => names.add(p.name))
    }
    for (const number of row.manualNumbers) {
      const person = deptRoster.find((r) => r.employee_number === number)
      if (person) names.add(person.name)
    }
    return [...names]
  }

  const handleSave = async () => {
    // 标签是按创建人隔离的：换了个账号打开别人的场次，标签拉不到人，保存会把标签人清空——拦下
    // （只拦标签口径：单独点选的人不依赖创建人，点选还在就能正常保存）
    // 标签没动过的行不重新解析（后端保留原快照，跨账号同名标签不会替换名单），不拦
    const emptyTagNames = [...new Set(rows.flatMap((r) => {
      if (!r.tags.length) return []
      if (sameSet(r.tags, r.originalTags)) return []
      const cached = peopleByTags[[...r.tags].sort().join('；')]
      return cached && cached.length === 0 ? r.tags : []
    }))]
    if (emptyTagNames.length) {
      message.error(
        `标签「${emptyTagNames.join('」、「')}」在当前账号下拉不到人（分类按创建人隔离），`
        + '保存会清空这些标签的人。请用建标签的账号操作，或改选自己能拉到人的标签/单独点人/全量人员',
      )
      return
    }
    setSaving(true)
    try {
      const res = await syncSopEntrySessions(recordId, {
        department,
        sessions: rows.map((r) => ({
          entry_id: r.entryId,
          session_name: r.sessionName,
          training_date: r.date ? r.date.format('YYYY-MM-DD') : null,
          // 培训方式按场次自选（2026-12-29）：null=跟随一级（清除自选）
          method: r.method ?? null,
          // 2026-12-23 培训时间规则：生效方式为 T（面授）的场次才传钟点（空串=清除）；
          // R（自学）行不传，存过的旧钟点留库不改
          ...(rowIsFaceToFace(r) ? {
            time_start: r.timeStart ? r.timeStart.format('HH:mm') : '',
            time_end: r.timeEnd ? r.timeEnd.format('HH:mm') : '',
          } : {}),
          classification: r.tags.length ? r.tags : null,
          manual_employee_numbers: r.manualNumbers.length ? r.manualNumbers : null,
        })),
        opened_at: openedAt,
      })
      if (!res.ok) {
        message.error(res.error)
        return
      }
      const { traineesDropped, traineesMissing } = res.data
      onSaved()
      const parts = [`已保存 ${rows.length} 场`]
      if (traineesDropped > 0) parts.push(`${traineesDropped} 个重复工号已剔除`)
      if (traineesMissing > 0) parts.push(`${traineesMissing} 个点选工号不在本部门名单、已剔除`)
      message.success(parts.join('，'))
      onClose()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存培训场次失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title={`安排场次：${recordLabel}（${department}）`}
      open={open}
      onOk={handleSave}
      onCancel={onClose}
      width={720}
      okText="保存"
      confirmLoading={saving}
      destroyOnHidden
    >
      <div className="mt-2 space-y-2">
        <div className="text-xs text-gray-400">
          {recordLevel1Date
            ? `场次日期只可选一级培训日期（${recordLevel1Date}）之后（含当天）`
            : '登记表还没填培训日期/完成时间：先在一级登记表补上，才能选场次日期'}
        </div>
        {rows.map((row, index) => {
          const count = peopleCountOf(row)
          const names = peopleNamesOf(row)
          // 2026-12-29 场次自选：该行生效方式为 T（面授）才显示钟点
          const faceToFace = rowIsFaceToFace(row)
          return (
            <Space key={row.key} align="start" wrap className="w-full">
              <div>
                <div className="text-xs text-gray-400 mb-0.5">场次{index + 1}日期</div>
                <DatePicker
                  value={row.date}
                  onChange={(d) => patchRow(row.key, { date: d })}
                  placeholder="选择日期"
                  style={{ width: 150 }}
                  disabledDate={(d) =>
                    !recordLevel1Date ? true : d.isBefore(dayjs(recordLevel1Date), 'day')
                  }
                />
              </div>
              <div>
                <div className="text-xs text-gray-400 mb-0.5">培训方式</div>
                <Select
                  value={row.method ?? METHOD_FOLLOW}
                  onChange={(m) => patchRow(row.key, { method: m === METHOD_FOLLOW ? null : m })}
                  options={methodOptions}
                  style={{ width: 168 }}
                />
              </div>
              {faceToFace && (
                <>
                  <div>
                    <div className="text-xs text-gray-400 mb-0.5">面授开始</div>
                    <TimePicker
                      value={row.timeStart}
                      onChange={(t) => handleRowTimeStart(row.key, t)}
                      format="HH:mm"
                      minuteStep={5}
                      placeholder="开始时间"
                      style={{ width: 104 }}
                      allowClear
                    />
                  </div>
                  <div>
                    <div className="text-xs text-gray-400 mb-0.5">面授结束</div>
                    <TimePicker
                      value={row.timeEnd}
                      onChange={(t) => patchRow(row.key, { timeEnd: t })}
                      format="HH:mm"
                      minuteStep={5}
                      placeholder="结束时间"
                      style={{ width: 104 }}
                      allowClear
                    />
                  </div>
                </>
              )}
              <div>
                <div className="text-xs text-gray-400 mb-0.5">人员（不选 = 全量人员）</div>
                <Select
                  mode="multiple"
                  showSearch
                  allowClear
                  optionFilterProp="label"
                  placeholder="按分类标签选人"
                  style={{ minWidth: 240 }}
                  value={row.tags}
                  onChange={(tags: string[]) => patchRow(row.key, { tags })}
                  options={tagOptions.map((c) => ({
                    label: `${c.tag_name}（${c.count}人）`,
                    value: c.tag_name,
                  }))}
                />
              </div>
              <div>
                <div className="text-xs text-gray-400 mb-0.5">单独点人（与标签取并集）</div>
                <Select
                  mode="multiple"
                  showSearch
                  allowClear
                  optionFilterProp="label"
                  placeholder="从本部门名单点选"
                  style={{ minWidth: 220 }}
                  maxTagCount="responsive"
                  value={row.manualNumbers}
                  onChange={(numbers: string[]) => patchRow(row.key, { manualNumbers: numbers })}
                  options={manualOptions}
                />
              </div>
              <div style={{ paddingTop: 22 }}>
                {count != null ? (
                  <Tooltip title={names.length > 12 ? undefined : names.join('、')} placement="topLeft">
                    <Tag color="blue" style={{ cursor: 'default' }}>→ {count} 人</Tag>
                  </Tooltip>
                ) : (
                  <Tag>统计中…</Tag>
                )}
              </div>
              {rows.length > 1 && (
                <Tooltip title="删除该场次（保存后生效；删的场次连带清掉它写的台账行）">
                  <Button
                    type="text"
                    aria-label="删除该场次"
                    icon={<MinusCircleOutlined />}
                    onClick={() => setRows((prev) => prev.filter((r) => r.key !== row.key))}
                    style={{ marginTop: 22 }}
                    danger
                  />
                </Tooltip>
              )}
            </Space>
          )
        })}
        <Button
          type="dashed"
          onClick={() => setRows((prev) => [...prev, {
            key: ++rowSeq,
            entryId: null,
            sessionName: null,
            date: null,
            method: null,
            timeStart: null,
            timeEnd: null,
            tags: [],
            manualNumbers: [],
            originalTags: [],
            originalManualNumbers: [],
          }])}
          icon={<PlusOutlined />}
          block
        >
          添加一场
        </Button>
        <p className="text-xs text-gray-400">
          日期不同就是不同场次，场次名自动按「第一批/第二批」生成；每场培训方式默认跟随一级登记（R=自学 / T=面授），需要时可在该行改成 R 或 T，生成材料按各场自己的方式出。保存时按各场选的标签/单独点选把人算好存进名单（两者取并集，都空 = 该部门全量人员），之后名单变化不影响已保存的场次。其他账号创建的标签不能修改（请用建标签的账号操作，或新增场次），标签没动过的场次保存时保留原名单。转训日期会落在生成的材料上，也是「写台账」的默认日期。
          {isFaceToFace && '；面授钟点选了开始时间后按登记的课时时长自动算出结束时间，可手动微调'}
        </p>
      </div>
    </Modal>
  )
}
