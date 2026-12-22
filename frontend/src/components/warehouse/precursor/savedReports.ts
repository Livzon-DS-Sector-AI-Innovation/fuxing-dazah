import { useCallback, useMemo, useSyncExternalStore } from 'react'
import type { PrecursorReport } from '@/types/warehouse-precursor'

/**
 * 已生成的易制毒三表（浏览器 localStorage）。
 *
 * 每点一次「生成」就把该时间段的三表 + 现存量按时间段存一份；刷新页面或从菜单重新
 * 进入时直接读出来，不用再等飞书。「重新生成」覆盖同一时间段，最多保留最近 6 个时间段。
 * 数据只在本浏览器里：换电脑或清了浏览器数据后需要重新生成。
 *
 * 另外记着「最近查看」的时间段：三张表共用这一条，URL 没带时间段（从菜单进入）时
 * 显示的就是它，入库表 / 出库表 / 平衡表因此保持在同一时段。
 *
 * 存储键带版本号：报表结构变了（如平衡表改为读飞书月度平衡表、批次组多了 month、
 * 平衡表多了签名）就升版本，旧版本的存量不再读取。
 */

const INDEX_KEY = 'fuxing:wh-precursor-reports:v3'
const ENTRY_PREFIX = `${INDEX_KEY}:`
/** 最近查看的时间段（``开始~结束``） */
const CURRENT_KEY = `${INDEX_KEY}-current`
const MAX_SAVED = 6
const PERIOD_PATTERN = /^\d{4}-\d{2}-\d{2}~\d{4}-\d{2}-\d{2}$/

export type SavedPrecursorReport = { v: 3; report: PrecursorReport; savedAt: number }

const isText = (value: unknown): value is string => typeof value === 'string'
const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value)

/** 一行明细（入库/出库）：页面与导出都要用到这几个字段 */
function isListRow(row: unknown): boolean {
  return (
    isRecord(row) &&
    ['cert', 'cert_display', 'name', 'qty', 'unit', 'date', 'batch', 'grade'].every((key) =>
      isText(row[key]),
    )
  )
}

/** 一处签名：签的人（早先存下的数据里可能还带一个 signed_at，不再校验、也不再用） */
function isSignoff(value: unknown): boolean {
  return isRecord(value) && Array.isArray(value.names) && value.names.every(isText)
}

function isBalanceGroup(group: unknown): boolean {
  return (
    isRecord(group) &&
    ['month', 'cert', 'cert_display', 'batch', 'name', 'display_name', 'unit', 'closing'].every(
      (key) => isText(group[key]),
    ) &&
    typeof group.has_inbound === 'boolean' &&
    isSignoff(group.keeper_sign) &&
    Array.isArray(group.lines) &&
    group.lines.every(
      (line) =>
        isRecord(line) &&
        isText(line.dept) &&
        isText(line.balance) &&
        isSignoff(line.user_sign) &&
        isSignoff(line.picker_sign),
    )
  )
}

/** 签字提醒概要（可缺省 / null）：人数、处数是数字，发不到的人是姓名列表 */
function isSignReminder(value: unknown): boolean {
  if (value === undefined || value === null) return true
  return (
    isRecord(value) &&
    isText(value.month) &&
    typeof value.recipients === 'number' &&
    typeof value.unsigned === 'number' &&
    typeof value.dry_run === 'boolean' &&
    Array.isArray(value.unreachable) &&
    value.unreachable.every(isText)
  )
}

/** 只认当前版本的报表结构；结构对不上（旧版本遗留/被改过）就当作没有 */
function isPrecursorReport(value: unknown): value is PrecursorReport {
  if (
    !isRecord(value) ||
    !isText(value.start_date) ||
    !isText(value.end_date) ||
    !isText(value.generated_at) ||
    typeof value.is_whole_month !== 'boolean' ||
    !isSignReminder(value.sign_reminder)
  )
    return false
  return (
    Array.isArray(value.inbound_rows) &&
    value.inbound_rows.every(isListRow) &&
    Array.isArray(value.outbound_rows) &&
    value.outbound_rows.every(isListRow) &&
    Array.isArray(value.balance_groups) &&
    value.balance_groups.every(isBalanceGroup) &&
    Array.isArray(value.balance_months) &&
    value.balance_months.every(isText) &&
    Array.isArray(value.stock_months) &&
    Array.isArray(value.stock_items) &&
    Array.isArray(value.warnings)
  )
}

function parseIndex(raw: string | null): string[] {
  if (!raw) return []
  try {
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter(isText).slice(0, MAX_SAVED) : []
  } catch {
    return []
  }
}

function parseEntry(raw: string | null): SavedPrecursorReport | null {
  if (!raw) return null
  try {
    const parsed: Partial<SavedPrecursorReport> = JSON.parse(raw)
    if (parsed.v !== 3 || typeof parsed.savedAt !== 'number' || !isPrecursorReport(parsed.report)) {
      return null
    }
    return { v: 3, report: parsed.report, savedAt: parsed.savedAt }
  } catch {
    return null
  }
}

/** useSyncExternalStore 的快照必须「同一份数据同一引用」，按存储键 + 原始字符串缓存。 */
const snapshots = new Map<string, { raw: string | null; value: unknown }>()
const listeners = new Set<() => void>()

