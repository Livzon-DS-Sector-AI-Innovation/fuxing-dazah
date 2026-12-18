'use client'

import { useMemo } from 'react'
import { Alert, Empty, Spin } from 'antd'
import type { EChartsOption } from 'echarts'
import ReactECharts from 'echarts-for-react'
import { antdTheme } from '@/lib/antd-theme'
import { AprChromeStyles, AprMeta } from './AprChrome'
import {
  buildTrendRefLines,
  refLabelWidth,
  spreadLabelYs,
  type AprRefLineKind,
} from './AprTrendShared'
import type { AprTrend, AprTrendPointStatus } from '@/types/qa'

// ECharts 画在 canvas 上，读不到 CSS 变量，统一从 antd 主题 token 取色（与 DESIGN.md 同源）。
// 轴标签用 steel(#787671, 对白底约 4.7:1) 承载 12px 文字：quaternary 只有约 2.5:1，达不到 AA。
const TOKEN = antdTheme.token!
const T = {
  stone: TOKEN.colorTextTertiary!,
  hairline: TOKEN.colorBorder!,
}
const LINE_COLOR = TOKEN.colorPrimary!
const SPEC_COLOR = TOKEN.colorError!
const OOT_COLOR = TOKEN.colorWarning!
const MEAN_COLOR = TOKEN.colorSuccess!
// 警戒限的棕与导出报告/样例图同色；主题里没有棕色 token，只能在这里写死一次。
const WARN_COLOR = '#8B4A1C'

/** 各类参考线的颜色与线型。实线=行动/标准级、虚线=警戒/OOT 级：
 *  除了颜色再用线型区分一层，黑白打印或色觉差异下也分得开。 */
const REF_LINE_STYLE: Record<AprRefLineKind, { color: string; type: 'solid' | 'dashed' | 'dotted' }> = {
  spec: { color: SPEC_COLOR, type: 'solid' },
  oot: { color: OOT_COLOR, type: 'dashed' },
  action: { color: OOT_COLOR, type: 'solid' },
  warn: { color: WARN_COLOR, type: 'dashed' },
}

/** 主题色十六进制 → 带透明度 rgba（canvas 读不了 CSS 变量，也不能写死色值
 *  跟丢主题换肤）。 */
