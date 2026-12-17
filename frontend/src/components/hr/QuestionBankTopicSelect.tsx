'use client'

// 题库的主题选择器：主题从厂级培训计划 / 年度培训计划的培训内容里选（选中即关联那条计划明细，
// 之后培训时自动带出这份题库）；计划里没有的主题也能手输——只记主题文字，不关联计划。
// 上传题库的「完善题库信息」弹窗和「手工添加」弹窗共用。受控组件（value / onChange），可直接放进 Form.Item。

import { useEffect, useMemo, useState } from 'react'
import { Select, Spin, Typography } from 'antd'
import { fetchQuestionBankPlanTopics } from '@/lib/api/hr'
import type { QuestionBankPlanTopic, QuestionBankTopicValue } from '@/types/hr'

// 手输主题在下拉里的值：带上前缀，和计划明细的 UUID 区分开
const CUSTOM_PREFIX = 'custom:'
const customValue = (text: string) => `${CUSTOM_PREFIX}${text}`
const customText = (value: string) => value.slice(CUSTOM_PREFIX.length)

const EMPTY_TOPIC: QuestionBankTopicValue = { plan_item_id: null, subject: '' }

const topicLabel = (topic: QuestionBankPlanTopic) =>
  `${topic.subject}（${topic.year ?? '—'}${topic.department === '厂级' ? '' : ` · ${topic.department}`}）`

/** 下拉选项：按「厂级培训计划 / 年度培训计划」分组，年度新的在前；输入的文字和哪条计划的培训内容都不一样时，允许直接当主题用 */
const buildOptions = (
  topics: QuestionBankPlanTopic[], keyword: string, selectedCustom: string,
): { label: string; options: { value: string; label: string }[] }[] => {
  const kw = keyword.trim().toLowerCase()
  const match = (topic: QuestionBankPlanTopic) =>
    !kw || topic.subject.toLowerCase().includes(kw) || topic.department.toLowerCase().includes(kw)
  const byYearDesc = (a: QuestionBankPlanTopic, b: QuestionBankPlanTopic) =>
    (b.year ?? 0) - (a.year ?? 0) || (a.month || '').localeCompare(b.month || '') || a.department.localeCompare(b.department)
  const optionOf = (topic: QuestionBankPlanTopic) => ({ value: topic.id, label: topicLabel(topic) })
  const factory = topics.filter((t) => t.plan_kind === 'factory' && match(t)).sort(byYearDesc).map(optionOf)
  const annual = topics.filter((t) => t.plan_kind === 'annual' && match(t)).sort(byYearDesc).map(optionOf)
  const groups: { label: string; options: { value: string; label: string }[] }[] = []
  if (factory.length > 0) groups.push({ label: '厂级培训计划', options: factory })
  if (annual.length > 0) groups.push({ label: '年度培训计划', options: annual })
  const text = keyword.trim()
  const customs: { value: string; label: string }[] = []
  // 已选的手输主题要一直在选项里，否则收起下拉后选中项显示不出文字
  if (selectedCustom) customs.push({ value: selectedCustom, label: customText(selectedCustom) })
  if (text && !topics.some((t) => t.subject === text)) {
    customs.push({ value: customValue(text), label: `不在计划里，直接用「${text}」` })
  }
  if (customs.length > 0) groups.push({ label: '其它（不关联计划）', options: customs })
  return groups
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

  const selectedId = value?.plan_item_id || undefined
  const selectedCustom = !value?.plan_item_id && value?.subject ? customValue(value.subject) : ''
  const options = useMemo(
    () => buildOptions(topics, search, selectedCustom),
    [topics, search, selectedCustom],
  )

  const handleChange = (next: string | undefined) => {
    setSearch('')
    if (!next) {
      // allowClear 清空：给一份空值，别把字段丢成 undefined
      onChange?.(EMPTY_TOPIC)
      return
    }
    if (next.startsWith(CUSTOM_PREFIX)) {
      onChange?.({ plan_item_id: null, subject: customText(next) })
      return
    }
    const topic = topics.find((t) => t.id === next)
    onChange?.({ plan_item_id: topic?.id ?? null, subject: topic?.subject ?? '' })
  }

  return (
    <div>
      <Select
        id={id}
        showSearch
        allowClear
        style={{ width: '100%' }}
        placeholder={placeholder ?? '输入关键词查找计划的培训内容，或直接输入主题'}
        value={selectedId ?? (selectedCustom || undefined)}
        onChange={handleChange}
        searchValue={search}
        onSearch={setSearch}
        onOpenChange={(open) => { if (!open) setSearch('') }}
        filterOption={false}
        optionLabelProp="label"
        options={options}
        loading={loading}
        notFoundContent={loading ? <Spin size="small" /> : '没有匹配的培训内容：换个关键词，或直接用输入的文字当主题'}
      />
      {loadError && (
        <Typography.Text type="warning" className="text-xs">
          培训计划加载失败（{loadError}）：可以直接输入主题，先不关联计划
        </Typography.Text>
      )}
    </div>
  )
}
