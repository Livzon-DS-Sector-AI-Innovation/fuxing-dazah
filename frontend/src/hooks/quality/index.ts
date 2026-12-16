// Quality 模块数据 hooks：取数 / 写操作统一走 React Query 包 lib/api/quality 的请求函数。

export { useQualityQuery } from './useQualityQuery'
export { useQualityMutation } from './useQualityMutation'
export { useHasPermission } from './useHasPermission'
export { useCrossTabSignal, broadcastSignal } from './useCrossTabSignal'