function withAlpha(hex: string, alpha: number): string {
  const n = Number.parseInt(hex.slice(1), 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
}
const STATUS_COLOR: Record<AprTrendPointStatus, string> = {
  normal: LINE_COLOR,
  oot: OOT_COLOR,
  oos: SPEC_COLOR,
}
const STATUS_LABEL: Record<AprTrendPointStatus, string> = {
  normal: '正常',
  oot: 'OOT 预警',
  oos: 'OOS 超标',
}

// 参考线标签排在绘图区右侧的留白里：字号 11 的标签高约 13，标签之间留 17；距绘图区 8px。
const REF_LABEL = { fontSize: 11, pitch: 17, gap: 8 } as const

type MarkLine = {
  yAxis: number
  name: string
  color: string
  type: 'solid' | 'dashed' | 'dotted'
  /** 均值的数值已经写在图表上方的元信息里，参考线不再重复标注，避免多条标签挤在一起。 */
  labelled?: boolean
}

type ChartRefs = {
  spec: boolean
  oot: boolean
  warn: boolean
  action: boolean
  mean: boolean
}

type LegendItem = {
  key: string
  label: string
  kind: 'line' | 'dot' | 'rule'
  color: string
  border?: 'solid' | 'dashed' | 'dotted'
}

function categoryLabel(category: AprTrend['categories'][number]): string {
  return category.row_seq > 1
    ? `${category.batch_no}·${category.row_seq}`
    : category.batch_no
}

/** 单字段趋势图：多值字段画 N 条曲线，共用一套参考线（与 Word 同口径）。 */
export function AprTrendChart({
  trend,
  loading = false,
  error = null,
  height = 340,
}: {
  trend: AprTrend | null
  loading?: boolean
  /** 请求失败原因：与「还没选列/暂无数据」的空态区分开，不误导用户。 */
  error?: string | null
  /** 弹窗里给图表更高的画布；页内使用时保持默认。 */
  height?: number
}) {
  const chart = useMemo(() => {
    if (!trend) return null
    const { item, stats, categories, series } = trend
    const points = series.flatMap((entry) => entry.points).filter((point) => point != null)
    if (categories.length === 0 || points.length === 0) return null
    const values = points.map((point) => point!.value)
    const dataMin = Math.min(...values)
    const dataMax = Math.max(...values)
    const multi = series.length > 1

    // 限值参考线由后端 limits 决定（见 buildTrendRefLines），配置了就恒画（不做
    // 贴近过滤），y 轴范围随之扩展到限度线——与导出报告同口径。
    const refLines = buildTrendRefLines(trend.limits)
    const meanLine: MarkLine | null =
      stats.mean != null
        ? {
            yAxis: stats.mean,
            name: `均值 ${stats.mean.toFixed(4)}`,
            color: MEAN_COLOR,
            type: 'dotted',
            labelled: false,
          }
        : null
    const markLines: MarkLine[] = [
      ...refLines.map((line) => ({
        yAxis: line.value,
        name: line.name,
        ...REF_LINE_STYLE[line.kind],
      })),
      ...(meanLine ? [meanLine] : []),
    ]
    const refs: ChartRefs = {
      spec: refLines.some((line) => line.kind === 'spec'),
      oot: refLines.some((line) => line.kind === 'oot'),
      warn: refLines.some((line) => line.kind === 'warn'),
      action: refLines.some((line) => line.kind === 'action'),
      mean: meanLine != null,
    }

    // 让所有真正画出来的参考线都落在坐标轴内，图例才不会承诺一条看不见的线。
    const axisMin = Math.min(dataMin, ...markLines.map((line) => line.yAxis))
    const axisMax = Math.max(dataMax, ...markLines.map((line) => line.yAxis))
    const axisPad = Math.max(
      (axisMax - axisMin) * 0.06,
      Math.abs(axisMax) * 0.002,
      0.001,
    )
    // 坐标轴取 1/2/5 × 10^n 的整齐步长，避免出现 27.081040695832808 这种刻度。
    const rawMin = axisMin - axisPad
    const rawMax = axisMax + axisPad
    const rough = (rawMax - rawMin) / 5 || 0.001
    const magnitude = 10 ** Math.floor(Math.log10(rough))
    const norm = rough / magnitude
    const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * magnitude
    const axisStep = Number(step.toPrecision(12))
    const axisFloor = Math.floor(rawMin / axisStep) * axisStep
    const axisCeil = Math.ceil(rawMax / axisStep) * axisStep

    const many = categories.length > 15
    const sparse = categories.length > 8
    const showYear = new Set(categories.map((category) => category.year)).size > 1
    // 38 个长批号全标必然叠在一起；按弹窗宽度定标签数量，每隔几个标一次，悬停仍能看全量。
    const viewport = typeof window === 'undefined' ? 1440 : window.innerWidth
    const chartWidth = Math.min(1180, viewport - 32) - 96
    const targetLabels = Math.max(3, Math.min(8, Math.floor(chartWidth / 110)))
    const labelInterval = Math.max(0, Math.ceil(categories.length / targetLabels) - 1)
    const rotate = sparse ? 30 : 0

    // 参考线标签画在绘图区右侧的留白里，从线端自然接出来。ECharts 的 markLine 标签
    // 没有防重叠，这里按坐标轴范围算出每条线的像素 y，把挤在一起的标签上下错开
    // （见 spreadLabelYs）；留白宽度随最长的标签走。
    const grid = { left: 64, right: 24, top: 40, bottom: many ? 104 : sparse ? 78 : 48 }
    const toPx = (value: number) =>
      grid.top + ((axisCeil - value) / (axisCeil - axisFloor)) * (height - grid.top - grid.bottom)
    const labelled = markLines.filter((m) => m.labelled !== false)
    const spread = spreadLabelYs(
      labelled.map((m) => toPx(m.yAxis)),
      REF_LABEL.pitch,
      height - grid.bottom - REF_LABEL.fontSize / 2,
    )
    // 各标签相对自己线端的纵向位移；没挤在一起的标签位移为 0，正对线端
    const labelShift = new Map(labelled.map((m, i) => [m, toPx(m.yAxis) - spread[i]]))
    grid.right = Math.max(
      grid.right,
      REF_LABEL.gap * 2 + Math.max(0, ...labelled.map((m) => refLabelWidth(m.name, REF_LABEL.fontSize))),
    )

    const seriesOption = series.map((entry, index) => ({
      type: 'line' as const,
      name: entry.label,
      symbol: 'circle',
      symbolSize: 9,
      showSymbol: true,
      // 多值曲线和单值曲线保持同一套颜色/点形状，取值差异不靠配色区分。
      lineStyle: { color: LINE_COLOR, width: 2.5 },
      itemStyle: { color: LINE_COLOR, borderColor: '#ffffff', borderWidth: 1 },
      emphasis: { scale: 1.6 },
      data: entry.points.map((point) => {
        if (!point) return null
        const statusColor = STATUS_COLOR[point.status]
        return {
          value: point.value,
          // 未检出点画空心：位置是口径映射的 0，不是实测值
          itemStyle: point.nd
            ? { color: '#ffffff', borderColor: statusColor, borderWidth: 2 }
            : {
                color: statusColor,
                borderColor: '#ffffff',
                borderWidth: 1,
              },
        }
      }),
      ...(index === 0
        ? {
            markLine: {
              symbol: 'none',
              label: {
                position: 'insideEndTop' as const,
                align: 'left' as const,
                verticalAlign: 'middle' as const,
                fontSize: REF_LABEL.fontSize,
                color: T.stone,
              },
              // distance 是 [横向, 纵向]：横向取负把标签送到线端右侧留白，纵向是标签相对线端的位移
              data: markLines.map((m) => ({
                name: m.name,
                yAxis: m.yAxis,
                lineStyle: { color: m.color, type: m.type, width: 1 },
                label: {
                  show: m.labelled !== false,
                  formatter: m.name,
                  color: m.color,
                  distance: [-REF_LABEL.gap, labelShift.get(m) ?? 0],
                },
              })),
            },
          }
        : {}),
    }))

    const option: EChartsOption = {
      grid,
      tooltip: {
        trigger: 'axis',
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [params]
          const first = list[0] as { dataIndex?: number }
          const idx = first?.dataIndex ?? 0
          const category = categories[idx]
          if (!category) return ''
          const header = `批号：${category.batch_no}${showYear ? `（${category.year} 年）` : ''}${
            category.row_seq > 1 ? `（第 ${category.row_seq} 行）` : ''
          }`
          const rows = series.map((entry) => {
            const point = entry.points[idx]
            if (!point) return `${entry.label}：—`
            const value = point.nd
              ? `${point.text ?? '未检出'}（按 0 计入统计）`
              : `${point.value}${item.unit ?? ''}`
            return `${entry.label}：${value}　${STATUS_LABEL[point.status]}`
          })
          return [header, ...rows].join('<br/>')
        },
      },
      xAxis: {
        type: 'category',
        data: categories.map(categoryLabel),
        axisLabel: {
          color: T.stone,
          fontSize: 12,
          interval: labelInterval,
          rotate,
          margin: 8,
          // 窄屏下即便按间隔抽稀也可能碰到，交给 ECharts 再隐藏重叠的标签。
          hideOverlap: true,
        },
        axisTick: { alignWithLabel: true },
        axisLine: { lineStyle: { color: T.hairline } },
      },
      yAxis: {
        type: 'value',
        // 轴顶标单位，和表内数值的单位提醒保持一致
        name: item.unit ?? '',
        nameTextStyle: { color: T.stone, fontSize: 12 },
        nameGap: 12,
        min: axisFloor,
        max: axisCeil,
        interval: axisStep,
        axisLabel: {
          color: T.stone,
          fontSize: 12,
          formatter: (value: number) => Number(value.toFixed(4)).toString(),
        },
        splitLine: { lineStyle: { color: T.hairline } },
      },
      ...(many
        ? {
            dataZoom: [
              {
                type: 'slider' as const,
                height: 16,
                bottom: 12,
                brushSelect: false,
                showDetail: false,
                borderColor: T.hairline,
                backgroundColor: 'transparent',
                fillerColor: withAlpha(LINE_COLOR, 0.1),
                handleStyle: { color: '#ffffff', borderColor: T.hairline },
                moveHandleStyle: { color: T.hairline },
                dataBackground: {
                  lineStyle: { color: T.hairline },
                  areaStyle: { color: 'rgba(0, 0, 0, 0.02)' },
                },
                selectedDataBackground: {
                  lineStyle: { color: LINE_COLOR },
                  areaStyle: { color: withAlpha(LINE_COLOR, 0.08) },
                },
              },
            ],
          }
        : {}),
      series: seriesOption,
    }
    return { option, refs, multi }
  }, [trend, height])

  if (loading)
    return (
      <div style={{ padding: 32, textAlign: 'center' }}>
        <Spin />
      </div>
    )
  if (error) {
    return (
      <div style={{ padding: 24 }}>
        <Alert type="error" showIcon title="趋势加载失败" description={error} />
      </div>
    )
  }
  if (!trend) return <Empty description="选择一个数值字段查看趋势" style={{ padding: 24 }} />
  if (!chart) return <Empty description="该字段暂无数据点" style={{ padding: 24 }} />

  const { stats } = trend
  const multi = trend.series.length > 1
  const legendItems: LegendItem[] = [
    ...(multi
      ? trend.series.map((entry) => ({
          key: `series-${entry.item_id}`,
          label: entry.label,
          kind: 'line' as const,
          color: LINE_COLOR,
        }))
      : []),
    ...(multi
      ? []
      : [{ key: 'normal', label: '正常', kind: 'line' as const, color: LINE_COLOR }]),
    { key: 'oot', label: 'OOT 预警', kind: 'dot', color: OOT_COLOR },
    { key: 'oos', label: 'OOS 超标', kind: 'dot', color: SPEC_COLOR },
  ]
  if (chart.refs.spec) {
    legendItems.push({ key: 'spec', label: '标准限度', kind: 'rule', color: SPEC_COLOR, border: 'solid' })
  }
  if (chart.refs.oot) {
    legendItems.push({ key: 'ootLine', label: 'OOT 限', kind: 'rule', color: OOT_COLOR, border: 'dashed' })
  }
  if (chart.refs.action) {
    legendItems.push({ key: 'action', label: '行动限', kind: 'rule', color: OOT_COLOR, border: 'solid' })
  }
  if (chart.refs.warn) {
    legendItems.push({ key: 'warn', label: '警戒限', kind: 'rule', color: WARN_COLOR, border: 'dashed' })
  }
  if (chart.refs.mean) {
    legendItems.push({ key: 'mean', label: '均值', kind: 'rule', color: MEAN_COLOR, border: 'dotted' })
  }

  return (
    <div>
      <div className={AprChromeStyles.trendMeta}>
        <AprMeta
          items={[
            multi && stats.batch_count != null
              ? `n = ${stats.count}（覆盖 ${stats.batch_count} 批）`
              : `n = ${stats.count}`,
            stats.nd_count != null && stats.nd_count > 0
              ? `未检出 ${stats.nd_count}`
              : false,
            stats.mean != null ? `均值 ${stats.mean.toFixed(4)}` : false,
            stats.stdev != null ? `σ ${stats.stdev.toFixed(4)}` : false,
            stats.min != null ? `范围 ${stats.min} ~ ${stats.max}` : false,
            stats.cpk != null
              ? `CPK ${stats.cpk.toFixed(2)}${stats.cpk_level ? `（${stats.cpk_level}）` : ''}`
              : false,
          ]}
        />
      </div>
      <div className={AprChromeStyles.chartLegend} role="list" aria-label="图例">
        {legendItems.map((entry) => (
          <span key={entry.key} className={AprChromeStyles.legendItem} role="listitem">
            {entry.kind === 'dot' ? (
              <span
                className={AprChromeStyles.legendDot}
                style={{ background: entry.color }}
              />
            ) : entry.kind === 'line' ? (
              <span
                className={AprChromeStyles.legendLine}
                style={{ background: entry.color }}
              />
            ) : (
              <span
                className={AprChromeStyles.legendRule}
                style={{
                  borderTopColor: entry.color,
                  borderTopStyle: entry.border ?? 'solid',
                }}
              />
            )}
            {entry.label}
          </span>
        ))}
      </div>
      <ReactECharts option={chart.option} style={{ height }} notMerge />
    </div>
  )
}
