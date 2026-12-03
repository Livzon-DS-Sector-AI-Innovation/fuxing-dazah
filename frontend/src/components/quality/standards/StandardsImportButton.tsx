'use client'

import { App, Button, Upload } from 'antd'
import { UploadOutlined } from '@ant-design/icons'
import { useHasPermission, useQualityMutation } from '@/hooks/quality'
import { importStandardDocPreview } from '@/actions/quality'
import type { StandardImportDraft } from '@/types/quality'

interface StandardsImportButtonProps {
  /** 解析出导入草稿后回调，由页面打开确认弹窗 */
  onDraft: (draft: StandardImportDraft) => void
}

/** 「导入标准文档」：上传 Word 文件，先解析出草稿给用户核对（确认导入在 ImportConfirmModal 里）。 */
export function StandardsImportButton({ onDraft }: StandardsImportButtonProps) {
  const { message } = App.useApp()
  const canManage = useHasPermission('quality:standard:manage')
  const preview = useQualityMutation(
    (file: File) => {
      const fd = new FormData()
      fd.append('file', file)
      return importStandardDocPreview(fd)
    },
    { successMessage: false },
  )

  if (!canManage) return null
  return (
    <Upload accept=".doc,.docx" showUploadList={false} beforeUpload={(file) => {
      preview.mutate(file, {
        onSuccess: (res) => {
          message.info(res.message || '解析完成，请核对')
          onDraft(res.data)
        },
      })
      return false
    }}>
      <Button type="primary" size="large" icon={<UploadOutlined />} loading={preview.isPending}>导入标准文档</Button>
    </Upload>
  )
}
