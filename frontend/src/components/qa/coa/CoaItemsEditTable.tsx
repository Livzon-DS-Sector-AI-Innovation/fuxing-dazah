'use client'

import type { ReactNode } from 'react'
import { Button, Input, InputNumber, Popconfirm, Select, Table } from 'antd'
import { ArrowDownOutlined, ArrowUpOutlined } from '@ant-design/icons'
import type { CoaItemInput, CoaStandardItem } from '@/types/qa'
import { VALUE_TYPE_LABEL, VALUE_TYPE_OPTIONS } from './CoaShared'
import styles from './CoaDataTable.module.css'

/** 编辑行：入参形态 + 本地行键（新建行无 id）。 */
export interface CoaItemRow extends CoaItemInput {
  key: string
}

/** 「标准要求」后面再挂的一列（标准详情页放检验方法 SOP 号）。编辑项目时照常显示，能不能改由挂入方决定。 */
export interface CoaItemsExtraColumn {
  title: ReactNode
  /** 像素宽：表是 table-layout: fixed，追加的列要给确定的宽度 */
  width: number
  render: (row: CoaItemRow) => ReactNode
}

let rowSeq = 0

export function toItemRow(item: CoaItemInput): CoaItemRow {
  rowSeq += 1
  return { ...item, key: item.id ?? `new-${rowSeq}` }
}

/** 行集 → 全量替换载荷：排序=行序，空串归 null；数值型行的默认值恒不进载荷。 */
export function rowsToItemPayload(rows: CoaItemRow[]): CoaItemInput[] {
  return rows.map((row, index) => ({
    id: row.id ?? null,
    group_name: row.group_name || null,
    name_cn: (row.name_cn ?? '').trim(),
    name_en: row.name_en || null,
    value_type: row.value_type,
    unit: row.unit || null,
    spec_text: row.spec_text || null,
    spec_min: row.spec_min ?? null,
    spec_max: row.spec_max ?? null,
    sort_order: index,
    default_value:
      row.value_type === 'text' ? row.default_value?.trim() || null : null,
    remark: row.remark || null,
  }))
}

/** 校验：返回首个问题的提示文案，全部合法返回 null。 */
export function validateItemRows(rows: CoaItemRow[]): string | null {
  const blank = rows.find((row) => !(row.name_cn ?? '').trim())
  if (blank) return '存在未填写中文名的项目行'
  // 同表内重名（忽略大小写/首尾空白）；跨标准允许同名（矩阵合并同列）
  const seen = new Set<string>()
  for (const row of rows) {
    const key = (row.name_cn ?? '').trim().toLowerCase()
    if (seen.has(key)) return `项目 [${row.name_cn?.trim()}] 名称重复，同一标准内项目名称需唯一`
    seen.add(key)
  }
  return null
}

/** 读态限值文案：上下限原文照排，不做四舍五入/换算。 */
function formatLimit(
  min: number | null | undefined,
  max: number | null | undefined
): string | null {
  if (min != null && max != null) return `限度 ${min}～${max}`
  if (min != null) return `限度 ≥${min}`
  if (max != null) return `限度 ≤${max}`
  return null
}

/**
 * 标准项目表：读态是文档（一屏看全 32 项的标准要求），编辑态才展开成表单。
 *
 * 六列（挂了 extraColumn 七列）而不是十列——中文名/英文名同格两行、类型与单位同格、标准原文与限度同格；
 * 全量替换语义由调用方提交（带 id=保留更新；不在表中的既有项目由后端软删让号）。
 */
