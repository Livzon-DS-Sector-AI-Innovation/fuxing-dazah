'use client'

// 上传目录文件：一批文件对应一个部门，写入 SOP 目录（主数据）并挂到岗位上。
// 岗位、适用对象从文件名里识别（「文件目录(部门简称-岗位-对象) -中英文.doc」），不用逐份指定。
// 调用方每打开一次换一个 key，已选的文件和表单内容不会带到下一次。

import { useState } from 'react'
import { App, Checkbox, Form, Modal, Upload } from 'antd'
import type { UploadProps } from 'antd'
import { InboxOutlined } from '@ant-design/icons'
import { importSopDirectory } from '@/actions/hr'
import type { SopImportResult } from '@/types/hr/sopDirectory'
import DepartmentInput from './DepartmentInput'
import styles from './sopDirectory.module.css'

const MAX_FILES = 100
const MAX_BYTES = 20 * 1024 * 1024

interface Props {
  open: boolean
  departments: string[]
  defaultDepartment?: string
  onClose: () => void
  onImported: (department: string, result: SopImportResult) => void
}

interface FormValues {
  department?: string
  mark_superseded: boolean
}

/** 同一份文件重复拖进来只留一条 */
const fileKey = (file: File) => `${file.name}|${file.size}|${file.lastModified}`

export default function ImportCatalogModal({
  open, departments, defaultDepartment, onClose, onImported,
}: Props) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [files, setFiles] = useState<{ uid: string; file: File }[]>([])
  const [importing, setImporting] = useState(false)
  // 部门可以直接输入：输了一个已有部门里没有的名称，提醒一句别是写错了
  const department = (Form.useWatch('department', form) ?? '').trim()
  const unknownDepartment = department !== '' && !departments.includes(department)

  const uploadProps: UploadProps = {
    multiple: true,
    accept: '.doc,.docx',
    beforeUpload: (file) => {
      if (!/\.(doc|docx)$/i.test(file.name)) {
        message.error(`「${file.name}」不是 Word 文档，请移除（只支持 .doc / .docx）`)
        return Upload.LIST_IGNORE
      }
      if (file.size > MAX_BYTES) {
        message.error(`「${file.name}」超过 20MB`)
        return Upload.LIST_IGNORE
      }
      const uid = fileKey(file)
      setFiles((prev) => (prev.some((item) => item.uid === uid)
        ? prev
        : [...prev, { uid, file }]))
      // 只收集文件，提交时随整批一起上传
      return false
    },
    onRemove: (file) => {
      setFiles((prev) => prev.filter((item) => item.uid !== file.uid))
    },
    fileList: files.map((item) => ({ uid: item.uid, name: item.file.name, status: 'done' as const })),
  }

  const handleImport = async () => {
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    if (files.length === 0) {
      message.warning('请先选择要上传的目录文件')
      return
    }
    if (files.length > MAX_FILES) {
      message.warning(`一次最多上传 ${MAX_FILES} 份文件，请分批上传`)
      return
    }
    setImporting(true)
    const res = await importSopDirectory({
      department: (values.department ?? '').trim(),
      files: files.map((item) => item.file),
      markSuperseded: values.mark_superseded,
    })
    setImporting(false)
    if (!res.ok) {
      message.error(res.error)
      return
    }
    onImported((values.department ?? '').trim(), res.data)
  }

  return (
    <Modal
      open={open}
      title="上传目录文件"
      width={680}
      okText={`导入${files.length > 0 ? `（${files.length} 份）` : ''}`}
      cancelText="取消"
      okButtonProps={{ loading: importing }}
      onOk={() => { void handleImport() }}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form<FormValues>
        form={form}
        layout="vertical"
        initialValues={{ department: defaultDepartment, mark_superseded: true }}
        requiredMark={false}
      >
        <Form.Item
          name="department"
          label="这批文件所属的部门"
          validateStatus={unknownDepartment ? 'warning' : undefined}
          extra={unknownDepartment
            ? `「${department}」不在已有部门里，导入后文件和岗位会归到这个新名称下。请确认名称没有写错；确实是一个新部门的话可以直接用。`
            : '从已有部门里选；列表里没有的可以直接输入。目录文件里写的部门简称只用来识别岗位，文件归到这里的部门下。'}
          rules={[{ required: true, whitespace: true, message: '请选择或输入部门' }]}
        >
          <DepartmentInput options={departments} />
        </Form.Item>

        <Form.Item
          label="目录文件"
          required
          extra={`支持 QA 下发的 GMP 文件目录（.doc / .docx），一次最多 ${MAX_FILES} 份、单份不超过 20MB。`}
        >
          <Upload.Dragger {...uploadProps}>
            <p className="ant-upload-drag-icon"><InboxOutlined /></p>
            <p className="ant-upload-text">点击或把文件拖到这里</p>
            <p className="ant-upload-hint">可以一次选整个部门的全部文件</p>
          </Upload.Dragger>
        </Form.Item>

        <Form.Item name="mark_superseded" valuePropName="checked">
          <Checkbox>重新上传比对</Checkbox>
        </Form.Item>
        <p className={styles.hint}>
          勾选后，同一岗位同一适用对象的目录重新上传时，旧版有、新版没有的文件按过时处理：从岗位上移除并进
          「过时文件库」；别的岗位还在用的只从这个岗位移除。只是补充上传、不是整套替换时，可以取消勾选。
          <br />
          文件名按 <code>文件目录(部门简称-岗位-对象) -中英文.doc</code> 命名：岗位、适用对象从文件名里识别，
          「中英文」之后的后缀（A线 / REC）算作同一对象的另一份目录。
        </p>
      </Form>
    </Modal>
  )
}
