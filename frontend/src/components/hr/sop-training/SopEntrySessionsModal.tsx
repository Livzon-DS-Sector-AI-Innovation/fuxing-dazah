'use client'

/**
 * 安排场次弹窗（SOP培训二级表，按登记记录 + 部门）：场次按行列，日期不同即为不同场次。
 *
 * 每行 = 转训日期 + 人员来源（选分类标签，或留空 = 该部门全量人员），行尾「+ 添加一场」
 * 虚线按钮加新场（同培训通知添加时段的交互）。保存时整批提交 PUT /entry-sessions：
 * 按标签/全量把人算好快照进各场人员（保存后名单变化不影响已存的场次）、场次名留空的
 * 由服务端自动命名「第一批…」、列表里删掉的行会删除对应条目（已生成材料的删不动）。
 * 转训日期会落到生成的材料与写台账的默认日期上。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Button, DatePicker, Modal, Select, Space, Tag, Tooltip, message } from 'antd'
import { MinusCircleOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { fetchAllTrainingRoster, fetchSopClassifications, fetchSopPersonnel, syncSopEntrySessions } from '@/actions/hr'
import { isAttendee } from '@/lib/hr'
import type { SopTrainingEntry } from '@/types/hr'

interface Props {
  open: boolean
  recordId: string
  /** 弹窗标题用的登记文件名 */
  recordLabel: string
  department: string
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
  /** 人员来源：分类标签；空 = 全量人员 */
  tags: string[]
}

let rowSeq = 0

export default function SopEntrySessionsModal({
  open, recordId, recordLabel, department, entries, onClose, onSaved,
}: Props) {
  // 乐观锁基线（review 5）：打开时该部门条目最新的 updated_at；后端保存时发现之后有变更会 400
  const openedAt = useMemo(() => {
    const times = entries.map((e) => e.updated_at).filter((t): t is string => !!t)
    return times.length ? times.reduce((a, b) => (a > b ? a : b)) : null
  }, [entries])
  const [rows, setRows] = useState<SessionRow[]>(() => entries.map((e) => ({
    key: ++rowSeq,
    entryId: e.id,
    sessionName: e.session_name,
    date: e.training_date ? dayjs(e.training_date) : null,
    tags: (e.classification || '').split('；').map((t) => t.trim()).filter(Boolean),
  })))
  const [tagOptions, setTagOptions] = useState<{ tag_name: string; count: number }[]>([])
  /** 部门全量人员（能出席：非离职 / 待审批且员工状态在岗，试用期也算），行尾人数用 */
  const [deptCount, setDeptCount] = useState<number | null>(null)
  /** 每组标签拉到的人员（按标签集合缓存），行尾人数与悬浮名单用 */
  const [peopleByTags, setPeopleByTags] = useState<Record<string, { employee_number: string; name: string }[]>>({})
  const [saving, setSaving] = useState(false)
  // 拉人请求发出去了的标签集合（防重复拉；放 ref 里不进渲染）
  const fetchingRef = useRef<Set<string>>(new Set())

  // 分类选项 + 部门全量人数（异步回来不进渲染帧；父组件条件渲染，重开=重新挂载）
  useEffect(() => {
    fetchSopClassifications()
      .then((r) => setTagOptions(r.data || []))
      .catch(() => { /* 选项加载失败不阻塞 */ })
    fetchAllTrainingRoster({ department })
      .then((res) => {
        setDeptCount((res.data || [])
          .filter((e) => isAttendee(e.status, e.work_status) && !!e.employee_number)
          .length)
      })
      .catch(() => { /* 全量人数拉不到就不显示，不阻塞 */ })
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

  const peopleCountOf = (row: SessionRow): number | null => {
    if (!row.tags.length) return deptCount
    const cached = peopleByTags[[...row.tags].sort().join('；')]
    return cached ? cached.length : null  // 拉到了就显示（0 人也照写），没拉到才是「统计中…」
  }

  const peopleNamesOf = (row: SessionRow): string[] => {
    if (!row.tags.length) return []
    return (peopleByTags[[...row.tags].sort().join('；')] || []).map((p) => p.name)
  }

  const handleSave = async () => {
    // 标签是按创建人隔离的：换了个账号打开别人的场次，标签拉不到人，保存会把该场人员清空——拦下
    const emptyTagNames = [...new Set(rows.flatMap((r) => (r.tags.length && peopleCountOf(r) === 0 ? r.tags : [])))]
    if (emptyTagNames.length) {
      message.error(
        `标签「${emptyTagNames.join('」、「')}」在当前账号下拉不到人（分类按创建人隔离），`
        + '保存会清空该场人员。请用建标签的账号操作，或改选自己能拉到人的标签/全量人员',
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
          classification: r.tags.length ? r.tags : null,
        })),
        opened_at: openedAt,
      })
      if (!res.ok) {
        message.error(res.error)
        return
      }
      const { traineesDropped } = res.data
      onSaved()
      message.success(
        traineesDropped > 0
          ? `已保存 ${rows.length} 场（${traineesDropped} 个重复工号已剔除）`
          : `已保存 ${rows.length} 场`,
      )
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
                />
              </div>
              <div>
                <div className="text-xs text-gray-400 mb-0.5">人员（不选 = 全量人员）</div>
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
              {rows.length > 1 && (
                <Tooltip title="删除该场次（保存后生效；已生成材料的场次删不动）">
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
            tags: [],
          }])}
          icon={<PlusOutlined />}
          block
        >
          添加一场
        </Button>
        <p className="text-xs text-gray-400">
          日期不同就是不同场次，场次名自动按「第一批/第二批」生成；保存时按各场选的标签/全量把人算好存进名单，之后名单变化不影响已保存的场次。转训日期会落在生成的材料上，也是「写台账」的默认日期。
        </p>
      </div>
    </Modal>
  )
}
