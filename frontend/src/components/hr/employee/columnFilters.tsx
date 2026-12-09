'use client'

/**
 * 员工档案字段级筛选（27 个字段）。
 * 入口是工具栏的「筛选」浮层，按 任职 / 个人 / 学历 / 合同与离职 四组归拢。
 * 此前挂在表格列头的漏斗图标上：默认「常用列」隐藏了大部分列，对应的筛选也就够不着，
 * 漏斗图标还会把列头撑宽（1366 宽下默认视图出横向滚动条）。
 *
 * 实现要点：
 * - 数据是服务端分页，因此不走 antd 的本地筛选；筛选值本体是 EmployeeFieldFilters
 *   （列表查询与 Excel 导出共用口径）。
 * - 控件直接绑定筛选值，改动即生效；文本类防抖提交，失焦 / 回车立即提交。
 * - 已启用的筛选在工具栏下方以标签呈现，可单独清除。
 */

import { useState, type ReactNode } from 'react'
import { Button, DatePicker, Input, InputNumber, Popover, Segmented, Select, Space, Tag } from 'antd'
import { FilterOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import type { EmployeeFieldFilters, EmployeeFilterOptions } from '@/types/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import styles from './employee.module.css'

type FilterKind = 'select' | 'text' | 'age' | 'yearRange' | 'dateRange'
type FilterGroup = 'job' | 'personal' | 'education' | 'contract'

/** 一个可筛选的字段：对应 EmployeeFieldFilters 里的一个（组）值 */
interface FieldFilterSpec {
  /** 标识；清除标签时按它反查要清的字段 */
  id: string
  label: string
  group: FilterGroup
  kind: FilterKind
  fields: (keyof EmployeeFieldFilters)[]
  /** 日期 / 年份区间这类宽控件占两格 */
  wide?: boolean
  /** select 类对应的聚合选项 key（默认取 fields[0]） */
  optionKey?: keyof EmployeeFilterOptions
  placeholder?: string
}

const GROUPS: { key: FilterGroup; label: string }[] = [
  { key: 'job', label: '任职' },
  { key: 'personal', label: '个人' },
  { key: 'education', label: '学历' },
  { key: 'contract', label: '合同与离职' },
]

// 顺序即「已启用筛选」标签行的展示顺序
const FIELD_FILTER_SPECS: FieldFilterSpec[] = [
  { id: 'position', label: '岗位', group: 'job', kind: 'select', fields: ['position'] },
  { id: 'duty', label: '职务', group: 'job', kind: 'select', fields: ['duty'] },
  { id: 'job_category', label: '职能分类', group: 'job', kind: 'select', fields: ['job_category'] },
  { id: 'level', label: '职级', group: 'job', kind: 'select', fields: ['level'] },
  { id: 'report_grade', label: '岗位职级', group: 'job', kind: 'select', fields: ['report_grade'] },
  { id: 'status_category', label: '员工性质', group: 'job', kind: 'select', fields: ['status_category'] },
  { id: 'hire_date', label: '入职日期', group: 'job', kind: 'dateRange', fields: ['hire_date'], wide: true },
  { id: 'hr_analysis', label: '人力资源分析', group: 'job', kind: 'select', fields: ['hr_analysis'] },
  { id: 'work_start_date', label: '参加工作时间', group: 'job', kind: 'dateRange', fields: ['work_start_date'], wide: true },
  { id: 'gender', label: '性别', group: 'personal', kind: 'select', fields: ['gender'] },
  { id: 'age', label: '年龄', group: 'personal', kind: 'age', fields: ['age_min', 'age_max'] },
  { id: 'ethnicity', label: '民族', group: 'personal', kind: 'select', fields: ['ethnicity'] },
  { id: 'native_place', label: '籍贯', group: 'personal', kind: 'select', fields: ['native_place'] },
  { id: 'marital_status', label: '婚姻状况', group: 'personal', kind: 'select', fields: ['marital_status'] },
  { id: 'household_type', label: '户口类型', group: 'personal', kind: 'select', fields: ['household_type'] },
  { id: 'birth_year', label: '出生年份', group: 'personal', kind: 'yearRange', fields: ['birth_year'], wide: true },
  { id: 'graduation_date', label: '毕业时间', group: 'education', kind: 'dateRange', fields: ['graduation_date'], wide: true },
  { id: 'education', label: '学历', group: 'education', kind: 'select', fields: ['education'] },
  { id: 'degree_type', label: '学位类型', group: 'education', kind: 'select', fields: ['degree_type'] },
  { id: 'classification', label: '学习形式', group: 'education', kind: 'select', fields: ['classification'] },
  { id: 'school', label: '毕业院校', group: 'education', kind: 'select', fields: ['school'] },
  { id: 'major', label: '专业', group: 'education', kind: 'select', fields: ['major'] },
  { id: 'contract_start_date', label: '合同开始日期', group: 'contract', kind: 'dateRange', fields: ['contract_start_date'], wide: true },
  { id: 'domain_account', label: '域账号', group: 'contract', kind: 'text', fields: ['domain_account'], placeholder: '前缀匹配' },
  { id: 'contract_end_date', label: '合同结束日期', group: 'contract', kind: 'dateRange', fields: ['contract_end_date'], wide: true },
  { id: 'departure_reason', label: '离职原因', group: 'contract', kind: 'text', fields: ['departure_reason'], placeholder: '包含匹配' },
  { id: 'departure_date', label: '离职日期', group: 'contract', kind: 'dateRange', fields: ['departure_date'], wide: true },
]

export interface FilterContext {
  options: EmployeeFilterOptions
  filters: EmployeeFieldFilters
  onChange: (next: EmployeeFieldFilters) => void
}

const hasValue = (v: unknown) => v !== undefined && v !== '' && v !== null

/** 已启用筛选项数（年龄 min/max 合并计 1 项） */
export function countActiveFilters(filters: EmployeeFieldFilters): number {
  return FIELD_FILTER_SPECS.filter((s) => s.fields.some((f) => hasValue(filters[f]))).length
}

function countByGroup(filters: EmployeeFieldFilters): Record<FilterGroup, number> {
  const counts: Record<FilterGroup, number> = { job: 0, personal: 0, education: 0, contract: 0 }
  for (const spec of FIELD_FILTER_SPECS) {
    if (spec.fields.some((f) => hasValue(filters[f]))) counts[spec.group] += 1
  }
  return counts
}

/** 合并筛选补丁：值为 undefined/null/'' 视为清除该字段 */
export function patchFilters(prev: EmployeeFieldFilters, patch: EmployeeFieldFilters): EmployeeFieldFilters {
  const next = { ...prev } as Record<string, unknown>
  for (const [k, v] of Object.entries(patch)) {
    if (v === undefined || v === null || v === '') delete next[k]
    else next[k] = v
  }
  return next as EmployeeFieldFilters
}

// ── 各类型筛选控件 ──────────────────────────────────────────────
// 控件直接绑定外部筛选值：onChange 即提交，只打自己字段的补丁。

function SelectFilter({ spec, ctx }: { spec: FieldFilterSpec; ctx: FilterContext }) {
  const field = spec.fields[0]
  const optionKey = spec.optionKey ?? (field as keyof EmployeeFilterOptions)
  return (
    <Select
      size="small"
      style={{ width: '100%' }}
      value={(ctx.filters[field] as string | undefined) || undefined}
      placeholder="不限"
      allowClear
      showSearch
      optionFilterProp="label"
      aria-label={spec.label}
      options={(ctx.options[optionKey] || []).map((v) => ({ value: v, label: v }))}
      onChange={(v) => { ctx.onChange(patchFilters(ctx.filters, { [field]: v } as EmployeeFieldFilters)) }}
    />
  )
}

function TextFilter({ spec, ctx }: { spec: FieldFilterSpec; ctx: FilterContext }) {
  const field = spec.fields[0]
  // 本地即时回显，提交走防抖。打字过程中不做「外部值→本地」回同步：
  // 防抖窗口内旧值晚到会把输入弹回（吃字）。
  const [text, setText] = useState((ctx.filters[field] as string | undefined) ?? '')
  const { run: debouncedCommit, cancel: cancelCommit } = useDebouncedCallback(
    (v: string) => { ctx.onChange(patchFilters(ctx.filters, { [field]: v } as EmployeeFieldFilters)) },
    300,
  )
  const flush = (raw: string) => {
    cancelCommit()
    ctx.onChange(patchFilters(ctx.filters, { [field]: raw.trim() || undefined } as EmployeeFieldFilters))
  }
  return (
    <Input
      size="small"
      value={text}
      placeholder={spec.placeholder}
      aria-label={spec.label}
      autoComplete="off"
      allowClear
      onChange={(e) => {
        setText(e.target.value)
        debouncedCommit(e.target.value.trim())
      }}
      onPressEnter={() => flush(text)}
      onBlur={() => flush(text)}
    />
  )
}

function AgeFilter({ ctx }: { ctx: FilterContext }) {
  // 最小 / 最大各自独立提交，互不覆盖
  const commit = (key: 'age_min' | 'age_max', v: number | null) => {
    ctx.onChange(patchFilters(ctx.filters, { [key]: v ?? undefined } as EmployeeFieldFilters))
  }
  return (
    <div className={styles.inlinePair}>
      <InputNumber
        size="small"
        style={{ width: 56 }}
        value={ctx.filters.age_min ?? undefined}
        min={0}
        placeholder="最小"
        aria-label="年龄最小值"
        onChange={(v) => { commit('age_min', typeof v === 'number' ? v : null) }}
      />
      <span className={styles.inlineArrow}>至</span>
      <InputNumber
        size="small"
        style={{ width: 56 }}
        value={ctx.filters.age_max ?? undefined}
        min={0}
        placeholder="最大"
        aria-label="年龄最大值"
        onChange={(v) => { commit('age_max', typeof v === 'number' ? v : null) }}
      />
      <span className={styles.statusNote}>岁</span>
    </div>
  )
}

function YearRangeFilter({ spec, ctx }: { spec: FieldFilterSpec; ctx: FilterContext }) {
  const value = ctx.filters.birth_year
  return (
    <DatePicker.RangePicker
      size="small"
      style={{ width: '100%' }}
      picker="year"
      allowEmpty={[true, true]}
      aria-label={spec.label}
      value={value ? [dayjs(`${value[0]}-01-01`), dayjs(`${value[1]}-01-01`)] : undefined}
      onChange={(_, dateStrings) => {
        const from = Number.parseInt(dateStrings[0], 10)
        const to = Number.parseInt(dateStrings[1], 10)
        const next = Number.isFinite(from) && Number.isFinite(to) ? [from, to] : undefined
        ctx.onChange(patchFilters(ctx.filters, { birth_year: next } as EmployeeFieldFilters))
      }}
    />
  )
}

function DateRangeFilter({ spec, ctx }: { spec: FieldFilterSpec; ctx: FilterContext }) {
  const field = spec.fields[0]
  const value = ctx.filters[field] as [string, string] | undefined
  return (
    <DatePicker.RangePicker
      size="small"
      style={{ width: '100%' }}
      allowEmpty={[true, true]}
      aria-label={spec.label}
      value={value ? [dayjs(value[0]), dayjs(value[1])] : undefined}
      onChange={(_, dateStrings) => {
        const next = dateStrings[0] && dateStrings[1] ? [dateStrings[0], dateStrings[1]] : undefined
        ctx.onChange(patchFilters(ctx.filters, { [field]: next } as EmployeeFieldFilters))
      }}
    />
  )
}

function FilterControl({ spec, ctx }: { spec: FieldFilterSpec; ctx: FilterContext }) {
  switch (spec.kind) {
    case 'select': return <SelectFilter spec={spec} ctx={ctx} />
    case 'text': return <TextFilter spec={spec} ctx={ctx} />
    case 'age': return <AgeFilter ctx={ctx} />
    case 'yearRange': return <YearRangeFilter spec={spec} ctx={ctx} />
    case 'dateRange': return <DateRangeFilter spec={spec} ctx={ctx} />
  }
}

// 用 <label> 包住控件：点文字也能聚焦到输入框
function Field({ label, wide, children }: { label: string; wide?: boolean; children: ReactNode }) {
  return (
    <label className={wide ? `${styles.filterField} ${styles.filterFieldWide}` : styles.filterField}>
      <span className={styles.filterLabel}>{label}</span>
      {children}
    </label>
  )
}

/** 工具栏「筛选」按钮 + 浮层 */
export function FilterPopover(props: FilterContext) {
  const [open, setOpen] = useState(false)
  const [group, setGroup] = useState<FilterGroup>('job')
  const count = countActiveFilters(props.filters)
  const groupCounts = countByGroup(props.filters)

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      placement="bottomLeft"
      content={(
        <div className={styles.filterPanel}>
          <Segmented
            block
            size="small"
            value={group}
            aria-label="筛选分组"
            onChange={(v) => setGroup(v as FilterGroup)}
            options={GROUPS.map((g) => ({
              value: g.key,
              label: groupCounts[g.key] ? `${g.label} ${groupCounts[g.key]}` : g.label,
            }))}
          />
          {/* 四组都常驻，只切换显示：切组不会卸载正在防抖的文本框，输入不丢 */}
          {GROUPS.map((g) => (
            <div
              key={g.key}
              className={g.key === group ? styles.filterGrid : `${styles.filterGrid} ${styles.filterGridHidden}`}
            >
              {FIELD_FILTER_SPECS
                .filter((spec) => spec.group === g.key)
                .map((spec) => (
                  <Field key={spec.id} label={spec.label} wide={spec.wide}>
                    <FilterControl spec={spec} ctx={props} />
                  </Field>
                ))}
            </div>
          ))}
          <div className={styles.filterFoot}>
            <span role="status">{count ? `已启用 ${count} 项筛选` : '未设置筛选条件'}</span>
            <Space>
              <Button size="small" disabled={!count} onClick={() => props.onChange({})}>重置</Button>
              <Button size="small" type="primary" onClick={() => setOpen(false)}>完成</Button>
            </Space>
          </div>
        </div>
      )}
    >
      <Button size="small" icon={<FilterOutlined />} aria-expanded={open}>
        筛选{count > 0 && <span className={styles.buttonCount}>{count}</span>}
      </Button>
    </Popover>
  )
}

