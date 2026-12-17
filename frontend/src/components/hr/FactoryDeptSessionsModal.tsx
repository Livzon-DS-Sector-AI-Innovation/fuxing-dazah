'use client'

/**
 * 登记二级转训弹窗（按部门）：培训场次按行列，日期不同即为不同场次。
 *
 * 每行 = 转训日期 + 参训人员来源（选分类标签，或留空 = 全量人员），行尾「+ 添加一场」
 * 虚线按钮加新场（同培训通知添加时段的交互）。保存时整批提交 PUT /dept-sessions：
 * 按标签/全量把人算好快照进各场名单（保存后名单变化不影响已存的场次）、场次名留空的
 * 由服务端自动命名「第一批…」、列表里删掉的行会删除对应场次（已完成/已写台账的删不动）。
 * 二级培训师是部门级字段，保存时套用到该部门全部场次。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Button,
  DatePicker,
  Modal,
  Select,
  Space,
  Tag,
  Tooltip,
  message,
} from 'antd'
import { MinusCircleOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { fetchAllTrainingRoster, syncFactoryDeptSessions, type TrainingRosterRow } from '@/actions/hr'
import { fetchFactoryClassificationOptions, fetchFactoryClassificationPersonnel } from '@/lib/api/hr/sopDirectory'
import { isAttendee } from '@/lib/hr'
import type { FactoryBatchDetail } from '@/types/hr/factoryTraining'

interface Props {
  open: boolean
  batch: FactoryBatchDetail | null
  /** 登记哪个部门（取该部门的全部场次铺成行） */
  department: string | null
  onClose: () => void
  /** 保存成功后回调（返回整份批次详情，调用方刷新列表） */
  onSaved: (detail: FactoryBatchDetail) => void
}

interface SessionRow {
  key: number
  recordId: string | null
  /** 已有场次保留原名；新场留空，由服务端自动命名「第一批…」 */
  sessionName: string | null
  date: Dayjs | null
  /** 参训人员来源：分类标签；空 = 全量人员 */
  tags: string[]
  status: string
}

// 培训名单行类型（fetchAllTrainingRoster 返回）已由 TrainingRosterRow 描述，直接用

let rowSeq = 0

