'use client'

import { Alert } from 'antd'
import { cardStyle } from '../shared'
import { DispatchNowButton, FollowupNowButton, ScanArchivesButton } from './ManualOperationButton'

/** 手动操作（设置页页签）：三个按钮各自说明做什么、点之前要注意什么，
 * 二次确认后调用，返回的统计原样展示；页签本身只在有 safety:archive:manage 权限时显示。 */
export function ManualOpsTab() {
  return (
    <div>
      <Alert
        type="info"
        showIcon
        title="这些都是平时由定时任务自动跑的动作；手动触发主要用于排查和补跑。每个动作同一时刻只允许跑一轮，上一轮没结束时会提示稍后再试。"
        style={{ marginBottom: 16, borderRadius: 12 }}
      />
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(min(360px, 100%), 1fr))',
          gap: 16,
        }}
      >
        <div style={{ ...cardStyle, background: '#ffffff', padding: 16 }}>
          <ScanArchivesButton />
        </div>
        <div style={{ ...cardStyle, background: '#ffffff', padding: 16 }}>
          <DispatchNowButton />
        </div>
        <div style={{ ...cardStyle, background: '#ffffff', padding: 16 }}>
          <FollowupNowButton />
        </div>
      </div>
    </div>
  )
}