// ── 已启用的筛选标签 ────────────────────────────────────────────

interface ActiveFilterChip {
  id: string
  label: string
  text: string
}

function buildActiveChips(filters: EmployeeFieldFilters): ActiveFilterChip[] {
  const chips: ActiveFilterChip[] = []
  for (const spec of FIELD_FILTER_SPECS) {
    if (spec.kind === 'age') {
      const { age_min: min, age_max: max } = filters
      if (min == null && max == null) continue
      const text = min != null && max != null ? `${min}~${max} 岁` : min != null ? `${min} 岁及以上` : `${max} 岁及以下`
      chips.push({ id: spec.id, label: spec.label, text })
    } else if (spec.kind === 'yearRange') {
      if (!filters.birth_year) continue
      chips.push({ id: spec.id, label: spec.label, text: `${filters.birth_year[0]}~${filters.birth_year[1]} 年` })
    } else if (spec.kind === 'dateRange') {
      const v = filters[spec.fields[0]] as [string, string] | undefined
      if (!v) continue
      chips.push({ id: spec.id, label: spec.label, text: `${v[0]} 至 ${v[1]}` })
    } else {
      const v = filters[spec.fields[0]] as string | undefined
      if (!v) continue
      chips.push({ id: spec.id, label: spec.label, text: v })
    }
  }
  return chips
}

export function FilterChips({ filters, onChange }: Pick<FilterContext, 'filters' | 'onChange'>) {
  const chips = buildActiveChips(filters)
  if (!chips.length) return null
  const clear = (id: string) => {
    const spec = FIELD_FILTER_SPECS.find((s) => s.id === id)
    onChange(patchFilters(filters, Object.fromEntries((spec?.fields ?? []).map((f) => [f, undefined])) as EmployeeFieldFilters))
  }
  return (
    <div className={styles.chips}>
      <span>筛选</span>
      {chips.map((chip) => (
        <Tag
          key={chip.id}
          className={styles.chipsTag}
          closable
          onClose={(e) => { e.preventDefault(); clear(chip.id) }}
        >
          <span className={styles.chipLabel}>{chip.label}</span>
          <span className={styles.chipText} title={chip.text}>{chip.text}</span>
        </Tag>
      ))}
      <Button type="link" size="small" onClick={() => onChange({})}>清空</Button>
    </div>
  )
}
