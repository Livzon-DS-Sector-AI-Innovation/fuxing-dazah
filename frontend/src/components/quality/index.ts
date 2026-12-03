// Quality 模块组件的对外出口：只暴露页面级组件和 Provider。
// 模块内部一律用相对路径引用，不要经这里转一圈（会形成循环依赖）。

export { QualityQueryProvider } from './QualityQueryProvider'
export { PageGuideButton } from './shared/PageGuideButton'

// 液相解析
export { LcParseWorkbench } from './lc/LcParseWorkbench'
export { LcRecordDetail } from './lc/LcRecordDetail'
// 产品标准 / 报告模板
export { StandardsBrowser } from './standards/StandardsBrowser'
export { default as TemplatesManager } from './templates/TemplatesManager'
// 检验填报 / 任务看板
export { default as TaskAndPlans } from './task/TaskAndPlans'
export { default as TaskDetail } from './task/TaskDetail'
export { default as TaskBoard } from './task/TaskBoard'
// 总览 / 汇总 / 报告单
export { QualityDashboard } from './summary/QualityDashboard'
export { default as SummaryView } from './summary/SummaryView'
export { default as SopSummary } from './summary/SopSummary'
export { ReportRegistry } from './summary/ReportRegistry'
export { SerialRegistry } from './summary/SerialRegistry'
// 批放行
export { default as BatchReleases } from './release/BatchReleases'
// 物料
export { default as MaterialContainers } from './material/MaterialContainers'
export { default as MaterialRequests } from './material/MaterialRequests'
export { default as ScanStation } from './material/ScanStation'
// 实验室
export { default as LabItems } from './lab/LabItems'
export { default as MicroRecords } from './lab/MicroRecords'
// 留样 / 环境
export { default as RetainedSamples } from './retained/RetainedSamples'
export { default as EnvMonitor } from './env/EnvMonitor'