export default function FactoryDeptSessionsModal({ open, batch, department, onClose, onSaved }: Props) {
  // 父组件按 recordEdit 条件渲染本组件：每次打开都是全新挂载，
  // 该部门现有场次（接口已按日期/场次名排好）直接铺成行，部门级培训师取第一场的
  const deptRecords = useMemo(
    () => (batch?.records || []).filter((r) => r.department === department),
    [batch, department],
  )
  // 乐观锁基线（review 5）：打开时该部门场次的最新 updated_at；后端保存时发现之后有变更会 422
  const openedAt = useMemo(() => {
    const times = deptRecords.map((r) => r.updated_at).filter((t): t is string => !!t)
    return times.length ? times.reduce((a, b) => (a > b ? a : b)) : null
  }, [deptRecords])
  const [rows, setRows] = useState<SessionRow[]>(() => deptRecords.map((r) => ({
    key: ++rowSeq,
    recordId: r.id,
    sessionName: r.session_name,
    date: r.training_date ? dayjs(r.training_date) : null,
    tags: [...(r.classification_tags || [])],
    status: r.status,
  })))
  const [trainerNumbers, setTrainerNumbers] = useState<string[]>(
    () => (deptRecords[0]?.trainers || []).map((t) => t.employee_number),
  )
  const [tagOptions, setTagOptions] = useState<{ tag_name: string; count: number }[]>([])
  /** 部门全量人员（能出席：非离职 / 待审批且员工状态在岗，试用期也算；已排除一级名单与授课人） */
  const [deptRoster, setDeptRoster] = useState<{ employee_number: string; name: string }[]>([])
  /** 每组标签拉到的人员（按标签集合缓存），行尾人数与悬浮名单用 */
  const [peopleByTags, setPeopleByTags] = useState<Record<string, { employee_number: string; name: string }[]>>({})
  const [saving, setSaving] = useState(false)
  // 拉人请求发出去了的标签集合（防重复拉；放 ref 里不进渲染）
  const fetchingRef = useRef<Set<string>>(new Set())

  // 分类选项 + 部门全量人员（异步回来不进渲染帧）
  useEffect(() => {
    if (!batch || !department) return
    fetchFactoryClassificationOptions().then(setTagOptions).catch(() => { /* 选项加载失败不阻塞 */ })
    const notTrainees = new Set([
      ...(batch.level1_roster || []).map((r) => r.employee_number),
      ...(batch.lecturers || []).map((l) => l.employee_number),
    ])
    fetchAllTrainingRoster({ department })
      .then((res) => {
        setDeptRoster(((res.data || []) as TrainingRosterRow[])
          .filter((e) => isAttendee(e.status, e.work_status) && !!e.employee_number && !notTrainees.has(e.employee_number!))
          .map((e) => ({ employee_number: e.employee_number as string, name: e.name as string })))
      })
      .catch(() => message.error('加载部门培训名单失败'))
    // 每次挂载只拉一次（父组件按 recordEdit 条件渲染，重开=重新挂载）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 标签变化后拉人（按标签集合缓存；接口本身已过滤范围/在岗）；失败移出在途集合，行内人数会触发重试
  useEffect(() => {
    for (const row of rows) {
      if (!row.tags.length) continue
      const cacheKey = [...row.tags].sort().join('；')
      if (cacheKey in peopleByTags || fetchingRef.current.has(cacheKey)) continue
      fetchingRef.current.add(cacheKey)
      fetchFactoryClassificationPersonnel(cacheKey.split('；'))
        .then((people) => {
          setPeopleByTags((prev) => ({
            ...prev,
            [cacheKey]: people.map((p) => ({ employee_number: p.employee_number, name: p.name })),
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

  const peopleCountOf = (row: SessionRow): number | null => {
    if (!row.tags.length) return deptRoster.length || null
    const cached = peopleByTags[[...row.tags].sort().join('；')]
    return cached ? cached.length : null  // 拉到了就显示（0 人也照写），没拉到才是「统计中…」
  }

  const peopleNamesOf = (row: SessionRow): string[] => {
    if (!row.tags.length) return deptRoster.map((p) => p.name)
    return (peopleByTags[[...row.tags].sort().join('；')] || []).map((p) => p.name)
  }

  const handleSave = async () => {
    if (!batch || !department) return
    if (!batch.level1_date && rows.some((r) => r.date)) {
      message.error('一级培训日期还没填：先在批次上填一级培训日期，才能安排场次日期')
      return
    }
    // 标签是按创建人隔离的：换了个账号打开别人的场次，标签拉不到人，保存会把该场名单清空——拦下
    const emptyTagNames = [...new Set(rows.flatMap((r) => (r.tags.length && peopleCountOf(r) === 0 ? r.tags : [])))]
    if (emptyTagNames.length) {
      message.error(
        `标签「${emptyTagNames.join('」、「')}」在当前账号下拉不到人（分类按创建人隔离），`
        + '保存会清空该场名单。请用建标签的账号操作，或改选自己能拉到人的标签/全量人员',
      )
      return
    }
    setSaving(true)
    try {
      const res = await syncFactoryDeptSessions(batch.id, {
        department,
        trainers: trainerNumbers.map((number) => {
          const hit = [...(batch.level1_roster || []), ...(batch.lecturers || [])]
            .find((x) => x.employee_number === number)
          return { employee_number: number, name: hit?.name || '' }
        }),
        sessions: rows.map((r) => ({
          record_id: r.recordId,
          session_name: r.sessionName,
          training_date: r.date ? r.date.format('YYYY-MM-DD') : null,
          classification_tags: r.tags.length ? r.tags : null,
          status: r.status,
        })),
        opened_at: openedAt,
      })
      if (!res.ok) {
        message.error(res.error)
        return
      }
      const { detail, traineesDropped } = res.data
      onSaved(detail)
      const total = rows.reduce((n, r) => n + (peopleCountOf(r) ?? 0), 0)
      message.success(
        traineesDropped > 0
          ? `已保存 ${rows.length} 场（${total} 人次按标签/全量带入，${traineesDropped} 人是已参加一级培训的人或授课人，已剔除）`
          : `已保存 ${rows.length} 场`,
      )
      onClose()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存培训场次失败')
    } finally {
      setSaving(false)
    }
  }

  const dateExtra = batch?.level1_date
    ? `不能早于一级培训日期（${batch.level1_date}）；不同日期就是不同场次，场次名自动按「第一批/第二批」生成`
    : '一级培训日期还没填：先在批次上填一级培训日期，才能安排场次日期'

  return (
    <Modal
      title={`登记二级转训：${department || ''}`}
      open={open}
      onOk={handleSave}
      onCancel={onClose}
      width={760}
      okText="保存"
      confirmLoading={saving}
      destroyOnHidden
    >
      <div className="mt-2 space-y-3">
        <div>
          <div className="text-sm mb-1">二级培训师（须已参加一级培训）</div>
          <Select
            mode="multiple"
            showSearch
            allowClear
            optionFilterProp="label"
            placeholder="默认是本部门参加一级培训的角色人，可增减；二级材料的授课人写这里的全部人"
            className="w-full"
            value={trainerNumbers}
            onChange={setTrainerNumbers}
            options={(batch ? [
              ...(batch.level1_roster || []).map((r) => ({
                label: `${r.name} - ${r.department}${r.roles?.[0] ? `（${r.roles[0]}）` : ''} (${r.employee_number})`,
                value: r.employee_number,
              })),
              ...(batch.lecturers || []).map((l) => ({
                label: `${l.name}（授课人） (${l.employee_number})`,
                value: l.employee_number,
              })),
            ] : []).filter((o, i, arr) => arr.findIndex((x) => x.value === o.value) === i)}
          />
        </div>

        <div>
          <div className="text-sm mb-1">培训场次</div>
          <div className="space-y-2">
            {rows.map((row, index) => {
              const count = peopleCountOf(row)
              const names = peopleNamesOf(row)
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
                        !batch?.level1_date ? true : d.isBefore(dayjs(batch.level1_date), 'day')
                      }
                    />
                  </div>
                  <div>
                    <div className="text-xs text-gray-400 mb-0.5">参训人员（不选 = 全量人员）</div>
                    <Select
                      mode="multiple"
                      showSearch
                      allowClear
                      optionFilterProp="label"
                      placeholder="按分类标签选人；留空 = 该部门全量人员"
                      style={{ minWidth: 260 }}
                      value={row.tags}
                      onChange={(tags: string[]) => patchRow(row.key, { tags })}
                      options={tagOptions.map((c) => ({
                        label: `${c.tag_name}（${c.count}人）`,
                        value: c.tag_name,
                      }))}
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
                  <div>
                    <div className="text-xs text-gray-400 mb-0.5">状态</div>
                    <Select
                      value={row.status}
                      onChange={(status: string) => patchRow(row.key, { status })}
                      style={{ width: 96 }}
                      options={[
                        { label: '待转训', value: '待转训' },
                        { label: '已完成', value: '已完成' },
                      ]}
                    />
                  </div>
                  {rows.length > 1 && (
                    <Tooltip title="删除该场次（保存后生效；已完成或已写台账的场次删不动）">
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
                recordId: null,
                sessionName: null,
                date: null,
                tags: [],
                status: '待转训',
              }])}
              icon={<PlusOutlined />}
              block
            >
              添加一场
            </Button>
            <p className="text-xs text-gray-400">{dateExtra}；保存时按各场选的标签/全量把人算好存进名单，之后名单变化不影响已保存的场次</p>
          </div>
        </div>
      </div>
    </Modal>
  )
}
