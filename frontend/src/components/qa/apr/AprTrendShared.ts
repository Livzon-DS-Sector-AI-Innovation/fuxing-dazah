// 趋势图参考线的纯函数：从 AprTrendChart 拆出，无 React 依赖、只含类型导入，
// 便于用 Node 直跑用例。画线口径与后端 resolve_trend_limits / Word 报告图一致。

import type { AprItem, AprTrendLimits } from '@/types/qa'

export type AprRefLineKind = 'spec' | 'oot' | 'warn' | 'action'
export type AprRefLineSide = 'min' | 'max'

/** 一条限值参考线（均值线不走这里，由图表另画）。 */
export interface AprRefLine {
  kind: AprRefLineKind
  side: AprRefLineSide
  value: number
  /** 画在线端右侧的标签，如「行动上限 30」。 */
  name: string
}

/** 参考线来源键 → 类型/上下侧/标签；键序即画线顺序，与后端 limits 的键序一致。 */
const REF_LINE_META: Record<
  keyof AprTrendLimits,
  { kind: AprRefLineKind; side: AprRefLineSide; label: string }
> = {
  spec_max: { kind: 'spec', side: 'max', label: '标准上限' },
  spec_min: { kind: 'spec', side: 'min', label: '标准下限' },
  oot_max: { kind: 'oot', side: 'max', label: 'OOT 上限' },
  oot_min: { kind: 'oot', side: 'min', label: 'OOT 下限' },
  action_max: { kind: 'action', side: 'max', label: '行动上限' },
  action_min: { kind: 'action', side: 'min', label: '行动下限' },
  warn_max: { kind: 'warn', side: 'max', label: '警戒上限' },
  warn_min: { kind: 'warn', side: 'min', label: '警戒下限' },
}

/**
 * 趋势图要画的限值参考线：直接读后端 limits，页面不再按类别判断画哪一套。
 *
 * 后端 resolve_trend_limits 已按类别算好该画哪些线——关键工艺参数 = 标准限 +
 * 警戒/行动限（不画 OOT），其余 = 标准/OOT 限，不画的键为 null。这里只把键
 * 翻成类型与标签，页面与 Word 导出图才不会各画各的。
 */
export function buildTrendRefLines(
  limits: AprTrendLimits | undefined,
): AprRefLine[] {
  if (!limits) return []
  return (Object.keys(REF_LINE_META) as (keyof AprTrendLimits)[]).flatMap(
    (key) => {
      const value = limits[key]
      if (value == null) return []
      const { kind, side, label } = REF_LINE_META[key]
      // 统计推算的限值带浮点噪声（标准 8.3~8.6 的警戒上限是 8.524999999999999），
      // 按 12 位有效数字收干净；画线仍用原值。
      return [{ kind, side, value, name: `${label} ${Number(value.toPrecision(12))}` }]
    },
  )
}

/**
 * 参考线标签防重叠（像素）。ys 是各标签正对自己线时的中心 y，返回与之一一对应的新中心 y：
 * 相邻标签至少隔 pitch，且总位移最小——挤在一起的标签以各自贴线位置的中心对称排开；
 * 自下而上收回越界，最下面的标签不越过 bottom（横轴上方）。
 */
export function spreadLabelYs(ys: number[], pitch: number, bottom: number): number[] {
  const order = ys.map((_, i) => i).sort((a, b) => ys[a] - ys[b])
  const blocks: { sum: number; members: number[] }[] = []
  for (const i of order) {
    blocks.push({ sum: ys[i], members: [i] })
    // 相邻两块的中心距装不下「两块并排」所需的一半间距时并成一块，并完再看前一块
    for (let k = blocks.length - 1; k > 0; k--) {
      const prev = blocks[k - 1]
      const cur = blocks[k]
      const need = ((prev.members.length + cur.members.length) / 2) * pitch
      if (cur.sum / cur.members.length - prev.sum / prev.members.length >= need) break
      prev.sum += cur.sum
      prev.members.push(...cur.members)
      blocks.pop()
    }
  }
  const out = [...ys]
  for (const { sum, members } of blocks) {
    members.forEach((i, k) => {
      out[i] = sum / members.length + (k - (members.length - 1) / 2) * pitch
    })
  }
  for (let k = order.length - 1; k >= 0; k--) {
    out[order[k]] = Math.min(out[order[k]], k < order.length - 1 ? out[order[k + 1]] - pitch : bottom)
  }
  return out
}

/** 标签宽度估算（像素）：汉字按字号、其余字符按 0.6 字号。只用来给右侧留白定宽。 */
export function refLabelWidth(text: string, fontSize: number): number {
  let width = 0
  for (const ch of text) width += ch.charCodeAt(0) > 0x2e7f ? fontSize : fontSize * 0.6
  return width
}

/** 关键工艺参数图上警戒/行动限的来源说明（弹窗元信息用）；其它类别返回 null。 */
export function cppLimitSourceLabel(
  item: AprItem,
  limits: AprTrendLimits | undefined,
): string | null {
  if (item.category !== 'cpp') return null
  const configured = [item.warn_min, item.warn_max, item.action_min, item.action_max].filter(
    (value) => value != null,
  ).length
  const drawn = limits
    ? [limits.warn_min, limits.warn_max, limits.action_min, limits.action_max].filter(
        (value) => value != null,
      ).length
    : 0
  if (configured === 0) {
    return drawn > 0 ? '警戒/行动限 按统计推算' : '未画警戒/行动限（未配置，统计也推不出）'
  }
  // 成对回退：画的线比配置的多，说明有一对落到了统计值
  return drawn > configured ? '警戒/行动限 配置值优先，其余按统计推算' : '警戒/行动限 按配置值'
}
