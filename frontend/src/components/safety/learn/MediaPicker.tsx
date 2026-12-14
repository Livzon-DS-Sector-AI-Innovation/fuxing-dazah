'use client'

import { useRef, useState } from 'react'
import { Alert, Button, Empty, Grid, List, Modal, Progress, Spin, Upload } from 'antd'
import { UploadOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchLearnMedia, fetchLearnMedias, uploadLearnMedia } from '@/lib/api/safety-learn'
import type { LearnMedia, LearnMediaStatus } from '@/types/safety'
import { MEDIA_TERMINAL_STATUSES, formatBytes, formatLearnDuration, LearnMediaStatusTag } from './shared'

const { useBreakpoint } = Grid

interface Props {
  /** 选视频还是教材 */
  lessonType: 'video' | 'doc'
  open: boolean
  onClose: () => void
  onSelect: (media: LearnMedia) => void
}

/**
 * 媒体选择器：列出已上传的媒体（按类型筛选），也可就地新上传。
 * 上传带进度与速度；上传完轮询到终态再进列表（处理中不能挂上已发布课程）。
 */
export function MediaPicker({ lessonType, open, onClose, onSelect }: Props) {
  const queryClient = useQueryClient()
  const screens = useBreakpoint()
  const isMobile = !screens.md
  const [uploadPercent, setUploadPercent] = useState<number | null>(null)
  const [uploadSpeed, setUploadSpeed] = useState('')
  const [uploadError, setUploadError] = useState<string | null>(null)
  const xhrRef = useRef<XMLHttpRequest | null>(null)

  const listQuery = useQuery({
    queryKey: ['safety', 'learn', 'medias', lessonType],
    queryFn: () => fetchLearnMedias({ media_type: lessonType, page_size: 50 }),
    enabled: open,
    refetchInterval: (queryInstance) => {
      const rows = (queryInstance.state.data?.items ?? []) as LearnMedia[]
      const busy = rows.some((media) => !MEDIA_TERMINAL_STATUSES.has(media.status))
      return busy ? 2000 : false
    },
  })

  async function handleUpload(file: File): Promise<void> {
    setUploadError(null)
    setUploadPercent(0)
    const { promise, xhr } = uploadLearnMedia(file, (percent, speedText) => {
      setUploadPercent(percent)
      setUploadSpeed(speedText)
    })
    xhrRef.current = xhr
    try {
      const media = await promise
      // 轮询到终态（就绪/未转码/失败）再刷新列表，避免挂上处理中的媒体
      for (let attempt = 0; attempt < 600; attempt += 1) {
        const latest = await fetchLearnMedia(media.id)
        if (MEDIA_TERMINAL_STATUSES.has(latest.status)) break
        await new Promise((resolve) => setTimeout(resolve, 1000))
      }
      setUploadPercent(null)
      await queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'medias', lessonType] })
    } catch (error) {
      setUploadError((error as Error).message)
      setUploadPercent(null)
    }
  }

  return (
    <Modal
      title={lessonType === 'video' ? '选择视频' : '选择教材'}
      open={open}
      onCancel={() => {
        xhrRef.current?.abort()
        onClose()
      }}
      footer={null}
      width={isMobile ? 'calc(100% - 16px)' : 640}
      styles={{ body: { maxHeight: '60vh', overflowY: 'auto' } }}
    >
      <Upload
        accept={lessonType === 'video' ? '.mp4,.mov' : '.pdf,.jpg,.jpeg,.png'}
        showUploadList={false}
        beforeUpload={(file) => {
          void handleUpload(file)
          return false // 不走 antd 默认上传：我们自己带进度的 XHR
        }}
      >
        <Button icon={<UploadOutlined />} style={{ height: 40 }}>
          上传新文件
        </Button>
      </Upload>
      {uploadPercent !== null && (
        <div style={{ marginTop: 8 }}>
          <Progress percent={uploadPercent} size="small" />
          <span style={{ color: '#787671', fontSize: 12 }}>{uploadSpeed}</span>
        </div>
      )}
      {uploadError && (
        <Alert type="error" showIcon title={uploadError} style={{ marginTop: 8 }} />
      )}

      <div style={{ marginTop: 16 }}>
        {listQuery.isLoading && <Spin />}
        {listQuery.isError && (
          <Alert type="error" showIcon title={`媒体列表加载失败：${(listQuery.error as Error).message}`} />
        )}
        {!listQuery.isLoading && (listQuery.data?.items ?? []).length === 0 && (
          <Empty description="还没有可用的媒体，先上传一个" />
        )}
        <List
          dataSource={(listQuery.data?.items ?? []) as LearnMedia[]}
          renderItem={(media) => (
            <List.Item
              style={{ padding: '10px 4px' }}
              actions={[
                <Button
                  key="select"
                  type="link"
                  size="small"
                  disabled={!MEDIA_TERMINAL_STATUSES.has(media.status)}
                  onClick={() => {
                    onSelect(media)
                    onClose()
                  }}
                >
                  选择
                </Button>,
              ]}
            >
              <List.Item.Meta
                title={media.original_filename}
                description={
                  <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
                    <LearnMediaStatusTag status={media.status as LearnMediaStatus} />
                    <span>{formatBytes(media.size_bytes)}</span>
                    {media.duration_seconds != null && <span>{formatLearnDuration(media.duration_seconds)}</span>}
                    {media.status === 'failed' && media.last_error && (
                      <span style={{ color: '#e03131' }}>{media.last_error}</span>
                    )}
                  </span>
                }
              />
            </List.Item>
          )}
        />
      </div>
    </Modal>
  )
}
