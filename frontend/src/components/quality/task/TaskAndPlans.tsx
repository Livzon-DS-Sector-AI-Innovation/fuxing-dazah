'use client'

import { useCallback, useState } from 'react'
import { Tabs } from 'antd'
import TaskFillIn from './TaskFillIn'
import InspectionPlans from '../lab/InspectionPlans'
import type { CreateTaskPreset } from './TaskFillIn'

export default function TaskAndPlans() {
  const [active, setActive] = useState('tasks')
  // 请检计划「建任务」带过来的预填内容；nonce 保证同一计划连点两次也能再次触发
  const [createPreset, setCreatePreset] = useState<(CreateTaskPreset & { nonce: number }) | null>(null)

  // 切到检验任务页签并打开预填好的建任务弹窗（原先写进 URL 的参数没有任何代码消费）
  const onBuildTask = (batch: string, product: string) => {
    setActive('tasks')
    setCreatePreset((prev) => ({ product_name: product, batch_number: batch, nonce: (prev?.nonce ?? 0) + 1 }))
  }
  const clearCreatePreset = useCallback(() => setCreatePreset(null), [])

  return (
    <Tabs
      activeKey={active}
      onChange={setActive}
      items={[
        { key: 'tasks', label: '检验任务', children: <TaskFillIn createPreset={createPreset} onCreatePresetConsumed={clearCreatePreset} /> },
        { key: 'plans', label: '请检计划', children: <InspectionPlans onBuildTask={onBuildTask} /> },
      ]}
    />
  )
}
