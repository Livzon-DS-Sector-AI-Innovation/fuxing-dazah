'use client'

import { useRef, useState } from 'react'
import { Alert, Button, Empty, Grid, Modal, Progress, Spin, Upload } from 'antd'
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
  const uploadSeqRef = useRef(0)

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
    if (uploadPercent !== null) return // 上传进行中：忽略再次选择（不覆盖前一个请求）
    setUploadError(null)
    setUploadPercent(0)
    const seq = uploadSeqRef.current
    const { promise, xhr } = uploadLearnMedia(file, (percent, speedText) => {
      setUploadPercent(percent)
      setUploadSpeed(speedText)
    })
    xhrRef.current = xhr
    try {
      const media = await promise
      // 轮询到终态（就绪/未转码/失败）再刷新列表，避免挂上处理中的媒体；
      // 关闭弹窗或再次上传会使 seq 失效，轮询就此取消（不再空转）
      for (let attempt = 0; attempt < 600; attempt += 1) {
        if (uploadSeqRef.current !== seq) return
        const latest = await fetchLearnMedia(media.id)
        if (MEDIA_TERMINAL_STATUSES.has(latest.status)) break
        await new Promise((resolve) => setTimeout(resolve, 1000))
      }
      if (uploadSeqRef.current !== seq) return
      setUploadPercent(null)
      await queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'medias', lessonType] })
    } catch (error) {
      if (uploadSeqRef.current !== seq) return
      setUploadError((error as Error).message)
      setUploadPercent(null)
    }
  }

  function closePicker() {
    uploadSeqRef.current += 1 // 放弃进行中的上传轮询
    xhrRef.current?.abort()
    onClose()
  }

  return (
    <Modal
      title={lessonType === 'video' ? '选择视频' : '选择教材'}
      open={open}
      onCancel={closePicker}
      footer={null}
      width={isMobile ? 'calc(100% - 16px)' : 640}
      styles={{ body: { maxHeight: '60vh', overflowY: 'auto' } }}
    >
      <Upload
        accept={lessonType === 'video' ? '.mp4,.mov' : '.pdf,.jpg,.jpeg,.png'}
        showUploadList={false}
        disabled={uploadPercent !== null}
        beforeUpload={(file) => {
          void handleUpload(file)
          return false // 不走 antd 默认上传：我们自己带进度的 XHR
        }}
      >
        <Button icon={<UploadOutlined />} style={{ height: 40 }} disabled={uploadPercent !== null}>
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
        {((listQuery.data?.items ?? []) as LearnMedia[]).map((media) => (
          <div
            key={media.id}
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: 12,
              padding: '10px 4px',
              borderBottom: '1px solid #f0eeec',
            }}
          >
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 500, wordBreak: 'break-all' }}>{media.original_filename}</div>
              <div style={{ display: 'inline-flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 2 }}>
                <LearnMediaStatusTag status={media.status as LearnMediaStatus} />
                <span style={{ color: '#5d5b54', fontSize: 13 }}>{formatBytes(media.size_bytes)}</span>
                {media.duration_seconds != null && (
                  <span style={{ color: '#5d5b54', fontSize: 13 }}>{formatLearnDuration(media.duration_seconds)}</span>
                )}
                {media.status === 'failed' && media.last_error && (
                  <span style={{ color: '#e03131', fontSize: 13 }}>{media.last_error}</span>
                )}
              </div>
            </div>
            <Button
              type="link"
              size="small"
              disabled={!MEDIA_TERMINAL_STATUSES.has(media.status)}
              onClick={() => {
                onSelect(media)
                onClose()
              }}
            >
              选择
            </Button>
          </div>
        ))}
      </div>
    </Modal>
  )
}
