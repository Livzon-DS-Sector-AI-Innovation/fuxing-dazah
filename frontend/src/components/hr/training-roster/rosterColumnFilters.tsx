'use client'

/**
 * 培训人员名单的列头筛选（仿员工档案）。
 *
 * 可筛的列在列头带漏斗图标，点开是一个下拉，选项是这一列在名单上出现过的取值
 * （后端聚合，跟随数据变化），选中即生效；日期列是起止范围。
 *
 * 实现要点（与员工档案同一套做法）：
 * - 名单是服务端分页，因此不走 antd 的本地筛选（不提供 onFilter）；筛选值本体是
 *   TrainingRosterFilters，列表查询与「下载名单」共用口径。受控 filteredValue 只用来让
 *   列头图标高亮。
 * - 下拉控件直接绑定外部筛选值（不经过 antd 的 selectedKeys / confirm），onChange 即提交。
 * - 已启用的筛选在表格上方以标签呈现，可单独清除。
 */

import { Button, DatePicker, Select, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { FilterDropdownProps } from 'antd/es/table/interface'
import dayjs from 'dayjs'
import type { TrainingRosterFilterOptions, TrainingRosterFilters } from '@/types/hr'

type FilterKind = 'select' | 'dateRange'

/** 一个可筛选列：表格列 key → 筛选字段（TrainingRosterFilters 的键）。顺序即标签行的顺序 */
interface RosterColumnFilterSpec {
  columnKey: string
  field: keyof TrainingRosterFilters
  label: string
  kind: FilterKind
}

// 列 key 与 TrainingRosterClient 的列定义一致。「资格」列是多选，筛选项是「包含其中一项」
const ROSTER_COLUMN_FILTERS: RosterColumnFilterSpec[] = [
  { columnKey: 'actual_department', field: 'actual_department', label: '实际部门', kind: 'select' },
  { columnKey: 'team', field: 'team', label: '班组', kind: 'select' },
  { columnKey: 'position', field: 'position', label: '职位', kind: 'select' },
  { columnKey: 'duty', field: 'duty', label: '职务', kind: 'select' },
  { columnKey: 'report_level', field: 'report_level', label: '报表用职级', kind: 'select' },
  { columnKey: 'job_category', field: 'job_category', label: '岗位类别', kind: 'select' },
  { columnKey: 'variety', field: 'variety', label: '品种', kind: 'select' },
  { columnKey: 'concurrent_variety', field: 'concurrent_variety', label: '兼任品种', kind: 'select' },
  { columnKey: 'education', field: 'education', label: '学历', kind: 'select' },
  { columnKey: 'graduation_date', field: 'graduation_date', label: '毕业时间', kind: 'dateRange' },
  { columnKey: 'status_category', field: 'status_category', label: '用工性质', kind: 'select' },
  { columnKey: 'work_status', field: 'work_status', label: '员工状态', kind: 'select' },
  { columnKey: 'hire_date', field: 'hire_date', label: '入职日期', kind: 'dateRange' },
  { columnKey: 'departure_date', field: 'departure_date', label: '离职时间', kind: 'dateRange' },
  { columnKey: 'certificates', field: 'certificates', label: '证书', kind: 'select' },
  { columnKey: 'qualifications', field: 'qualification', label: '资格', kind: 'select' },
  { columnKey: 'training_id', field: 'training_id', label: '培训编号', kind: 'select' },
  { columnKey: 'dept_head_trainer', field: 'dept_head_trainer', label: '部门负责人/一级培训师', kind: 'select' },
  { columnKey: 'safety_training_date', field: 'safety_training_date', label: '入职安全培训日期', kind: 'dateRange' },
  { columnKey: 'safety_training_score', field: 'safety_training_score', label: '入职安全培训成绩', kind: 'select' },
  { columnKey: 'culture_training_date', field: 'culture_training_date', label: '企业文化培训日期', kind: 'dateRange' },
  { columnKey: 'gmp_training_date', field: 'gmp_training_date', label: 'GMP基础培训时间', kind: 'dateRange' },
]

export interface RosterFilterContext {
  options: TrainingRosterFilterOptions
  filters: TrainingRosterFilters
  onChange: (next: TrainingRosterFilters) => void
}

/** 合并筛选补丁：值为 undefined / null / '' / 不完整的日期区间视为清除该字段 */
function patchRosterFilters(
  prev: TrainingRosterFilters, patch: TrainingRosterFilters,
): TrainingRosterFilters {
  const next: Record<string, unknown> = { ...prev }
  for (const [key, value] of Object.entries(patch)) {
    if (value == null || value === '') delete next[key]
    else next[key] = value
  }
  return next as TrainingRosterFilters
}

/** 该列的受控 filteredValue：仅用于列头图标高亮，不参与本地过滤 */
function activeFilteredValue(spec: RosterColumnFilterSpec, filters: TrainingRosterFilters): string[] {
  const value = filters[spec.field]
  if (Array.isArray(value)) return value.length === 2 && value[0] && value[1] ? [value.join('~')] : []
  return value ? [value] : []
}

// ── 筛选弹层 ────────────────────────────────────────────────────
// 控件直接绑定外部筛选值：onChange 即提交，只打自己字段的补丁。

function SelectFilterBody({ spec, ctx, close }: {
  spec: RosterColumnFilterSpec
  ctx: RosterFilterContext
  close: () => void
}) {
  const options = (ctx.options[spec.field as keyof TrainingRosterFilterOptions] ?? [])
    .map((v) => ({ value: v, label: v }))
  return (
    <div className="p-2" style={{ width: 240 }}>
      <Select
        style={{ width: '100%' }}
        value={ctx.filters[spec.field] as string | undefined}
        placeholder={options.length ? '全部' : '暂无可选值'}
        disabled={!options.length}
        allowClear
        showSearch={{ optionFilterProp: 'label' }}
        popupMatchSelectWidth={false}
        aria-label={`筛选${spec.label}`}
        options={options}
        onChange={(v) => {
          ctx.onChange(patchRosterFilters(ctx.filters, { [spec.field]: v } as TrainingRosterFilters))
          close()
        }}
      />
    </div>
  )
}

function DateRangeFilterBody({ spec, ctx, close }: {
  spec: RosterColumnFilterSpec
  ctx: RosterFilterContext
  close: () => void
}) {
  const value = ctx.filters[spec.field] as [string, string] | undefined
  return (
    <div className="p-2">
      <DatePicker.RangePicker
        allowEmpty={[true, true]}
        aria-label={`筛选${spec.label}`}
        value={value ? [dayjs(value[0]), dayjs(value[1])] : undefined}
        onChange={(_, dateStrings) => {
          const complete = Boolean(dateStrings[0] && dateStrings[1])
          const next: [string, string] | undefined = complete
            ? [dateStrings[0], dateStrings[1]]
            : undefined
          ctx.onChange(patchRosterFilters(ctx.filters, { [spec.field]: next } as TrainingRosterFilters))
          // 起止都选好即生效并收起；只清掉一头等于清除这一项，弹层留着让人接着选
          if (complete) close()
        }}
      />
    </div>
  )
}

function renderFilterBody(spec: RosterColumnFilterSpec, ctx: RosterFilterContext, close: () => void) {
  return spec.kind === 'select'
    ? <SelectFilterBody spec={spec} ctx={ctx} close={close} />
    : <DateRangeFilterBody spec={spec} ctx={ctx} close={close} />
}

// 列头带筛选图标后可用宽度变小，标题会折成两行。按「标题宽度 + 单元格左右内边距 + 图标」
// 把窄列抬到够用：图标 20 + 左间距 4 − 右侧贴边 6；内边距 12 × 2（antd 主题 Table.cellPaddingInline）；
// 汉字按 14px，字母 / 数字 / 符号按 12px（偏宽一点留余量，「GMP」才不会被挤到折行）
const FILTER_ICON_SPACE = 20 + 4 - 6
const HEADER_CELL_PADDING = 12 * 2

function ensureFilterHeaderWidth<T>(
  col: ColumnsType<T>[number], label: string,
): ColumnsType<T>[number] {
  if (typeof col.width !== 'number') return col
  const textWidth = [...label].reduce(
    (sum, char) => sum + (/[\u3000-\u9fff\uff00-\uffef]/.test(char) ? 14 : 12), 0,
  )
  const need = textWidth + HEADER_CELL_PADDING + FILTER_ICON_SPACE
  return need > col.width ? { ...col, width: need } : col
}

/** 给列装配列头筛选：按列 key 匹配规格，附上受控 filteredValue 与自定义筛选弹层 */
export function applyRosterColumnFilters<T>(
  columns: ColumnsType<T>, ctx: RosterFilterContext,
): ColumnsType<T> {
  const byColumn = new Map(ROSTER_COLUMN_FILTERS.map((spec) => [spec.columnKey, spec]))
  return columns.map((col) => {
    const spec = byColumn.get(String(col.key))
    if (!spec) return col
    return {
      ...ensureFilterHeaderWidth(col, spec.label),
      filteredValue: activeFilteredValue(spec, ctx.filters),
      filterDropdown: ({ close }: FilterDropdownProps) => renderFilterBody(spec, ctx, close),
    }
  })
}

// ── 已启用的筛选标签 ────────────────────────────────────────────

interface ActiveFilterChip {
  key: string
  label: string
  text: string
}

function buildActiveChips(filters: TrainingRosterFilters): ActiveFilterChip[] {
  const chips: ActiveFilterChip[] = []
  for (const spec of ROSTER_COLUMN_FILTERS) {
    const value = filters[spec.field]
    if (spec.kind === 'dateRange') {
      if (Array.isArray(value) && value[0] && value[1]) {
        chips.push({ key: spec.columnKey, label: spec.label, text: `${value[0]} 至 ${value[1]}` })
      }
    } else if (typeof value === 'string' && value) {
      chips.push({ key: spec.columnKey, label: spec.label, text: value })
    }
  }
  return chips
}

export function RosterFilterChips({ filters, onChange }: Pick<RosterFilterContext, 'filters' | 'onChange'>) {
  const chips = buildActiveChips(filters)
  if (!chips.length) return null
  const clear = (key: string) => {
    const spec = ROSTER_COLUMN_FILTERS.find((s) => s.columnKey === key)
    if (!spec) return
    onChange(patchRosterFilters(filters, { [spec.field]: undefined } as TrainingRosterFilters))
  }
  return (
    <div className="flex flex-wrap items-center gap-y-1 text-[13px] text-[var(--color-steel)]">
      <span className="mr-2">筛选条件：</span>
      {chips.map((chip) => (
        <Tag
          key={chip.key}
          className="mr-2"
          closable
          onClose={(e) => { e.preventDefault(); clear(chip.key) }}
        >
          <span>{chip.label}</span>
          <span className="ml-1 max-w-[160px] inline-block align-bottom truncate text-[var(--color-ink)]" title={chip.text}>
            {chip.text}
          </span>
        </Tag>
      ))}
      <Button type="link" size="small" onClick={() => onChange({})}>清空</Button>
    </div>
  )
}
