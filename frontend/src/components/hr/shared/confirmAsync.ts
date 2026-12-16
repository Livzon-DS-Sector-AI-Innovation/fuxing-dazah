import type { ModalFuncProps } from 'antd'
import type { App } from 'antd'

type AppModal = ReturnType<typeof App.useApp>['modal']

/**
 * 确认框收口：antd 6.6.2 + React 19 下 modal.confirm 的 onOk 返回 promise
 * 时，异步完成后确认框与遮罩不会自动关闭（只有 Escape 能关，残留的
 * .ant-modal-wrap 会拦截整页点击）。这里统一把 onOk 变成 fire-and-forget：
 * 对话框立即关闭，异步结果由调用方用 message 反馈。
 */
export function confirmAsync(
  modal: AppModal,
  config: Omit<ModalFuncProps, 'onOk'> & { onOk: () => Promise<void> | void },
): void {
  const { onOk, ...rest } = config
  modal.confirm({
    ...rest,
    onOk: () => {
      void onOk()
    },
  })
}
