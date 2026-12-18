'use client'

// 合同扫描件上传弹窗（一份合同一个合并文件）：合同详情抽屉与员工档案里的归档面板、
// 离职合同台账「归档」共用。这里只管选文件和备注，
// 上传动作由调用方传入（不同入口走不同的后端接口）。

import { useState, type ReactNode } from 'react'
import { App, Input, Modal, Upload } from 'antd'
import type { UploadFile } from 'antd'
import { InboxOutlined } from '@ant-design/icons'
import styles from './laborContract.module.css'

/** 合同扫描件的格式与大小上限（与后端 archive_service 一致）；录入表单里的上传槽共用 */
export const ACCEPT = '.jpg,.jpeg,.png,.webp,.pdf'
export const MAX_SIZE_MB = 20
const DEFAULT_NOTE = '归档后文件名按「工号 + 姓名 + 签订次数 + 起止日期」自动生成。'

interface Props {
  open: boolean
  title: string
  /** 这份合同已有扫描件：再传是替换，原来的留作历史归档，必须写原因 */
  replacing?: boolean
  /** 顶部补充说明；首次上传时缺省说明文件名规则 */
  note?: ReactNode
  onCancel: () => void
  /** 点「上传归档」；抛出异常视为失败，弹窗保持打开（提示由调用方负责） */
  onSubmit: (file: File, remark: string) => Promise<void>
}

export default function ContractArchiveUploadModal({ open, title, replacing = false, note, onCancel, onSubmit }: Props) {
  const { message } = App.useApp()
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [remark, setRemark] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const file = fileList[0]?.originFileObj as File | undefined
  const reasonMissing = replacing && !remark.trim()

  const reset = () => {
    setFileList([])
    setRemark('')
  }

  const handleCancel = () => {
    reset()
    onCancel()
  }

  const handleSubmit = async () => {
    if (!file) {
      message.warning('请选择合同扫描件（图片 / PDF）')
      return
    }
    if (reasonMissing) {
      message.warning('替换扫描件请填写原因')
      return
    }
    setSubmitting(true)
    try {
      await onSubmit(file, remark.trim())
      reset()
    } catch {
      // 失败提示由调用方给出；弹窗保持打开，选好的文件不用重选
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title={title}
      okText={replacing ? '替换' : '上传归档'}
      okButtonProps={{ disabled: !file || reasonMissing }}
      confirmLoading={submitting}
      onCancel={handleCancel}
      onOk={() => void handleSubmit()}
      // Esc / 点遮罩关闭时也清掉上次选的文件
      afterOpenChange={(nextOpen) => { if (!nextOpen) reset() }}
      destroyOnHidden
    >
      <p className={styles.modalNote}>
        {note ?? (replacing
          ? '上传后替换当前扫描件，原来的留作历史归档，可以查看，不会被覆盖。'
          : DEFAULT_NOTE)}
      </p>
      <Upload.Dragger
        accept={ACCEPT}
        maxCount={1}
        fileList={fileList}
        beforeUpload={(f) => {
          if (f.size > MAX_SIZE_MB * 1024 * 1024) {
            message.error(`文件超过 ${MAX_SIZE_MB}MB，请压缩后再上传`)
            return Upload.LIST_IGNORE
          }
          return false // 不自动上传，点「上传归档」才提交
        }}
        onChange={({ fileList: next }) => setFileList(next)}
      >
        <p className="ant-upload-drag-icon"><InboxOutlined /></p>
        <p className="ant-upload-text">点击或拖拽合同扫描件到此处</p>
        <p className="ant-upload-hint">逐页扫描合并成一份文件，图片或 PDF，单个不超过 {MAX_SIZE_MB}MB</p>
      </Upload.Dragger>
      <Input
        className="mt-3"
        maxLength={255}
        aria-label={replacing ? '替换原因' : '备注'}
        placeholder={replacing ? '替换原因（必填，如：原扫描件缺页、重签后替换）' : '备注（选填，如：补扫）'}
        value={remark}
        status={reasonMissing ? 'warning' : undefined}
        onChange={(e) => setRemark(e.target.value)}
      />
    </Modal>
  )
}
