'use client'

// 员工档案「转正资料」页签：这位员工的转正相关文件（申请表、评估表、审批单等扫描件）。
// 转正申请与审批都在飞书里办，平台只做归档——存量员工默认为空，HR 可上传、删除，
// 能访问该员工的人可查看、下载。上传 / 删除入口按后端下发的 can_manage 显隐（仅 HR），
// 这里只控制入口显隐，把关在后端端点。

import { useEffect, useState } from 'react'
import { App, Button, Empty, Input, Modal, Table, Upload } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { UploadFile } from 'antd'
import { DeleteOutlined, DownloadOutlined, EyeOutlined, InboxOutlined, UploadOutlined } from '@ant-design/icons'
import { deleteRegularizationFile, fetchRegularizationFileContent, fetchRegularizationFiles, uploadRegularizationFile } from '@/lib/api/hr'
import { downloadBlob, formatDateTime, formatSize } from '@/lib/hr'
import type { RegularizationFile, RegularizationFilesView } from '@/types/hr'
import { confirmAsync } from '../shared/confirmAsync'
import RegularizationFilePreview from './RegularizationFilePreview'
import tableStyles from '../lifecycleTable.module.css'
import styles from './employee.module.css'

const ACCEPT = '.jpg,.jpeg,.png,.webp,.pdf'
const MAX_SIZE_MB = 20

interface PreviewTarget {
  fileId: string
  fileName: string
  contentType: string
}

export default function RegularizationFilesPanel({ employeeId }: { employeeId: string }) {
  const { message, modal } = App.useApp()
  const [view, setView] = useState<RegularizationFilesView | null>(null)
  const [loading, setLoading] = useState(true)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [preview, setPreview] = useState<PreviewTarget | null>(null)

  // 首次加载：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const next = await fetchRegularizationFiles(employeeId)
        if (!cancelled) setView(next)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载转正资料失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [employeeId])

  const handleDownload = async (file: RegularizationFile) => {
    try {
      downloadBlob(await fetchRegularizationFileContent(employeeId, file.id, true), file.file_name)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '下载失败')
    }
  }

  const handleDelete = (file: RegularizationFile) => {
    confirmAsync(modal, {
      title: `删除「${file.file_name}」？`,
      content: '删除后员工档案里不再显示这份资料，无法在页面恢复。',
      okText: '删除',
      okButtonProps: { danger: true },
      // 删除不可恢复：焦点落在「取消」上，回车不会直接删
      autoFocusButton: 'cancel',
      onOk: async () => {
        try {
          setView(await deleteRegularizationFile(employeeId, file.id))
          message.success('已删除')
        } catch (e) {
          message.error(e instanceof Error ? e.message : '删除失败')
        }
      },
    })
  }

  const canManage = view?.can_manage ?? false

  // 「文件」不设宽度、随容器伸缩：文件名最长；其余是定宽的短字段
  const columns: ColumnsType<RegularizationFile> = [
    {
      title: '文件',
      key: 'file',
      render: (_, file) => (
        <div className={styles.fileCell}>
          <span className={styles.fileName} title={file.file_name}>{file.file_name}</span>
          <span className={styles.fileSize}>{formatSize(file.size)}</span>
        </div>
      ),
    },
    {
      title: '备注', dataIndex: 'remark', width: 220, ellipsis: true,
      render: (value: string | null) => value || '—',
    },
    {
      title: '上传人', dataIndex: 'uploaded_by_name', width: 100,
      render: (value: string | null) => value || '—',
    },
    {
      title: '上传时间', dataIndex: 'uploaded_at', width: 150,
      // 后端返回的是带 +00:00 的 UTC 时间串：必须按本地时区格式化，不能直接截取
      render: (value: string | null) => (value ? formatDateTime(value) : '—'),
    },
    {
      title: '操作', key: 'actions', width: canManage ? 196 : 136,
      render: (_, file) => (
        <span className={styles.rowActions}>
          <Button
            size="small" type="link" icon={<EyeOutlined />}
            onClick={() => setPreview({ fileId: file.id, fileName: file.file_name, contentType: file.content_type })}
          >
            查看
          </Button>
          <Button size="small" type="link" icon={<DownloadOutlined />} onClick={() => void handleDownload(file)}>
            下载
          </Button>
          {canManage && (
            <Button size="small" type="link" danger icon={<DeleteOutlined />} onClick={() => handleDelete(file)}>
              删除
            </Button>
          )}
        </span>
      ),
    },
  ]

  return (
    <div>
      <div className={styles.regToolbar}>
        <p className={styles.regHint}>
          转正申请表、评估表、审批单等文件的扫描件归档在这里；转正申请与审批在飞书里办理。
        </p>
        {canManage && (
          <Button icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>
            上传资料
          </Button>
        )}
      </div>

      <Table<RegularizationFile>
        rowKey="id"
        className={tableStyles.tableLg}
        size="small"
        loading={loading}
        pagination={false}
        columns={columns}
        dataSource={view?.files ?? []}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无转正资料" className="py-6" /> }}
      />

      <UploadModal
        open={uploadOpen}
        employeeId={employeeId}
        onCancel={() => setUploadOpen(false)}
        onUploaded={(next) => {
          setView(next)
          setUploadOpen(false)
          message.success('已上传')
        }}
      />

      {preview && (
        <RegularizationFilePreview
          key={preview.fileId}
          employeeId={employeeId}
          fileId={preview.fileId}
          fileName={preview.fileName}
          contentType={preview.contentType}
          onClose={() => setPreview(null)}
        />
      )}
    </div>
  )
}

