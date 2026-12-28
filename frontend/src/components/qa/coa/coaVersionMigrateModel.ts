// 更新版本迁入的纯逻辑：字段的默认对应，以及哪些地方要人工确认。
// 不含 React / antd，只带 import type，可用 Node 24 类型剥离直接跑用例。
import type { CoaMigrateSources, CoaProductField, CoaReport, CoaStandardItem } from '@/types/qa'
import { pairBatchFields, pairItems } from './coaCopyModel'

export type MigrateKind = 'batch' | 'item'

/** 新版本的一个字段（批次字段或检测项目）：迁入时的落点。 */
export interface MigrateTarget {
  kind: MigrateKind
  /** 批次字段键 / 项目 id */
  key: string
  label: string
  /** 检测项目的标准要求：给不熟悉这份模板的人看它是什么 */
  hint?: string | null
}

/** 旧版本里有值、新版本没有落点的字段。 */
export interface MigrateDropped {
  kind: MigrateKind
  key: string
  label: string
  /** 这些批号在这一格上有值；迁入后不保留 */
  batches: string[]
}

export interface MigratePlan {
  /** 将迁入新版本的批号 */
  batches: string[]
  /** 字段对应（目标 → 来源），原样提交给迁入接口 */
  sources: CoaMigrateSources
  /** 配到来源的字段数 */
  matched: number
  /** 新版本有、还没配到来源的字段：不配就沿用默认值或为空 */
  newTargets: MigrateTarget[]
  /** 新版本的全部字段（落点）：人工选过来源的行仍要显示出来，方便改选/清空 */
  targets: MigrateTarget[]
  /** 旧版本有值、新版本没有对应字段的：这些值不会迁入 */
  dropped: MigrateDropped[]
  /** 有缺失或对不上的字段，要先让人确认 */
  needsConfirm: boolean
}

export interface MigratePlanInput {
  /** 新版本的字段与项目（批次字段不含内置 3 项） */
  newItems: CoaStandardItem[]
  newBatchFields: CoaProductField[]
  oldItems: CoaStandardItem[]
  oldBatchFields: CoaProductField[]
  /** 旧版本里未出报的登记（出具页矩阵行） */
  pendingRows: Pick<CoaReport, 'batch_no' | 'value_map' | 'batch_info'>[]
}

/** 人工调整过的选择：「落点 → 来源」，null = 明确不配（迁入后留空）。 */
export type MigratePicks = Record<string, string | null>

const slotKey = (kind: MigrateKind, key: string) => `${kind}:${key}`

/** 同名默认对应（先按编码/键，再按唯一的归一中文名，见 coaCopyModel），没人改过。 */
export function buildMigratePlan(input: MigratePlanInput): MigratePlan {
  return resolveMigratePlan(input, {})
}

/** 人工调整后的计划：picks 叠在自动配对之上。给某个落点配上来源，那个来源字段就不再算「对不上」。 */
export function resolveMigratePlan(input: MigratePlanInput, picks: MigratePicks): MigratePlan {
  const { newItems, newBatchFields, oldItems, oldBatchFields, pendingRows } = input
  const autoItems = pairItems(newItems, oldItems)
  const autoFields = pairBatchFields(newBatchFields, oldBatchFields)
  const targets: MigrateTarget[] = [
    ...newBatchFields.map((field) => ({
      kind: 'batch' as const,
      key: field.key,
      label: field.label_cn,
    })),
    ...newItems.map((item) => ({
      kind: 'item' as const,
      key: item.id,
      label: item.name_cn,
      hint: item.spec_text,
    })),
  ]

  const itemSources: Record<string, string> = {}
  const batchSources: Record<string, string> = {}
  const usedItems = new Set<string>()
  const usedFields = new Set<string>()
  const newTargets: MigrateTarget[] = []
  for (const target of targets) {
    const picked = picks[slotKey(target.kind, target.key)]
    // 人工选过的优先（显式清空也算选过）；没动过的用自动配对
    const source =
      picked !== undefined
        ? picked
        : target.kind === 'item'
          ? autoItems[target.key]
          : autoFields[target.key]
    if (!source) {
      // 明确选了「不配」的算人已经确认过留空，不再列为缺失
      if (picked === undefined) newTargets.push(target)
      continue
    }
    // 一个来源只能配一个落点：同一个旧字段被配给多个新字段时，当它还没定、交回人工确认
    const used = target.kind === 'item' ? usedItems : usedFields
    if (used.has(source)) {
      newTargets.push(target)
      continue
    }
    if (target.kind === 'item') {
      itemSources[target.key] = source
      usedItems.add(source)
    } else {
      batchSources[target.key] = source
      usedFields.add(source)
    }
  }

  /** 在这一格上有值的批号。 */
  const batchesWithValue = (kind: MigrateKind, key: string): string[] =>
    pendingRows
      .filter((row) => {
        if (kind === 'item') {
          const cell = row.value_map?.[key]
          return cell != null && (cell.num != null || Boolean(cell.text))
        }
        return Boolean(row.batch_info?.[key])
      })
      .map((row) => row.batch_no)

  const dropped: MigrateDropped[] = [
    ...oldItems
      .filter((item) => !usedItems.has(item.id))
      .map((item) => ({
        kind: 'item' as const,
        key: item.id,
        label: item.name_cn,
        batches: batchesWithValue('item', item.id),
      })),
    ...oldBatchFields
      .filter((field) => !usedFields.has(field.key))
      .map((field) => ({
        kind: 'batch' as const,
        key: field.key,
        label: field.label_cn,
        batches: batchesWithValue('batch', field.key),
      })),
  ].filter((entry) => entry.batches.length > 0)

  return {
    batches: pendingRows.map((row) => row.batch_no),
    sources: { item_sources: itemSources, batch_sources: batchSources },
    matched: Object.keys(itemSources).length + Object.keys(batchSources).length,
    newTargets,
    targets,
    dropped,
    // 没有记录要迁时就没什么可确认的
    needsConfirm:
      pendingRows.length > 0 && (newTargets.length > 0 || dropped.length > 0),
  }
}