export function CoaItemsEditTable({
  rows,
  onChange,
  editable,
  scrollY = 460,
  focusRowKey,
  extraColumn,
  fitWidth = false,
}: {
  rows: CoaItemRow[]
  onChange: (rows: CoaItemRow[]) => void
  editable: boolean
  /** 表体最大高度；false = 不内部滚动，交给外层容器统一滚 */
  scrollY?: number | false
  /** 新增行定位：该行挂载时聚焦中文名输入框，浏览器会把整行滚进可视区 */
  focusRowKey?: string | null
  extraColumn?: CoaItemsExtraColumn
  /** 编辑态不给最小宽度：按容器宽度铺满，靠百分比列宽收窄、不出横向滚动（批量导入的核对区用） */
  fitWidth?: boolean
}) {
  const updateRow = (key: string, patch: Partial<CoaItemRow>) => {
    onChange(rows.map((row) => (row.key === key ? { ...row, ...patch } : row)))
  }

  const removeRow = (key: string) => onChange(rows.filter((row) => row.key !== key))

  const moveRow = (key: string, offset: -1 | 1) => {
    const index = rows.findIndex((row) => row.key === key)
    const target = index + offset
    if (index < 0 || target < 0 || target >= rows.length) return
    const next = [...rows]
    const [moved] = next.splice(index, 1)
    next.splice(target, 0, moved)
    onChange(next)
  }

  return (
    <Table<CoaItemRow>
      rowKey="key"
      size="small"
      className={styles.table}
      dataSource={rows}
      pagination={false}
      // 百分比列宽：读态与编辑态都不再靠横向滚动，窄容器（导入抽屉）自动收窄
      tableLayout="fixed"
      // 编辑态给一版最小宽度：窄屏（1024）字段会摊成 60px，宁可横向滚也不要挤碎输入框；
      // 读态不加 x，表头 sticky 才能贴住页面滚动。
      // 960 而不是 980：编辑时页面会让目录让出宽度，这里要再扣掉纵向滚动条的 11px gutter，
      // 否则 1440 屏下全列刚好放得下、却仍多出 7px 的横向滚动。
      scroll={
        editable && !fitWidth
          ? { x: 960 + (extraColumn?.width ?? 0), ...(scrollY ? { y: scrollY } : {}) }
          : scrollY
            ? { y: scrollY }
            : undefined
      }
      columns={[
        {
          title: '#',
          width: 44,
          align: 'right',
          render: (_v, _row, index) => <span className={styles.index}>{index + 1}</span>,
        },
        {
          title: '项目',
          width: editable || extraColumn ? '30%' : '34%',
          render: (_v, row) =>
            editable ? (
              <div className={styles.stack}>
                <Input
                  size="small"
                  value={row.name_cn}
                  placeholder="项目中文名"
                  aria-label="项目中文名"
                  autoFocus={row.key === focusRowKey}
                  onChange={(e) => updateRow(row.key, { name_cn: e.target.value })}
                />
                <Input
                  size="small"
                  value={row.name_en ?? ''}
                  placeholder="English name"
                  aria-label="项目英文名"
                  onChange={(e) => updateRow(row.key, { name_en: e.target.value })}
                />
              </div>
            ) : (
              <div className={styles.nameCell}>
                <div className={styles.name} title={row.name_cn}>
                  {row.name_cn}
                </div>
                {row.name_en && (
                  <div className={styles.nameEn} title={row.name_en}>
                    {row.name_en}
                  </div>
                )}
              </div>
            ),
        },
        {
          title: '类型',
          width: editable ? 176 : 96,
          render: (_v, row) =>
            editable ? (
              <div className={styles.pair}>
                <Select
                  size="small"
                  style={{ flex: '1 1 0', minWidth: 0 }}
                  value={row.value_type}
                  options={VALUE_TYPE_OPTIONS}
                  aria-label="值类型"
                  // 切到数值型时清掉默认值（默认值仅文本型可用，后端同口径 422）
                  onChange={(next) =>
                    updateRow(row.key, {
                      value_type: next,
                      ...(next === 'number' ? { default_value: null } : {}),
                    })
                  }
                />
                <Input
                  size="small"
                  className={styles.unitInput}
                  value={row.unit ?? ''}
                  placeholder="单位"
                  aria-label="单位"
                  onChange={(e) => updateRow(row.key, { unit: e.target.value })}
                />
              </div>
            ) : (
              <span className={styles.type}>
                {VALUE_TYPE_LABEL[row.value_type]}
                {row.unit && <span className={styles.unit}>（{row.unit}）</span>}
              </span>
            ),
        },
        {
          title: '标准要求',
          render: (_v, row) =>
            editable ? (
              <div className={styles.stack}>
                <Input
                  size="small"
                  value={row.spec_text ?? ''}
                  placeholder="≤3.0% / 2.5～4.5 / 白色粉末"
                  aria-label="标准原文"
                  onChange={(e) => updateRow(row.key, { spec_text: e.target.value })}
                />
                <div className={styles.pair}>
                  <InputNumber
                    size="small"
                    value={row.spec_min}
                    placeholder="下限"
                    aria-label="下限"
                    onChange={(next) => updateRow(row.key, { spec_min: next })}
                  />
                  <InputNumber
                    size="small"
                    value={row.spec_max}
                    placeholder="上限"
                    aria-label="上限"
                    onChange={(next) => updateRow(row.key, { spec_max: next })}
                  />
                </div>
              </div>
            ) : (
              <div>
                {row.spec_text ? (
                  <div className={styles.specText} title={row.spec_text}>
                    {row.spec_text}
                  </div>
                ) : (
                  <span className={styles.empty}>—</span>
                )}
                {row.value_type === 'number' &&
                  (() => {
                    const limit = formatLimit(row.spec_min, row.spec_max)
                    // 数值型却没有可判限度：明确标出来，免得读成"没写=合格"
                    return limit ? (
                      <div className={styles.limit}>{limit}</div>
                    ) : (
                      <div className={styles.noLimit}>未设限度</div>
                    )
                  })()}
              </div>
            ),
        },
        ...(extraColumn
          ? [
              {
                title: extraColumn.title,
                width: extraColumn.width,
                render: (_v: unknown, row: CoaItemRow) => extraColumn.render(row),
              },
            ]
          : []),
        ...(editable
          ? [
              {
                title: '默认值',
                width: 96,
                render: (_v: unknown, row: CoaItemRow) =>
                  row.value_type === 'text' ? (
                    <Input
                      size="small"
                      value={row.default_value ?? ''}
                      placeholder="符合规定"
                      aria-label="登记默认值"
                      title="登记 COA 时预填该文字（可改）"
                      onChange={(e) => updateRow(row.key, { default_value: e.target.value })}
                    />
                  ) : (
                    <span className={styles.empty}>—</span>
                  ),
              },
              {
                title: '操作',
                width: 136,
                render: (_v: unknown, row: CoaItemRow) => (
                  <span className={styles.rowOps}>
                    <Button
                      type="text"
                      size="small"
                      aria-label="上移"
                      icon={<ArrowUpOutlined />}
                      onClick={() => moveRow(row.key, -1)}
                    />
                    <Button
                      type="text"
                      size="small"
                      aria-label="下移"
                      icon={<ArrowDownOutlined />}
                      onClick={() => moveRow(row.key, 1)}
                    />
                    <Popconfirm title="删除该行？" onConfirm={() => removeRow(row.key)}>
                      <Button type="text" size="small" danger>
                        删除
                      </Button>
                    </Popconfirm>
                  </span>
                ),
              },
            ]
          : []),
      ]}
    />
  )
}

/** 兼容入口：标准详情 items → 可编辑行。 */
export function standardItemsToRows(items: CoaStandardItem[]): CoaItemRow[] {
  return items.map(toItemRow)
}