interface UploadModalProps {
  open: boolean
  employeeId: string
  onCancel: () => void
  /** 上传成功：带回整份最新视图，调用方负责关弹窗与提示 */
  onUploaded: (next: RegularizationFilesView) => void
}

/** 上传弹窗：只管选文件和备注，点「上传」才提交；失败时保持打开，选好的文件不用重选。 */
function UploadModal({ open, employeeId, onCancel, onUploaded }: UploadModalProps) {
  const { message } = App.useApp()
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [remark, setRemark] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const file = fileList[0]?.originFileObj as File | undefined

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
      message.warning('请选择要上传的文件（图片 / PDF）')
      return
    }
    setSubmitting(true)
    try {
      onUploaded(await uploadRegularizationFile(employeeId, file, remark.trim()))
      reset()
    } catch (e) {
      // 直连请求失败只抛错：这里不提示的话弹窗像「点了没反应」，用户会反复重传
      message.error(e instanceof Error ? e.message : '上传失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title="上传转正资料"
      okText="上传"
      okButtonProps={{ disabled: !file }}
      confirmLoading={submitting}
      onCancel={handleCancel}
      onOk={() => void handleSubmit()}
      // Esc / 点遮罩关闭时也清掉上次选的文件
      afterOpenChange={(nextOpen) => { if (!nextOpen) reset() }}
      destroyOnHidden
    >
      <Upload.Dragger
        accept={ACCEPT}
        maxCount={1}
        fileList={fileList}
        beforeUpload={(picked) => {
          if (picked.size > MAX_SIZE_MB * 1024 * 1024) {
            message.error(`文件超过 ${MAX_SIZE_MB}MB，请压缩后再上传`)
            return Upload.LIST_IGNORE
          }
          return false // 不自动上传，点「上传」才提交
        }}
        onChange={({ fileList: next }) => setFileList(next)}
      >
        <p className="ant-upload-drag-icon"><InboxOutlined /></p>
        <p className="ant-upload-text">点击或拖拽文件到此处</p>
        <p className="ant-upload-hint">图片或 PDF，单个不超过 {MAX_SIZE_MB}MB</p>
      </Upload.Dragger>
      <div className="mt-3">
        <Input
          maxLength={512}
          aria-label="备注"
          placeholder="备注（选填，如：转正申请表、部门评估意见）"
          value={remark}
          onChange={(e) => setRemark(e.target.value)}
        />
      </div>
    </Modal>
  )
}
