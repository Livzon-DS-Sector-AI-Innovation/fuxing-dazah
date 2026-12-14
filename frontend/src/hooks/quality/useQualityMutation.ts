'use client'

// 质量模块写操作（新增/修改/删除/导入等）的统一入口：直连请求函数 → React Query mutation。
// 失败提示、成功提示、写后让相关查询失效重取，都由这里兜底。

import { useMutation, useQueryClient, type QueryKey } from '@tanstack/react-query'
import { App } from 'antd'
import { getErrMsg } from '@/lib/quality'
import type { ActionResult } from '@/types/quality'

interface QualityMutationOptions<TData> {
  /** 成功提示文案；传 false 不提示（调用方自己提示或要接后续流程时用） */
  successMessage?: string | false | ((data: TData) => string)
  /** 写完后要失效重取的 query key（按前缀匹配，如 ['quality', 'materials']） */
  invalidate?: QueryKey[]
  /** 失败时不弹提示（调用方自己处理错误态时用） */
  silent?: boolean
  onSuccess?: (data: TData) => void | Promise<void>
  onError?: (err: Error) => void
}

/** 写操作 hook。action 是 lib/api/quality 里返回 ActionResult 的请求函数，接收一个参数对象。 */
export function useQualityMutation<TVars, TData>(
  action: (vars: TVars) => Promise<ActionResult<TData>>,
  options: QualityMutationOptions<TData> = {},
) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const { invalidate, onSuccess: onOk, onError: onErr, silent } = options
  return useMutation<TData, Error, TVars>({
    mutationFn: async (vars: TVars) => {
      const res = await action(vars)
      if (!res.success) throw new Error(res.error)
      return res.data
    },
    onSuccess: async (data: TData) => {
      const text = typeof options.successMessage === 'function' ? options.successMessage(data) : options.successMessage
      if (text) message.success(text)
      if (invalidate) {
        await Promise.all(invalidate.map((queryKey) => queryClient.invalidateQueries({ queryKey })))
      }
      await onOk?.(data)
    },
    onError: (err: Error) => {
      if (!silent) message.error(getErrMsg(err))
      onErr?.(err)
    },
  })
}
