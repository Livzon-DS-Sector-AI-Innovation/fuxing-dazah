'use client'

// 题库的主题选择器（12-17 归属板块）：先选归属板块——年度计划 / 厂级计划 / SOP培训，
// 再选对应的主题：年度/厂级计划从计划的培训内容里选（选中即关联那条计划明细）；SOP培训从
// 培训文件登记表的记录里选（12-18 起关联登记记录，严格绑定该条登记）；计划里没有的主题仍可
// 手输（只记主题文字，不关联）。
// 上传题库的「完善题库信息」弹窗和「手工添加」弹窗共用。受控组件（value / onChange），可放 Form.Item。

import { useEffect, useMemo, useState } from 'react'
import { Input, Select, Spin, Typography } from 'antd'
import { fetchQuestionBankPlanTopics } from '@/lib/api/hr'
import { fetchSopRecordYears, fetchSopTrainingRecords } from '@/actions/hr'
import type { QuestionBankPlanTopic, QuestionBankTopicValue } from '@/types/hr'

const EMPTY_TOPIC: QuestionBankTopicValue = { plan_item_id: null, subject: '', file_no: null, sop_record_id: null }

type ScopeKey = 'annual' | 'factory' | 'sop' | 'custom'

const SCOPE_OPTIONS: { value: ScopeKey; label: string }[] = [
  { value: 'annual', label: '年度计划' },
  { value: 'factory', label: '厂级计划' },
  { value: 'sop', label: 'SOP培训' },
  { value: 'custom', label: '其它（手输主题）' },
]

const topicLabel = (topic: QuestionBankPlanTopic) =>
  `${topic.subject}（${topic.year ?? '—'}${topic.department === '厂级' ? '' : ` · ${topic.department}`}）`

/** 按值反推当前板块：SOP培训看登记记录/ file_no；厂级/年度看所选计划明细的种类；都不沾=手输主题 */
function scopeOf(value: QuestionBankTopicValue | null | undefined, topics: QuestionBankPlanTopic[]): ScopeKey {
  if (!value) return 'annual'
  if (value.sop_record_id) return 'sop'
  if (value.file_no) return 'sop'
  if (value.plan_item_id) {
    return topics.find((t) => t.id === value.plan_item_id)?.plan_kind === 'factory' ? 'factory' : 'annual'
  }
  return value.subject.trim() ? 'custom' : 'annual'
}

interface QuestionBankTopicSelectProps {
  value?: QuestionBankTopicValue | null
  onChange?: (value: QuestionBankTopicValue) => void
  id?: string
  placeholder?: string
}

