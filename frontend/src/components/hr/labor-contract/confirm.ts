'use client'

// 确认框收口（人事模块内共用：合同、证件导入都用它）。
// antd 6.6.2 + React 19 下 modal.confirm 的 onOk 返回 promise 时，异步完成后确认框不会自动关闭
// （遮罩残留、点什么都点不动）。这里统一 fire-and-forget：对话框立即关掉，
// 异步结果由调用方用 message 反馈。
// 这里的确认框都是危险操作（删除合同、放弃导入）：初始焦点放在「取消」上，
// 连按回车不会顺着就确认掉。

import type { ModalFuncProps } from 'antd'
import type { App } from 'antd'

type AppModal = ReturnType<typeof App.useApp>['modal']

export function confirmAsync(
  modal: AppModal,
  config: Omit<ModalFuncProps, 'onOk'> & { onOk: () => Promise<void> | void },
): void {
  const { onOk, ...rest } = config
  modal.confirm({
    ...rest,
    focusable: { autoFocusButton: 'cancel', ...rest.focusable },
    onOk: () => {
      void onOk()
    },
  })
}
