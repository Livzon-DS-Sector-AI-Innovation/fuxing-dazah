'use client'

import { useState } from 'react'
import { App, Button, InputNumber, Modal, Table, Tag, Typography } from 'antd'
import { confirmTaskResult } from '@/actions/quality'
import { useQualityMutation } from '@/hooks/quality'

export interface LcConfirmItem {
  result_id: string
  item_name: string
  result_value: number | null
  is_pass: boolean | null
  draft: number | null
  done: boolean
}

interface LcConfirmModalProps {
  open: boolean
  taskId: string
  /** 解析得到的待确认项；组件按 key 重挂载来接收新一批 */
  initialItems: LcConfirmItem[]
  /** 关闭并进入任务（「稍后到任务里确认」/ 右上角关闭） */
  onClose: () => void
  /** 全部归入完成后进入任务 */
  onDone: () => void
}

/** 逐项确认归入检验填报：解析值已暂存任务（待确认），可逐项修正数值后确认，按标准限度重新判定。 */
export function LcConfirmModal({ open, taskId, initialItems, onClose, onDone }: LcConfirmModalProps) {
  const { message } = App.useApp()
  const [items, setItems] = useState(initialItems)
  const confirmOne = useQualityMutation(
    (v: { resultId: string; value?: number }) => confirmTaskResult(taskId, v.resultId, v.value),
    { successMessage: false },
  )

  const markDone = (resultId: string) => setItems((prev) => prev.map((x) => (x.result_id === resultId ? { ...x, done: true } : x)))

  const confirmAll = async () => {
    for (const it of items) {
      if (it.done) continue
      try {
        await confirmOne.mutateAsync({ resultId: it.result_id, value: it.draft ?? undefined })
      } catch {
        return // 失败提示已由 mutation 统一弹出；已归入的保持已归入，下次接着确认
      }
      markDone(it.result_id)
    }
    message.success('已全部确认归入')
    onDone()
  }

  return (
    <Modal
      title="逐项确认归入检验填报"
      open={open}
      onCancel={onClose}
      footer={[
        <Button key="later" onClick={onClose}>稍后到任务里确认</Button>,
        <Button key="ok" type="primary" loading={confirmOne.isPending} onClick={() => { void confirmAll() }}
          disabled={items.every((x) => x.done)}>
          全部归入并进入任务
        </Button>,
      ]}
    >
      <Typography.Paragraph type="secondary">
        解析值已暂存任务（待确认）。可逐项修正数值后确认归入（按标准限度重新判定），或全部归入后进入任务继续填报。
      </Typography.Paragraph>
      <Table
        size="small"
        rowKey="result_id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '项目', dataIndex: 'item_name', key: 'item_name', width: 180 },
          {
            title: '数值（可改）', key: 'value', width: 150,
            render: (_: unknown, it: LcConfirmItem) => (
              <InputNumber size="small" precision={2} value={it.draft}
                onChange={(v) => setItems((prev) => prev.map((x) => (x.result_id === it.result_id ? { ...x, draft: v === null ? null : Number(v) } : x)))}
                style={{ width: '100%' }} />
            ),
          },
          {
            title: '解析判定', key: 'judge', width: 90,
            render: (_: unknown, it: LcConfirmItem) => it.is_pass === null ? <Tag>未判定</Tag>
              : it.is_pass ? <Tag color="success">合格</Tag> : <Tag color="error">不合格</Tag>,
          },
          {
            title: '操作', key: 'actions', width: 100,
            render: (_: unknown, it: LcConfirmItem) => it.done
              ? <Tag color="green">已归入</Tag>
              : (
                <Button size="small" type="primary" loading={confirmOne.isPending}
                  onClick={async () => {
                    try {
                      await confirmOne.mutateAsync({ resultId: it.result_id, value: it.draft ?? undefined })
                      message.success('已归入')
                      markDone(it.result_id)
                    } catch { /* 失败提示已由 mutation 弹出 */ }
                  }}>
                  确认归入
                </Button>
              ),
          },
        ]}
      />
    </Modal>
  )
}
