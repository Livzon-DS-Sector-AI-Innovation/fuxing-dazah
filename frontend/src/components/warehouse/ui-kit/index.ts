// 仓储模块级 UI 套件（ui-kit）：仓储页面共用。
// 消费方一律 `import { ... } from '@/components/warehouse/ui-kit'`。
// 2026-11-30 从 components/ui-kit 收敛入模块目录（唯一消费方是仓储；
// 若未来出现第二个模块复用，再上提到 components/ui-kit）。
export { StatCard, StatDelta } from './StatCard'
export { EmptyGuide } from './EmptyGuide'
export { StatusTag } from './StatusTag'
export { SectionCard } from './SectionCard'
export { FeedGroup, FeedRow } from './FeedGroup'
export { PageHeader } from './PageHeader'
export { DonutChart, GaugeChart, RankBarChart, SingleTrendChart, TrendAreaChart, ensureWarehouseTheme, type ChartTone } from './charts'
export { TONE_STYLE, TONE_TAG_COLOR, TONE_HEX, type Tone } from './tokens'
