'use client'

import { useState } from 'react'
import { App, Button, InputNumber, Modal, Table, Tag, Typography } from 'antd'
import { confirmTaskResult } from '@/lib/api/quality'
import { useQualityMutation } from '@/hooks/quality'

export interface LcConfirmItem {
  result_id: string
  item_name: string
  result_value: number | null
  is_pass: boolean | null
  draft: number | null
  /** 用户碰过数值输入框（包括清空）：已清空时禁止确认归入，防止解析原值被静默归入 */
  edited: boolean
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

  // 已清空的行不能确认归入：提交「无值」后端会按解析原值归入，与操作员清空意图相反；
  // 正确去处是进任务在表格里直接编辑该行（后端同口径）
  const isCleared = (it: LcConfirmItem) => it.edited && it.draft === null

  const confirmAll = async () => {
    const cleared = items.filter((it) => !it.done && isCleared(it))
    const pending = items.filter((it) => !it.done && !isCleared(it))
    if (cleared.length > 0 && pending.length === 0) {
      message.warning(`「${cleared[0].item_name}」等 ${cleared.length} 项数值已清空：请填回数值再确认，或进任务直接编辑该行`)
      return
    }
    for (const it of pending) {
      try {
        await confirmOne.mutateAsync({ resultId: it.result_id, value: it.draft ?? undefined })
      } catch {
        return // 失败提示已由 mutation 统一弹出；已归入的保持已归入，下次接着确认
      }
      markDone(it.result_id)
    }
    if (cleared.length > 0) {
      message.warning(`已跳过清空数值的 ${cleared.length} 项（进任务后可直接编辑该行）：${cleared.map((it) => it.item_name).join('、')}`)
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
                onChange={(v) => setItems((prev) => prev.map((x) => (x.result_id === it.result_id ? { ...x, draft: v === null ? null : Number(v), edited: true } : x)))}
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
                    if (isCleared(it)) {
                      message.warning(`「${it.item_name}」数值已清空：请填回数值再确认，或进任务直接编辑该行`)
                      return
                    }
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
