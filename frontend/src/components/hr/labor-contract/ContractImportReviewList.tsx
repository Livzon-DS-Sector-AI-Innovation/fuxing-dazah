'use client'

// 导入核对列表：每份文件一行，按「可直接确认 / 请确认 / 需处理 / 已确认」归拢，
// 点「核对」进入单份核对面；没有任何提示的行可以一键全部确认。

import { Button, Empty, Segmented, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  draftProblems,
  idCardChecksumOk,
  IMPORT_STATE_TEXT,
  formatSize,
  maskIdCard,
  reviewState,
  type ImportReviewState,
} from '@/lib/hr'
import { ToneTag, type Tone } from './ContractCells'
import type { ImportRow } from './contractImportTypes'
import styles from './laborContract.module.css'

export type ReviewFilter = 'all' | 'todo' | 'blocked' | 'done'

const STATE_TONE: Record<ImportReviewState, Tone> = {
  ready: 'done',
  check: 'warning',
  blocked: 'risk',
  confirmed: 'neutral',
}

/** 这一行的核对状态：按当前填的值判定，不只看后端识别时给的提示 */
const rowState = (row: ImportRow): ImportReviewState =>
  reviewState({ confirmed: row.confirmed, problems: draftProblems(row.draft), flags: row.flags })

function periodText(row: ImportRow): string {
  const { draft } = row
  if (!draft.start_date) return '—'
  return `${draft.start_date} ~ ${draft.term_kind === 'open' ? '无固定期限' : draft.end_date || '（缺到期日）'}`
}

interface Props {
  rows: ImportRow[]
  filter: ReviewFilter
  onFilter: (filter: ReviewFilter) => void
  onReview: (id: string) => void
  onRemove: (id: string) => void
  /** 一键确认所有没有任何提示的行 */
  onBulkConfirm: () => void
}

export default function ContractImportReviewList({ rows, filter, onFilter, onReview, onRemove, onBulkConfirm }: Props) {
  const counts = { all: rows.length, todo: 0, blocked: 0, done: 0 }
  for (const row of rows) {
    const state = rowState(row)
    if (state === 'confirmed') counts.done += 1
    else {
      counts.todo += 1
      if (state === 'blocked') counts.blocked += 1
    }
  }
  const readyCount = rows.filter((row) => rowState(row) === 'ready').length

  const visible = rows.filter((row) => {
    if (filter === 'done') return row.confirmed
    if (filter === 'blocked') return rowState(row) === 'blocked'
    if (filter === 'todo') return !row.confirmed
    return true
  })

  const columns: ColumnsType<ImportRow> = [
    {
      title: '状态', key: 'state', width: 112,
      render: (_, row) => <ToneTag tone={STATE_TONE[rowState(row)]}>{IMPORT_STATE_TEXT[rowState(row)]}</ToneTag>,
    },
    {
      title: '文件', key: 'file', width: 260, render: (_, row) => (
        <div className={styles.cellStack}>
          <span className={`${styles.cellMain} ${styles.fileName}`} title={row.filename}>{row.filename}</span>
          <span className={styles.cellSub}>{formatSize(row.size)} · {row.page_count} 页</span>
        </div>
      ),
    },
    {
      title: '员工', key: 'employee', width: 220, render: (_, row) => (
        row.employee ? (
          <div className={styles.cellStack}>
            <span className={styles.cellLine}>
              <span className={styles.cellMain}>{row.employee.name}</span>
              <span className={styles.cellCode}>{row.employee.employee_number}</span>
            </span>
            <span className={styles.cellSub}>{row.employee.department}</span>
          </div>
        ) : (
          <span className={styles.cellMuted}>未对上员工</span>
        )
      ),
    },
    {
      title: '身份证号', key: 'id', width: 172, render: (_, row) => (
        row.id_card ? (
          <span className={styles.cellLine}>
            <span className={styles.cellNum}>{maskIdCard(row.id_card)}</span>
            {idCardChecksumOk(row.id_card) ? null : <ToneTag tone="warning">校验位不对</ToneTag>}
          </span>
        ) : <span className={styles.cellMuted}>—</span>
      ),
    },
    {
      title: '合同期限', key: 'period', width: 240,
      render: (_, row) => <span className={styles.cellNum}>{periodText(row)}</span>,
    },
    {
      title: '操作', key: 'actions', width: 132, fixed: 'end',
      render: (_, row) => (
        <span className={styles.cellLine}>
          <Button size="small" type="link" className={styles.rowAction}
            onClick={(e) => { e.stopPropagation(); onReview(row.id) }}>
            {row.confirmed ? '查看' : '核对'}
          </Button>
          <Tooltip title="从这次导入里移除（暂存的文件一并删掉）">
            <Button size="small" type="link" className={styles.rowAction} danger
              onClick={(e) => { e.stopPropagation(); onRemove(row.id) }}>
              移除
            </Button>
          </Tooltip>
        </span>
      ),
    },
  ]

  return (
    <div className="flex flex-col gap-3">
      <div className={styles.chips}>
        <Segmented
          value={filter}
          onChange={(v) => onFilter(v as ReviewFilter)}
          aria-label="按核对状态筛选"
          options={[
            { value: 'all', label: `全部 ${counts.all}` },
            { value: 'todo', label: `待确认 ${counts.todo}` },
            { value: 'blocked', label: `需处理 ${counts.blocked}` },
            { value: 'done', label: `已确认 ${counts.done}` },
          ]}
        />
        <div className={styles.toolbarActions}>
          {readyCount > 0 && (
            <Button onClick={onBulkConfirm}>一键确认无疑问的 {readyCount} 份</Button>
          )}
        </div>
      </div>

      <Table<ImportRow>
        rowKey="id"
        size="small"
        pagination={false}
        columns={columns}
        dataSource={visible}
        scroll={{ x: 1100, y: 'calc(100vh - 330px)' }}
        rowClassName={(row) => (row.confirmed ? '' : 'cursor-pointer')}
        onRow={(row) => ({ onClick: () => onReview(row.id) })}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个筛选下没有文件" /> }}
      />
    </div>
  )
}
