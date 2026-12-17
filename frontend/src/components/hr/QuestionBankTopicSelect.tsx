'use client'

// 题库的主题选择器（12-17 归属板块）：先选归属板块——年度计划 / 厂级计划 / SOP培训，
// 再选对应的主题：年度/厂级计划从计划的培训内容里选（选中即关联那条计划明细）；SOP培训从
// SOP 目录池里选文件（关联文件编号）；计划里没有的主题仍可手输（只记主题文字，不关联）。
// 上传题库的「完善题库信息」弹窗和「手工添加」弹窗共用。受控组件（value / onChange），可放 Form.Item。

import { useEffect, useMemo, useState } from 'react'
import { Input, Select, Spin, Typography } from 'antd'
import { fetchQuestionBankPlanTopics } from '@/lib/api/hr'
import { fetchSopDocuments } from '@/lib/api/hr/sopDirectory'
import type { QuestionBankPlanTopic, QuestionBankTopicValue } from '@/types/hr'

const EMPTY_TOPIC: QuestionBankTopicValue = { plan_item_id: null, subject: '', file_no: null }

type ScopeKey = 'annual' | 'factory' | 'sop' | 'custom'

const SCOPE_OPTIONS: { value: ScopeKey; label: string }[] = [
  { value: 'annual', label: '年度计划' },
  { value: 'factory', label: '厂级计划' },
  { value: 'sop', label: 'SOP培训' },
  { value: 'custom', label: '其它（手输主题）' },
]

const topicLabel = (topic: QuestionBankPlanTopic) =>
  `${topic.subject}（${topic.year ?? '—'}${topic.department === '厂级' ? '' : ` · ${topic.department}`}）`

/** 按值反推当前板块：SOP培训看 file_no；厂级/年度看所选计划明细的种类；都不沾=手输主题 */
function scopeOf(value: QuestionBankTopicValue | null | undefined, topics: QuestionBankPlanTopic[]): ScopeKey {
  if (!value) return 'annual'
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
  // SOP 目录池搜索（选 SOP培训板块时用）
  const [sopKeyword, setSopKeyword] = useState('')
  const [sopDocs, setSopDocs] = useState<{ value: string; label: string; file_name: string }[]>([])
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

  // SOP 板块：按关键词搜目录池（部门/编号/名称），取前 20 条
  useEffect(() => {
    if (scope !== 'sop') return
    let cancelled = false
    setSopLoading(true)
    fetchSopDocuments({ keyword: sopKeyword.trim() || undefined, page: 1, page_size: 20 })
      .then((r) => {
        if (cancelled) return
        setSopDocs((r.data || []).map((d) => ({
          value: d.sop_number,
          label: `${d.sop_number} ${d.file_name}`,
          file_name: d.file_name,
        })))
      })
      .catch(() => { if (!cancelled) setSopDocs([]) })
      .finally(() => { if (!cancelled) setSopLoading(false) })
    return () => { cancelled = true }
  }, [scope, sopKeyword])

  const planOptions = useMemo(() => {
    const list = topics
      .filter((t) => (scope === 'factory' ? t.plan_kind === 'factory' : t.plan_kind === 'annual'))
      .sort((a, b) =>
        (b.year ?? 0) - (a.year ?? 0)
        || (a.month || '').localeCompare(b.month || '')
        || a.department.localeCompare(b.department))
    return list.map((t) => ({ value: t.id, label: topicLabel(t) }))
  }, [topics, scope])

  const handleScopeChange = (next: ScopeKey) => {
    setManualScope(next)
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
    onChange?.({ plan_item_id: topic?.id ?? null, subject: topic?.subject ?? '', file_no: null })
  }

  const handleSopChange = (next: string | undefined) => {
    if (!next) {
      onChange?.(EMPTY_TOPIC)
      return
    }
    const doc = sopDocs.find((d) => d.value === next)
    onChange?.({ plan_item_id: null, subject: doc?.file_name ?? '', file_no: next })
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
        <Select
          id={id}
          showSearch
          allowClear
          style={{ width: '100%' }}
          placeholder="输入 SOP 编号或文件名称关键词，从 SOP 目录池里选"
          value={value?.file_no || undefined}
          onChange={handleSopChange}
          searchValue={sopKeyword}
          onSearch={(kw) => setSopKeyword(kw)}
          onOpenChange={(open) => { if (!open) setSopKeyword('') }}
          filterOption={false}
          optionLabelProp="label"
          options={sopDocs}
          loading={sopLoading}
          notFoundContent={sopLoading ? <Spin size="small" /> : '目录池里没有匹配的文件'}
        />
      ) : (
        <Input
          id={id}
          placeholder="输入主题文字（不关联计划/文件，只作检索主题）"
          value={value?.subject ?? ''}
          onChange={(e) => onChange?.({ plan_item_id: null, subject: e.target.value, file_no: null })}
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
