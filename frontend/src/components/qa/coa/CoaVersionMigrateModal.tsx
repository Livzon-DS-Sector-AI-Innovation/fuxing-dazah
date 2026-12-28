'use client'

import { useState } from 'react'
import { App, Button, Modal, Select, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { CheckCircleFilled, ExclamationCircleFilled } from '@ant-design/icons'
import type { CoaMigrateSources, CoaReport, CoaStandard } from '@/types/qa'
import { stripBuiltinFields } from './CoaBatchFieldsEditor'
import {
  resolveMigratePlan,
  type MigrateDropped,
  type MigrateKind,
  type MigratePicks,
  type MigratePlanInput,
  type MigrateTarget,
} from './coaVersionMigrateModel'
import pageStyles from './CoaIssuancePage.module.css'
import styles from './CoaVersionMigrateModal.module.css'

/** 分组标题行（新版本新增的字段 / 旧版有值、新版没有的）。 */
interface GroupRow {
  type: 'group'
  key: string
  label: string
}

/** 需要人看一眼的行：新版本缺来源的落点，或旧版对不上的字段。 */
interface AttentionRow {
  type: 'attention'
  key: string
  /** 序号：只给需要确认的行编，连着编 */
  no: number
  label: string
  /** 检测项目的标准要求 */
  hint?: string | null
  /** 新版本缺来源的落点（要选来源） */
  target?: MigrateTarget
  /** 旧版对不上的字段（值不迁） */
  dropped?: MigrateDropped
}

type MigrateRow = GroupRow | AttentionRow

/** 来源下拉的一个选项：旧版本的一个字段，带上它在几条待迁记录里有值。 */
interface SourceOption {
  value: string
  label: string
  filled: number
}

const isGroup = (row: MigrateRow): row is GroupRow => row.type === 'group'
const slotKey = (kind: MigrateKind, key: string) => `${kind}:${key}`

/** 这一格在这条记录里有没有值。 */
const hasValue = (row: CoaReport, kind: MigrateKind, key: string): boolean => {
  if (kind === 'batch') return Boolean(row.batch_info?.[key])
  const cell = row.value_map?.[key]
  return cell != null && (cell.num != null || Boolean(cell.text))
}

/**
 * 更新版本迁入的确认：新版本和旧版本的字段没法全部自动对应时，把对不上/缺失的字段
 * 摆出来让人定。表的形式沿用「复制到其它模板」——左边目标字段，右边选来源。
 *
 * 能自动对应的字段不列出（只在上面报个数）；新版本多出来的字段不选来源就迁入后留空，
 * 旧版本有值而新版本没有的字段，值不会迁入，这里点名列出有值的批号。
 */
export function CoaVersionMigrateModal({
  old,
  next,
  pendingRows,
  onConfirm,
  onClose,
}: {
  /** 被接替的旧版本（详情：带项目与生效批次字段） */
  old: CoaStandard
  /** 新版本（详情） */
  next: CoaStandard
  /** 旧版本里没出过报的登记（出具页矩阵行） */
  pendingRows: CoaReport[]
  onConfirm: (sources: CoaMigrateSources) => Promise<void>
  onClose: () => void
}) {
  const { message } = App.useApp()
  const [picks, setPicks] = useState<MigratePicks>({})
  const [saving, setSaving] = useState(false)

  const oldItems = old.items ?? []
  const oldBatchFields = stripBuiltinFields(old.batch_fields ?? [])
  const newBatchFields = stripBuiltinFields(next.batch_fields ?? [])
  const input: MigratePlanInput = {
    newItems: next.items ?? [],
    newBatchFields,
    oldItems,
    oldBatchFields,
    pendingRows,
  }
  const plan = resolveMigratePlan(input, picks)
  // 选了来源的行曾经会从「未配来源」里掉出去；用 picks 把选过的行接回来，
  // 确认前还能看到并改选/清空，不会一点就消失
  const pickedSlots = new Set(Object.keys(picks))
  const newTargetSlots = new Set(plan.newTargets.map((target) => slotKey(target.kind, target.key)))
  const editableTargets = plan.targets.filter(
    (target) => newTargetSlots.has(slotKey(target.kind, target.key)) || pickedSlots.has(slotKey(target.kind, target.key)),
  )

  /** 来源下拉的选项：项目对项目；批次字段对同类型的批次字段（日期不往文本里配）。 */
  const sourceOptions = (target: MigrateTarget): SourceOption[] => {
    const optionOf = (kind: MigrateKind, key: string, label: string): SourceOption => ({
      value: key,
      label,
      filled: pendingRows.filter((row) => hasValue(row, kind, key)).length,
    })
    // 一个来源只能配一个落点：已经被别的字段用掉的不再出现在这里
    const usedSources =
      target.kind === 'item'
        ? Object.entries(plan.sources.item_sources)
        : Object.entries(plan.sources.batch_sources)
    const usedElsewhere = new Set(
      usedSources.filter(([key]) => key !== target.key).map(([, source]) => source),
    )
    if (target.kind === 'item') {
      return oldItems
        .filter((item) => !usedElsewhere.has(item.id))
        .map((item) => optionOf('item', item.id, item.name_cn))
    }
    const targetType = newBatchFields.find((field) => field.key === target.key)?.field_type
    return oldBatchFields
      .filter((field) => field.field_type === targetType)
      .filter((field) => !usedElsewhere.has(field.key))
      .map((field) => optionOf('batch', field.key, field.label_cn))
  }

  const attention: AttentionRow[] = [
    ...editableTargets.map((target) => ({
      type: 'attention' as const,
      key: slotKey(target.kind, target.key),
      label: target.label,
      hint: target.hint,
      target,
    })),
    ...plan.dropped.map((dropped) => ({
      type: 'attention' as const,
      key: `dropped:${slotKey(dropped.kind, dropped.key)}`,
      label: dropped.label,
      dropped,
    })),
  ].map((row, index) => ({ ...row, no: index + 1 }))

  const rows: MigrateRow[] = [
    ...(editableTargets.length
      ? [
          {
            type: 'group',
            key: 'group:new',
            label: '新版本新增的字段：选来源；不选则沿用默认值或为空',
          } satisfies GroupRow,
          ...attention.filter((row) => row.target),
        ]
      : []),
    ...(plan.dropped.length
      ? [
          {
            type: 'group',
            key: 'group:dropped',
            label: '旧版本有值、新版本没有对应字段的：这些值不会迁入',
          } satisfies GroupRow,
          ...attention.filter((row) => row.dropped),
        ]
      : []),
  ]

  const batches = plan.batches
  // 批号多时只列前几个：全部写出来会把一句话撑成一段
  const shownBatches =
    batches.length > 5 ? `${batches.slice(0, 5).join('、')} 等 ${batches.length} 条` : batches.join('、')
  const pendingCount = attention.length

  const handleConfirm = async () => {
    setSaving(true)
    try {
      await onConfirm(plan.sources)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '迁入失败，请稍后重试')
    } finally {
      setSaving(false)
    }
  }

  const columns: ColumnsType<MigrateRow> = [
    {
      title: '#',
      key: 'index',
      width: 44,
      // 分组标题行：第一格横跨整行；需要确认的行在第一格画左边线
      onCell: (row) => (isGroup(row) ? { colSpan: 4 } : { className: styles.attention }),
      render: (_value, row) =>
        isGroup(row) ? (
          <span className={styles.groupLabel}>{row.label}</span>
        ) : (
          <span className={pageStyles.sheetIndex}>{row.no}</span>
        ),
    },
    {
      title: '字段',
      key: 'field',
      onCell: (row) => (isGroup(row) ? { colSpan: 0 } : {}),
      render: (_value, row) =>
        isGroup(row) ? null : (
          <div className={pageStyles.itemCell}>
            <span className={pageStyles.entryName}>{row.label}</span>
            {row.hint && <span className={pageStyles.entrySpec}>{row.hint}</span>}
          </div>
        ),
    },
    {
      title: `来源（${old.code}）`,
      key: 'source',
      width: 300,
      onCell: (row) => (isGroup(row) ? { colSpan: 0 } : {}),
      render: (_value, row) => {
        if (isGroup(row)) return null
        if (row.dropped) return <span className={styles.droppedNote}>新版本没有这个字段</span>
        const target = row.target!
        const slot = slotKey(target.kind, target.key)
        return (
          <Select<SourceOption['value'], SourceOption>
            size="small"
            className={styles.sourceSelect}
            aria-label={`${row.label} 的来源`}
            placeholder="选择来源"
            allowClear
            showSearch={{ optionFilterProp: 'label' }}
            value={
              target.kind === 'item'
                ? plan.sources.item_sources[target.key]
                : plan.sources.batch_sources[target.key]
            }
            options={sourceOptions(target)}
            optionRender={(option) => (
              <div className={styles.sourceOption}>
                <span className={styles.sourceName}>{option.data.label}</span>
                <span className={styles.sourceValue}>
                  {option.data.filled > 0 ? `${option.data.filled} 条有值` : '未填'}
                </span>
              </div>
            )}
            onChange={(next) => setPicks((prev) => ({ ...prev, [slot]: next ?? null }))}
          />
        )
      },
    },
    {
      title: '说明',
      key: 'note',
      width: 280,
      onCell: (row) => (isGroup(row) ? { colSpan: 0 } : {}),
      render: (_value, row) => {
        if (isGroup(row)) return null
        if (row.dropped) {
          const { batches: droppedBatches } = row.dropped
          return (
            <span className={styles.droppedNote}>
              {droppedBatches.length} 条记录有值，不会迁入
              <span className={styles.droppedBatches} title={droppedBatches.join('、')}>
                {droppedBatches.length > 3
                  ? `${droppedBatches.slice(0, 3).join('、')} 等`
                  : droppedBatches.join('、')}
              </span>
            </span>
          )
        }
        return <span className={pageStyles.fieldHint}>不选来源则沿用默认值，没有默认值就为空</span>
      },
    },
  ]

  return (
    <Modal
      title="迁入未出报登记"
      open
      width={860}
      onCancel={onClose}
      footer={[
        <Button key="cancel" onClick={onClose} disabled={saving}>
          取消
        </Button>,
        <Button key="confirm" type="primary" loading={saving} onClick={() => void handleConfirm()}>
          确认迁入 {batches.length} 条
        </Button>,
      ]}
    >
      <p className={styles.lead}>
        将 <b>{batches.length}</b> 条未出报的登记从 <b>{old.code}</b> 移到 <b>{next.code}</b>
        <span className={styles.batches} title={batches.join('、')}>
          ：{shownBatches}
        </span>
      </p>
      <p
        className={`${styles.status} ${pendingCount > 0 ? styles.statusAttention : ''}`}
        aria-live="polite"
      >
        {pendingCount > 0 ? (
          <>
            <ExclamationCircleFilled className={styles.statusIcon} />
            已对应 {plan.matched} 个字段，{pendingCount} 处需确认
          </>
        ) : (
          <>
            <CheckCircleFilled className={`${styles.statusIcon} ${styles.statusIconOk}`} />
            所有字段都已对应，确认后直接迁入
          </>
        )}
      </p>
      {rows.length > 0 ? (
        <div className={styles.tableScroll}>
          <Table<MigrateRow>
            rowKey="key"
            size="small"
            className={pageStyles.sheetTable}
            dataSource={rows}
            pagination={false}
            rowClassName={(row) => (isGroup(row) ? styles.groupRow : '')}
            columns={columns}
          />
        </div>
      ) : (
        <p className={styles.resolved}>没有需要确认的字段了。</p>
      )}
    </Modal>
  )
}