function readJson<T>(key: string, parse: (raw: string | null) => T): T {
  let raw: string | null = null
  try {
    raw = window.localStorage.getItem(key)
  } catch {
    // 隐私模式/禁用了本地存储：当作没有已保存的报表
  }
  const cached = snapshots.get(key)
  if (cached && cached.raw === raw) return cached.value as T
  const value = parse(raw)
  snapshots.set(key, { raw, value })
  return value
}

function readIndex(): string[] {
  return readJson(INDEX_KEY, parseIndex)
}

const entryKey = (period: string) => `${ENTRY_PREFIX}${period}`

/** 时间段的存储标识：``开始日期~结束日期`` */
export function savedPeriodKey(start: string, end: string): string {
  return `${start}~${end}`
}

/** 「最近查看」只认 ``开始~结束`` 这种写法；被改坏了当作没记过 */
function parseCurrent(raw: string | null): string | null {
  return raw && PERIOD_PATTERN.test(raw) ? raw : null
}

/**
 * 浏览器里记着的「最近查看」（不退回）。
 *
 * 同一个存储键只能配这一个解析函数：readJson 按存储键缓存解析结果，换一个解析函数读同一条
 * 记录，拿到的会是先前那份结果。hook 拿到的快照因此是字符串（按值比较，天然稳定）。
 */
function readRemembered(): string | null {
  return readJson<string | null>(CURRENT_KEY, parseCurrent)
}

/** 最近查看的时间段；没记过（这一版之前生成的存量）退回最近一次生成的 */
function readCurrent(): string | null {
  return readRemembered() ?? readIndex()[0] ?? null
}

function readSaved(start: string | undefined, end: string | undefined): SavedPrecursorReport | null {
  if (typeof window === 'undefined') return null
  const period = start && end ? savedPeriodKey(start, end) : readCurrent()
  if (!period || !readIndex().includes(period)) return null
  return readJson(entryKey(period), parseEntry)
}

/** 记下「最近查看」的时间段；写不进去（隐私模式 / 被禁用）返回 false */
function writeCurrent(period: string): boolean {
  try {
    window.localStorage.setItem(CURRENT_KEY, period)
  } catch {
    return false
  }
  snapshots.delete(CURRENT_KEY)
  return true
}

function subscribe(notify: () => void) {
  listeners.add(notify)
  return () => {
    listeners.delete(notify)
  }
}

/**
 * 已保存的报表：给了时间段就读该时间段的，不给就读最近查看的（没记过则读最近一次生成的）。
 * 服务端渲染与首帧返回 null（与 SSR 一致），挂载后再切到本地存储里的值，避免 hydration 不一致。
 */
export function useSavedPrecursorReport(start?: string, end?: string): SavedPrecursorReport | null {
  const read = useCallback(() => readSaved(start, end), [start, end])
  return useSyncExternalStore(subscribe, read, () => null)
}

/**
 * 最近查看的时间段 ``[开始, 结束]``，没记过为 null。
 * URL 没带时间段时用它把时间段补到 URL 上（没保存过的会因此自动生成），三张表跳到同一时段。
 */
export function useRememberedPrecursorPeriod(): [string, string] | null {
  // 快照必须是「同一份数据同一个引用」：取字符串当快照，拆成数组这一步放进 useMemo
  const current = useSyncExternalStore(subscribe, readRemembered, () => null)
  return useMemo(() => (current ? (current.split('~') as [string, string]) : null), [current])
}

/**
 * 把时间段记为「最近查看」：三张表共用这一条，从菜单进入哪张表都默认显示它。
 * 切到一个已经保存过的时间段不会重新生成（不走 saveGeneratedReport），所以要在这里单独记。
 */
export function touchSavedPeriod(start: string, end: string): void {
  if (typeof window === 'undefined') return
  const period = savedPeriodKey(start, end)
  if (readJson<string | null>(CURRENT_KEY, parseCurrent) === period) return
  if (!writeCurrent(period)) return
  for (const notify of listeners) notify()
}

/** 客户端 hydration 完成后为 true：首帧先画骨架，避免「引导页闪一下再变成已保存的表格」。 */
export function useHydrated(): boolean {
  return useSyncExternalStore(subscribe, () => true, () => false)
}

/**
 * 生成成功后调用。返回是否写入成功——配额满/隐私模式会失败，此时报表只在本次会话内可看。
 */
export function saveGeneratedReport(report: PrecursorReport): boolean {
  if (typeof window === 'undefined') return false
  const period = savedPeriodKey(report.start_date, report.end_date)
  const key = entryKey(period)
  const entry: SavedPrecursorReport = { v: 3, report, savedAt: Date.now() }
  try {
    window.localStorage.setItem(key, JSON.stringify(entry))
  } catch {
    return false
  }
  snapshots.delete(key)
  const others = readIndex().filter((k) => k !== period)
  const evicted = others.slice(MAX_SAVED - 1)
  for (const stale of evicted) {
    try {
      window.localStorage.removeItem(entryKey(stale))
    } catch {
      // 删不掉旧数据不影响使用
    }
    snapshots.delete(entryKey(stale))
  }
  try {
    window.localStorage.setItem(INDEX_KEY, JSON.stringify([period, ...others].slice(0, MAX_SAVED)))
  } catch {
    // 索引写不进去：该时间段仍能按时间段读到，只是「最近一次」可能指不到它
  }
  snapshots.delete(INDEX_KEY)
  // 刚生成的就是正在看的：另外两张表从菜单进入时显示这个时间段
  writeCurrent(period)
  for (const notify of listeners) notify()
  return true
}