export default function QuestionBankTopicSelect({ value, onChange, id, placeholder }: QuestionBankTopicSelectProps) {
  const [topics, setTopics] = useState<QuestionBankPlanTopic[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [search, setSearch] = useState('')
  // SOP 培训登记表（选 SOP培训板块时用）：按年份 + 关键词（文件名/编号）搜登记记录
  const [sopYears, setSopYears] = useState<string[]>([])
  const [sopYear, setSopYear] = useState<string | undefined>(undefined)
  const [sopKeyword, setSopKeyword] = useState('')
  const [sopRecords, setSopRecords] = useState<{ value: string; label: string; file_name: string; file_no: string | null }[]>([])
  const [sopLoading, setSopLoading] = useState(false)

  // 板块是受控的独立状态：手选过的按手选走（值清空时不会跳回反推值）；
  // 没手选过时按当前值反推（打开弹窗带出已存的主题时，板块跟着显示对的那个）
  const [manualScope, setManualScope] = useState<ScopeKey | null>(null)
  const scope = manualScope ?? scopeOf(value, topics)

  // 计划的培训内容每打开弹窗取一次（挂载即取）；取不到也不拦着手输主题
  useEffect(() => {
    let cancelled = false
    fetchQuestionBankPlanTopics()
      .then((list) => {
        if (!cancelled) setTopics(list)
      })
      .catch((err: unknown) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : '加载培训计划的培训内容失败')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => { cancelled = true }
  }, [])

  // SOP 板块：登记年份列表取一次，默认停在当年
  useEffect(() => {
    if (scope !== 'sop') return
    let cancelled = false
    fetchSopRecordYears()
      .then((res) => {
        if (cancelled) return
        const years = res.data || []
        setSopYears(years)
        const thisYear = String(new Date().getFullYear())
        setSopYear(years.includes(thisYear) ? thisYear : years[0])
      })
      .catch(() => { if (!cancelled) setSopYears([]) })
    return () => { cancelled = true }
  }, [scope])

  // SOP 板块：按年份 + 关键词搜登记记录（文件名/编号/部门），取前 50 条
  useEffect(() => {
    if (scope !== 'sop' || !sopYear) return
    let cancelled = false
    fetchSopTrainingRecords({ year: sopYear, keyword: sopKeyword.trim() || undefined })
      .then((res) => {
        if (cancelled) return
        setSopRecords((res.data || []).map((r) => ({
          value: r.id,
          label: `${r.file_name}${r.file_no ? `（${r.file_no}）` : ''}`,
          file_name: r.file_name,
          file_no: r.file_no,
        })))
      })
      .catch(() => { if (!cancelled) setSopRecords([]) })
      .finally(() => { if (!cancelled) setSopLoading(false) })
    return () => { cancelled = true }
  }, [scope, sopYear, sopKeyword])

  // loading 置 true 放在事件处理器（切板块 / 换年份 / 改关键词）里，不在 effect 里同步 setState
  const handleSopYearChange = (next: string | undefined) => {
    setSopYear(next)
    setSopLoading(true)
  }
  const handleSopSearch = (kw: string) => {
    setSopKeyword(kw)
    setSopLoading(true)
  }

  const planOptions = useMemo(() => {
    // 按输入的关键词筛（review 14：Select 设了 filterOption={false}，这里不筛的话输入没有效果）
    const kw = search.trim().toLowerCase()
    const list = topics
      .filter((t) => (scope === 'factory' ? t.plan_kind === 'factory' : t.plan_kind === 'annual'))
      .filter((t) => !kw || topicLabel(t).toLowerCase().includes(kw) || t.department.toLowerCase().includes(kw))
      .sort((a, b) =>
        (b.year ?? 0) - (a.year ?? 0)
        || (a.month || '').localeCompare(b.month || '')
        || a.department.localeCompare(b.department))
    return list.map((t) => ({ value: t.id, label: topicLabel(t) }))
  }, [topics, scope, search])

  // 已存的登记记录不在当前年份列表里时，补一条显示项（按存下的文件名展示，不点也看得懂）
  const sopOptions = useMemo(() => {
    if (value?.sop_record_id && !sopRecords.some((r) => r.value === value.sop_record_id)) {
      return [{
        value: value.sop_record_id,
        label: value.subject || '已关联的登记记录',
        file_name: value.subject || '已关联的登记记录',
        file_no: value.file_no,
      }, ...sopRecords]
    }
    return sopRecords
  }, [sopRecords, value])

  const handleScopeChange = (next: ScopeKey) => {
    setManualScope(next)
    if (next === 'sop') setSopLoading(true)
    // 换到别的板块才清掉旧选择；新板块下重新选主题
    if (next !== scopeOf(value, topics)) onChange?.(EMPTY_TOPIC)
  }

  const handlePlanChange = (next: string | undefined) => {
    setSearch('')
    if (!next) {
      onChange?.(EMPTY_TOPIC)
      return
    }
    const topic = topics.find((t) => t.id === next)
    onChange?.({ plan_item_id: topic?.id ?? null, subject: topic?.subject ?? '', file_no: null, sop_record_id: null })
  }

  const handleSopChange = (next: string | undefined) => {
    if (!next) {
      onChange?.(EMPTY_TOPIC)
      return
    }
    const record = sopOptions.find((d) => d.value === next)
    onChange?.({
      plan_item_id: null,
      subject: record?.file_name ?? '',
      file_no: record?.file_no ?? null,
      sop_record_id: next,
    })
  }

  return (
    <div className="space-y-2">
      <Select
        aria-label="归属板块"
        style={{ width: '100%' }}
        value={scope}
        onChange={handleScopeChange}
        options={SCOPE_OPTIONS}
      />
      {scope === 'annual' || scope === 'factory' ? (
        <Select
          id={id}
          showSearch
          allowClear
          style={{ width: '100%' }}
          placeholder={placeholder ?? `输入关键词查找${scope === 'factory' ? '厂级' : '年度'}计划的培训内容`}
          value={value?.plan_item_id || undefined}
          onChange={handlePlanChange}
          searchValue={search}
          onSearch={setSearch}
          onOpenChange={(open) => { if (!open) setSearch('') }}
          filterOption={false}
          optionLabelProp="label"
          options={planOptions}
          loading={loading}
          notFoundContent={loading ? <Spin size="small" /> : '没有匹配的培训内容：换个关键词'}
        />
      ) : scope === 'sop' ? (
        <div className="flex gap-2">
          <Select
            aria-label="登记年份"
            style={{ width: 96 }}
            value={sopYear}
            onChange={handleSopYearChange}
            options={sopYears.map((y) => ({ value: y, label: `${y} 年` }))}
            loading={sopYears.length === 0}
          />
          <Select
            id={id}
            showSearch
            allowClear
            style={{ flex: 1 }}
            placeholder="输入文件名或 SOP 编号关键词，从培训文件登记表里选记录"
            value={value?.sop_record_id || undefined}
            onChange={handleSopChange}
            searchValue={sopKeyword}
            onSearch={handleSopSearch}
            onOpenChange={(open) => { if (!open) setSopKeyword('') }}
            filterOption={false}
            optionLabelProp="label"
            options={sopOptions}
            loading={sopLoading}
            notFoundContent={sopLoading ? <Spin size="small" /> : `${sopYear ?? '该年'}没有匹配的登记记录`}
          />
        </div>
      ) : (
        <Input
          id={id}
          placeholder="输入主题文字（不关联计划/文件，只作检索主题）"
          value={value?.subject ?? ''}
          onChange={(e) => onChange?.({ plan_item_id: null, subject: e.target.value, file_no: null, sop_record_id: null })}
          allowClear
        />
      )}
      {loadError && (
        <Typography.Text type="warning" className="text-xs">
          培训计划加载失败（{loadError}）：可以切换到「其它」直接输入主题，先不关联计划
        </Typography.Text>
      )}
    </div>
  )
}
