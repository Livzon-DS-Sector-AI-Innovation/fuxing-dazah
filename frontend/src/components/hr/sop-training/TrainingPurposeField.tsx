'use client'

// 「生成材料」弹窗里的培训目的（12-17 用户）：一级（SOP 登记表 / 厂级一级）手动输入，
// 二级（SOP 二级表条目 / 厂级各部门转训）只读复用一级的，不单独输入。
// 写入问答实操记录表、培训效果评估表（12-25 口径：这两类模板原本就有该项目的才写；
// 培训通知书、签到表的模板本身没有培训目的，不写）。
// 父组件弹窗换 key 重新挂载的约定下，打开即初始状态，不用 effect 复位。

import { useState } from 'react'
import { App, Button, Input, Tag, Typography } from 'antd'

const { Text } = Typography

interface TrainingPurposeFieldProps {
  /** 当前培训目的（一级=自己的值；二级=跟随的一级值） */
  value: string | null
  /** 可编辑（SOP 登记表 / 厂级一级）；二级传 false */
  editable?: boolean
  /** 二级只读时的跟随文案，如「跟随登记表」/「跟随厂级一级」 */
  followLabel?: string
  /** 保存（一级编辑用） */
  onSave?: (purpose: string | null) => Promise<void>
  saving?: boolean
}

export default function TrainingPurposeField({
  value, editable = true, followLabel, onSave, saving = false,
}: TrainingPurposeFieldProps) {
  const { message } = App.useApp()
  const [draft, setDraft] = useState(value ?? '')
  const dirty = (draft.trim() || null) !== (value ?? null)

  const handleSave = async () => {
    if (!onSave) return
    try {
      await onSave(draft.trim() || null)
      message.success('培训目的已保存')
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '培训目的保存失败')
    }
  }

  return (
    <div className="rounded-lg border p-3 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Text strong>培训目的</Text>
        {!editable && followLabel && <Tag>{followLabel}</Tag>}
        <Text type="secondary" className="text-xs">
          写入问答实操记录表、效果评估表{editable ? '' : '（由一级填写）'}
        </Text>
      </div>
      {editable ? (
        <>
          <Input.TextArea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={2}
            maxLength={2000}
            placeholder="本场培训的目的，如：使相关人员掌握 SOP.06.4701 修订内容"
          />
          <Button size="small" type="primary" disabled={!dirty} loading={saving} onClick={() => { void handleSave() }}>
            保存培训目的
          </Button>
        </>
      ) : (
        <div className="text-sm">
          <Text type="secondary">{value?.trim() ? value : '一级还没有填培训目的'}</Text>
        </div>
      )}
    </div>
  )
}
