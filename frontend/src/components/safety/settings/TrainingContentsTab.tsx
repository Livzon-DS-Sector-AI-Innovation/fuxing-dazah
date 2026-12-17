'use client'

import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Empty, Skeleton, Tag } from 'antd'
import { fetchSafetyTrainingContents } from '@/lib/api/safety'
import type { SafetyTrainingContent } from '@/types/safety'
import { cardStyle } from '../shared'

/** 培训内容清单（设置页页签，只读）：后端预置的受控数据，按级次分组、取每级最新版本；要改内容走新的迁移。 */
export function TrainingContentsTab() {
  const contentsQuery = useQuery({
    queryKey: ['safety', 'training-contents'],
    queryFn: fetchSafetyTrainingContents,
  })

  if (contentsQuery.isPending) {
    return (
      <div style={{ ...cardStyle, padding: 16 }}>
        <Skeleton active paragraph={{ rows: 6 }} />
      </div>
    )
  }
  if (contentsQuery.error) {
    return (
      <Alert
        type="error"
        showIcon
        title="培训内容清单加载失败"
        description={(contentsQuery.error as Error).message}
        action={
          <Button size="small" onClick={() => contentsQuery.refetch()}>
            重试
          </Button>
        }
        style={{ borderRadius: 12 }}
      />
    )
  }

  const contents = contentsQuery.data ?? []
  if (contents.length === 0) {
    return (
      <div style={{ ...cardStyle, padding: 32 }}>
        <Empty description="还没有培训内容清单：清单由迁移预置，请先联系开发导入" />
      </div>
    )
  }

  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fill, minmax(min(360px, 100%), 1fr))',
        gap: 16,
      }}
    >
      {contents.map((content) => (
        <TrainingContentCard key={content.level_code} content={content} />
      ))}
    </div>
  )
}

function TrainingContentCard({ content }: { content: SafetyTrainingContent }) {
  return (
    <Card
      size="small"
      style={{ borderRadius: 12 }}
      title={
        <span>
          {content.level_name}
          <Tag color="purple" style={{ marginLeft: 8 }}>
            应修 {content.required_hours} 学时
          </Tag>
        </span>
      }
      extra={
        content.version ? (
          <Tag color="default">版本 {content.version}</Tag>
        ) : (
          <Tag color="default">未标版本</Tag>
        )
      }
    >
      {content.items.length === 0 ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该级暂无内容条目" />
      ) : (
        <ol style={{ margin: 0, paddingLeft: 20, display: 'flex', flexDirection: 'column', gap: 6 }}>
          {content.items.map((item) => (
            <li key={item.item_no} style={{ fontSize: 13, lineHeight: 1.6, wordBreak: 'break-word' }}>
              {item.text}
            </li>
          ))}
        </ol>
      )}
    </Card>
  )
}
