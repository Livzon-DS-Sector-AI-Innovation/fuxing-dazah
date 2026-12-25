'use client'

import { Button, Input, Popconfirm, Table } from 'antd'
import { ArrowDownOutlined, ArrowUpOutlined, WarningOutlined } from '@ant-design/icons'
import type { QaSpecItemRow } from './QaSpecModel'
import tableStyles from './coa/CoaDataTable.module.css'
import styles from './QaStructuredData.module.css'

function text(value: string | null | undefined): string {
  return value?.trim() ? value : ''
}

/**
 * 质量标准的检验项目表：只列检验项目和检验方法（大类、合格标准不提取）。
 * 读态是文档（一屏看全），编辑态才展开成表单。
 * 带 flag 的行底色标黄并在检验方法格给出原因——底色、图标、文字三重标识，不只靠颜色。
 */
export function QaSpecItemsTable({
  rows,
  onChange,
  editable,
  rowFlags,
  scrollY = 360,
  scrollX = 860,
  focusRowKey,
  disabled = false,
}: {
  rows: QaSpecItemRow[]
  onChange?: (rows: QaSpecItemRow[]) => void
  editable: boolean
  /** 编辑态额外套用的逐行提示（键 = 行号）；行自带的 flag 优先 */
  rowFlags?: Record<string, string>
  scrollY?: number | false
  /** 编辑态表格的最小宽度；放进窄抽屉时调小，免得检验方法列被挤到横向滚动条外 */
  scrollX?: number
  /** 新增行定位：该行挂载时聚焦项目名输入框，浏览器会把整行滚进可视区 */
  focusRowKey?: string | null
  /** 保存请求进行中时只读，不能再改行或删行。 */
  disabled?: boolean
}) {
  const updateRow = (key: string, patch: Partial<QaSpecItemRow>) =>
    onChange?.(rows.map((row) => (row.key === key ? { ...row, ...patch } : row)))

  const removeRow = (key: string) => onChange?.(rows.filter((row) => row.key !== key))

  const moveRow = (key: string, offset: -1 | 1) => {
    const index = rows.findIndex((row) => row.key === key)
    const target = index + offset
    if (index < 0 || target < 0 || target >= rows.length) return
    const next = [...rows]
    const [moved] = next.splice(index, 1)
    next.splice(target, 0, moved)
    onChange?.(next)
  }

  const flagOf = (row: QaSpecItemRow, index: number) =>
    row.flag || rowFlags?.[String(row.row_no ?? index + 1)]

  return (
    // 列宽：序号、操作定宽，检验方法按百分比，检验项目不写宽度——拿剩下的。
    // 别给内容列都写百分比：加起来不满表宽时，富余会全落到定宽的序号列上（窄抽屉里序号列能占到 120px）
    <Table<QaSpecItemRow>
      rowKey="key"
      size="small"
      className={tableStyles.table}
      dataSource={rows}
      pagination={false}
      tableLayout="fixed"
      rowClassName={(row, index) => (flagOf(row, index) ? styles.flaggedRow : '')}
      scroll={editable ? { x: scrollX, ...(scrollY ? { y: scrollY } : {}) } : scrollY ? { y: scrollY } : undefined}
      columns={[
        {
          title: '#',
          width: 44,
          align: 'right',
          render: (_v, _row, index) => <span className={tableStyles.index}>{index + 1}</span>,
        },
        {
          title: '检验项目',
          render: (_v, row) =>
            editable ? (
              <div className={tableStyles.stack}>
                <Input
                  size="small"
                  disabled={disabled}
                  value={text(row.name_cn)}
                  placeholder="项目名（照抄原文，含尾部星号）"
                  aria-label="项目中文名"
                  autoFocus={row.key === focusRowKey}
                  onChange={(e) => updateRow(row.key, { name_cn: e.target.value })}
                />
                <Input size="small" disabled={disabled} value={text(row.name_en)} placeholder="English" aria-label="项目英文名" onChange={(e) => updateRow(row.key, { name_en: e.target.value })} />
              </div>
            ) : (
              <div className={tableStyles.nameCell}>
                <div className={styles.readName} title={text(row.name_cn)}>{text(row.name_cn) || <span className={tableStyles.empty}>—</span>}</div>
                {row.name_en && <div className={styles.readNameEn}>{row.name_en}</div>}
              </div>
            ),
        },
        {
          title: '检验方法',
          width: '30%',
          render: (_v, row, index) => {
            const flag = flagOf(row, index)
            return (
              <>
                {editable ? (
                  <div className={tableStyles.stack}>
                    <Input
                      size="small"
                      disabled={disabled}
                      value={text(row.method_code)}
                      placeholder="SOP.03.5214"
                      aria-label="检验方法编号"
                      status={flag && flag.includes('方法编号') ? 'warning' : undefined}
                      onChange={(e) => updateRow(row.key, { method_code: e.target.value })}
                    />
                    <Input size="small" disabled={disabled} value={text(row.method_source)} placeholder="方法来源" aria-label="方法来源" onChange={(e) => updateRow(row.key, { method_source: e.target.value })} />
                  </div>
                ) : (
                  <div className={tableStyles.nameCell}>
                    <div className={styles.readName} title={text(row.method_code)}>{text(row.method_code) || <span className={tableStyles.empty}>—</span>}</div>
                    {row.method_source && <div className={styles.readNameEn}>{row.method_source}</div>}
                  </div>
                )}
                {flag && (
                  <div className={styles.flagNote}>
                    <WarningOutlined aria-label="需要核对" />
                    <span>{flag}</span>
                  </div>
                )}
              </>
            )
          },
        },
        ...(editable
          ? [
              {
                title: '操作',
                // 上移、下移两个图标按钮加「删除」文字按钮，116px 会把「删除」截掉一角
                width: 132,
                render: (_v: unknown, row: QaSpecItemRow) => (
                  <span className={tableStyles.rowOps}>
                    <Button type="text" size="small" disabled={disabled} aria-label="上移" icon={<ArrowUpOutlined />} onClick={() => moveRow(row.key, -1)} />
                    <Button type="text" size="small" disabled={disabled} aria-label="下移" icon={<ArrowDownOutlined />} onClick={() => moveRow(row.key, 1)} />
                    <Popconfirm title="删除该行？" disabled={disabled} onConfirm={() => removeRow(row.key)}>
                      <Button type="text" size="small" danger disabled={disabled}>删除</Button>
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
