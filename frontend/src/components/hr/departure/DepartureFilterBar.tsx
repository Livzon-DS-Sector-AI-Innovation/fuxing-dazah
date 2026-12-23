'use client'

// 离职台账筛选栏：需求「筛选与导出」的九类条件（性别 / 学历 / 部门 / 岗位 / 离职原因 / 用工类型 /
// 离职日期区间 / 是否已开证明 / 是否已领取）+ 离职类型 / 关键词，可任意组合、可单独使用。
// 与劳动合同台账同一版式——一行工具栏：左边是常用条件（关键词 / 部门 / 离职日期），右边是页面动作；
// 其余条件收进「更多筛选」，展开成四列网格。所有条件都是服务端过滤，分页不会把结果切散。
// 下拉都带前缀标签：选了值以后占位文字会消失，没有标签就看不出这一格在筛什么。

import { useMemo, useState, type ReactNode } from 'react'
import { Badge, Button, DatePicker, Input, Select, Tooltip } from 'antd'
import { CloseOutlined, DownOutlined, SearchOutlined, UpOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import type { DepartureLedgerFilterOptions, DepartureLedgerFilters } from '@/types/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import shared from '@/components/hr/labor-contract/laborContract.module.css'
import styles from './departure.module.css'

type Range = [Dayjs | null, Dayjs | null] | null

const toOptions = (values?: string[]) => (values || []).map((value) => ({ value, label: value }))
const isActive = (value: unknown) => value !== undefined && value !== null && value !== ''

/** 「更多筛选」里的条件：有任何一项生效时，这一块始终展开，不让已生效的条件藏着看不见 */
const MORE_KEYS = [
  'offboarding_type', 'position', 'offboarding_reason', 'gender', 'education',
  'employee_category', 'cert_issued', 'cert_signed',
] as const

function countActiveFilters(filters: DepartureLedgerFilters): number {
  return Object.values(filters).filter((value) => isActive(value)).length
}

/** 「是 / 否」下拉的值与筛选条件的布尔值互转 */
const boolOptions = [{ value: 'true', label: '是' }, { value: 'false', label: '否' }]
const toBool = (value?: boolean) => (value === undefined ? undefined : String(value))
const fromBool = (value?: string) => (value === undefined || value === '' ? undefined : value === 'true')

/** 「更多筛选」里的下拉在网格里占满一格 */
const full = { width: '100%' }

export default function DepartureFilterBar({
  filters,
  keywordInput,
  onKeywordInput,
  options,
  onChange,
  onClear,
  actions,
}: {
  filters: DepartureLedgerFilters
  /** 关键词输入框的即时值由父组件持有：输入框直接受控于防抖后的查询条件会「吃字」 */
  keywordInput: string
  onKeywordInput: (value: string) => void
  options: DepartureLedgerFilterOptions
  onChange: (patch: Partial<DepartureLedgerFilters>) => void
  onClear: () => void
  /** 工具栏右端的页面动作（视图、导出） */
  actions?: ReactNode
}) {
  const [moreOpen, setMoreOpen] = useState(false)
  // 防抖 300ms 后才把关键词写进查询条件（每敲一个字发一次请求）
  const { run: debouncedKeyword } = useDebouncedCallback((value: string) => {
    onChange({ keyword: value.trim() || undefined })
  }, 300)

  const range = useMemo<Range>(
    () => {
      const from = filters.offboarding_date_from ? dayjs(filters.offboarding_date_from) : null
      const to = filters.offboarding_date_to ? dayjs(filters.offboarding_date_to) : null
      return from || to ? [from, to] : null
    },
    [filters.offboarding_date_from, filters.offboarding_date_to],
  )

  const moreActiveCount = MORE_KEYS.filter((key) => isActive(filters[key])).length
  const activeCount = countActiveFilters(filters)
  const showMore = moreOpen || moreActiveCount > 0

  return (
    <div className={styles.bar}>
      <div className={shared.toolbar}>
        <Input
          placeholder="姓名 / 工号"
          value={keywordInput}
          onChange={(e) => {
            onKeywordInput(e.target.value)
            debouncedKeyword(e.target.value)
          }}
          prefix={<SearchOutlined style={{ color: 'var(--color-stone)' }} />}
          // 搜索框吃掉行内剩余宽度；行放不下时它先收窄（最窄刚好放下占位文字），其它筛选和右侧动作保持原样
          style={{ flex: '1 1 128px', minWidth: 128, maxWidth: 176 }}
          allowClear
          aria-label="按关键词筛选"
        />
        <Select
          prefix="部门"
          placeholder="全部"
          value={filters.department}
          onChange={(value) => onChange({ department: value || undefined })}
          showSearch
          allowClear
          optionFilterProp="label"
          style={{ width: 144 }}
          options={toOptions(options.departments)}
          aria-label="按部门筛选"
        />
        <DatePicker.RangePicker
          prefix="离职日期"
          value={range}
          onChange={(value) => {
            onChange({
              offboarding_date_from: value?.[0]?.format('YYYY-MM-DD') || undefined,
              offboarding_date_to: value?.[1]?.format('YYYY-MM-DD') || undefined,
            })
          }}
          // 定宽：默认宽度按内容撑开（326px），定成刚好放下「开始日期 → 结束日期」，给窄窗口里的右侧动作让位
          style={{ width: 272 }}
          allowClear
        />
        {/* 生效的次要条件数做成角标：写成文字会把这一行撑到折行 */}
        <Badge count={moreActiveCount} size="small" offset={[-6, 4]} color="var(--color-primary)">
          <Button
            icon={moreOpen ? <UpOutlined /> : <DownOutlined />}
            onClick={() => setMoreOpen((v) => !v)}
            aria-expanded={showMore}
          >
            更多筛选
          </Button>
        </Badge>
        {activeCount > 0 && (
          <Tooltip title={`清除全部筛选条件（${activeCount} 项）`}>
            <Button
              type="text"
              shape="circle"
              aria-label={`清除筛选（${activeCount} 项）`}
              icon={<CloseOutlined />}
              onClick={onClear}
            />
          </Tooltip>
        )}
        {actions && <div className={shared.toolbarActions}>{actions}</div>}
      </div>

      {showMore && (
        <div className={styles.moreRow}>
          <Select
            prefix="离职类型"
            placeholder="全部"
            value={filters.offboarding_type}
            onChange={(value) => onChange({ offboarding_type: value || undefined })}
            showSearch
            allowClear
            optionFilterProp="label"
            style={full}
            options={toOptions(options.offboarding_types)}
            aria-label="按离职类型筛选"
          />
          <Select
            prefix="岗位"
            placeholder="全部"
            value={filters.position}
            onChange={(value) => onChange({ position: value || undefined })}
            showSearch
            allowClear
            optionFilterProp="label"
            style={full}
            options={toOptions(options.positions)}
            aria-label="按岗位筛选"
          />
          <Select
            prefix="离职原因"
            placeholder="全部"
            value={filters.offboarding_reason}
            onChange={(value) => onChange({ offboarding_reason: value || undefined })}
            showSearch
            allowClear
            optionFilterProp="label"
            style={full}
            options={toOptions(options.offboarding_reasons)}
            aria-label="按离职原因筛选"
          />
          <Select
            prefix="性别"
            placeholder="全部"
            value={filters.gender}
            onChange={(value) => onChange({ gender: value || undefined })}
            allowClear
            style={full}
            options={toOptions(options.genders)}
            aria-label="按性别筛选"
          />
          <Select
            prefix="学历"
            placeholder="全部"
            value={filters.education}
            onChange={(value) => onChange({ education: value || undefined })}
            showSearch
            allowClear
            optionFilterProp="label"
            style={full}
            options={toOptions(options.educations)}
            aria-label="按学历筛选"
          />
          <Select
            prefix="用工类型"
            placeholder="全部"
            value={filters.employee_category}
            onChange={(value) => onChange({ employee_category: value || undefined })}
            showSearch
            allowClear
            optionFilterProp="label"
            style={full}
            options={toOptions(options.employee_categories)}
            aria-label="按用工类型筛选"
          />
          <Select
            prefix="已开证明"
            placeholder="不限"
            value={toBool(filters.cert_issued)}
            onChange={(value) => onChange({ cert_issued: fromBool(value) })}
            allowClear
            style={full}
            options={boolOptions}
            aria-label="按是否已开证明筛选"
          />
          <Select
            prefix="已签收"
            placeholder="不限"
            value={toBool(filters.cert_signed)}
            onChange={(value) => onChange({ cert_signed: fromBool(value) })}
            allowClear
            style={full}
            options={boolOptions}
            aria-label="按是否已签收筛选"
          />
        </div>
      )}
    </div>
  )
}
