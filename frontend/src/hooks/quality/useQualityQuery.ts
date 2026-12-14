'use client'

// 质量模块取数的统一入口：直连请求函数（lib/api/quality，返回 ActionResult）→ React Query。
// 竞态防护、静默刷新不闪 loading、轮询、失败提示都由这里兜底，组件里不再手写
// useState + useCallback + useEffect 三件套。

import { useEffect, useRef } from 'react'
import { useQuery, keepPreviousData, type QueryKey } from '@tanstack/react-query'
import { App } from 'antd'
import { getErrMsg, unwrap } from '@/lib/quality'
import type { ActionResult } from '@/types/quality'

interface QualityQueryOptions {
  /** 数据的新鲜期：这段时间内重新挂载不发请求（毫秒） */
  staleTime?: number
  /** 轮询间隔（毫秒）；不传不轮询 */
  refetchInterval?: number | false
  /** 查询参数变化时保留上一份数据，分页/筛选不闪空白 */
  keepPreviousData?: boolean
  /** 为 false 时不发请求（等前置条件满足再取） */
  enabled?: boolean
  /** 请求失败不弹提示（页面自己渲染错误态时用） */
  silent?: boolean
}

/**
 * 取数 hook。key 决定缓存与去重：同一 key 多处使用只发一次请求，参数变化才算新查询。
 * action 是 lib/api/quality 里返回 ActionResult 的请求函数，不接收参数——查询参数通过闭包传入，
 * 并且必须同时体现在 key 里，否则参数变了也不会重新取。
 */
export function useQualityQuery<T>(key: QueryKey, action: () => Promise<ActionResult<T>>, options: QualityQueryOptions = {}) {
  const { message } = App.useApp()
  const silent = options.silent
  const result = useQuery<T>({
    queryKey: key,
    queryFn: () => unwrap(action()),
    staleTime: options.staleTime ?? 30_000,
    refetchInterval: options.refetchInterval,
    enabled: options.enabled,
    placeholderData: options.keepPreviousData ? keepPreviousData : undefined,
    retry: 1,
  })
  // React Query v5 的 useQuery 没有 onError 回调了，改为在 effect 里提示。
  // 只在「从非失败态进入失败态」时弹：轮询/自动刷新连续失败不重复提示，避免每 30 秒弹一条
  const { status, error } = result
  const prevStatusRef = useRef(status)
  useEffect(() => {
    if (status === 'error' && prevStatusRef.current !== 'error' && !silent) message.error(getErrMsg(error))
    prevStatusRef.current = status
  }, [status, error, silent, message])
  return result
}
