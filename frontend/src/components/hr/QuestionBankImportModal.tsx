'use client'

// 「完善题库信息」弹窗：上传题库文档解析完（不入库）后弹出，由上传者完善这份题库的基础信息，确认后才入库。
// 主题必填（从厂级 / 年度培训计划的培训内容里选，或手输）、SOP号选填；下方是解析出的题目预览。
// 由父组件在有待入库文件时才挂载（换 key 重新打开），打开即初始状态，不用 effect 复位。

import { useEffect, useState } from 'react'
import { Alert, App, Form, Input, Modal, Space, Table, Tag, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { importQuestionBankDocx, parseQuestionBankDocx } from '@/lib/api/hr'
import type { QuestionBankParsePreview, QuestionBankTopicValue } from '@/types/hr'
import QuestionBankTopicSelect from './QuestionBankTopicSelect'

/** 入库接口的返回：主题 / SOP号 / 关联的计划明细、题数 */
export interface QuestionBankImportResult {
  subject: string
  file_no: string | null
  plan_item_id: string | null
  total: number
  imported: number
  skipped: number
}

type PreviewQuestion = QuestionBankParsePreview['questions'][number] & { key: string }

interface QuestionBankImportModalProps {
  open: boolean
  /** 要入库的题库文档（.docx） */
  file: File
  onClose: () => void
  /** 入库成功后回传结果（父组件据此刷新列表） */
  onImported: (result: QuestionBankImportResult) => void
}

export default function QuestionBankImportModal({ open, file, onClose, onImported }: QuestionBankImportModalProps) {
  const { message } = App.useApp()
  const [form] = Form.useForm<{ topic: QuestionBankTopicValue; file_no?: string }>()
  const [preview, setPreview] = useState<QuestionBankParsePreview | null>(null)
  const [parseError, setParseError] = useState('')
  const [parsing, setParsing] = useState(true)
  const [importing, setImporting] = useState(false)

  // 打开即解析（不入库）：解析出题目后，用文档里认到的主题 / 文件编号预填基础信息
  useEffect(() => {
    let cancelled = false
    parseQuestionBankDocx(file)
      .then((data) => {
        if (cancelled) return
        setPreview(data)
        form.setFieldsValue({
          topic: data.subject
            ? { plan_item_id: null, subject: data.subject, file_no: null, sop_record_id: null }
            : { plan_item_id: null, subject: '', file_no: null, sop_record_id: null },
          file_no: data.file_no || '',
        })
      })
      .catch((err: unknown) => {
        if (!cancelled) setParseError(err instanceof Error ? err.message : '解析题库文档失败')
      })
      .finally(() => {
        if (!cancelled) setParsing(false)
      })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleImport = async () => {
    let values: { topic: QuestionBankTopicValue; file_no?: string }
    try {
      values = await form.validateFields()
    } catch {
      return // 校验没过：表单里已经标红
    }
    const topic = values.topic
    setImporting(true)
    try {
      const fd = new FormData()
      fd.append('file', file)
      fd.append('subject', topic.subject.trim())
      // SOP号：主题从登记表记录选时用它带的编号；否则用表单里填的（选填，不填保留文档里各题自带的编号）
      fd.append('file_no', (topic.file_no || values.file_no || '').trim())
      if (topic.plan_item_id) fd.append('plan_item_id', topic.plan_item_id)
      // 主题从登记表记录选时，整份题库严格绑定那条登记记录
      if (topic.sop_record_id) fd.append('sop_record_id', topic.sop_record_id)
      const res = await importQuestionBankDocx(fd)
      const data = (res.data ?? {}) as Partial<QuestionBankImportResult>
      message.success(res.message || '导入成功')
      onImported({
        subject: data.subject ?? topic.subject,
        file_no: data.file_no ?? null,
        plan_item_id: data.plan_item_id ?? null,
        total: data.total ?? preview?.total ?? 0,
        imported: data.imported ?? 0,
        skipped: data.skipped ?? 0,
      })
      onClose()
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '导入失败')
    } finally {
      setImporting(false)
    }
  }

  const { Text } = Typography
  const columns: ColumnsType<PreviewQuestion> = [
    { title: '序号', width: 48, align: 'center', render: (_v, _row, index) => index + 1 },
    { title: 'SOP号 / 文件编号', dataIndex: 'file_no', width: 150, ellipsis: true, render: (v: string | null | undefined) => v || '—' },
    { title: '考题', dataIndex: 'question' },
    { title: '答案', dataIndex: 'answer', width: 220, ellipsis: true, render: (v: string | null | undefined) => v || '—' },
    // 分值列已删（题库不再存分值，赋分在选题时做——review 22）：预览不再显示「分」，
    // 免得用户以为填了的分值会保存
  ]

  return (
    <Modal
      title="完善题库信息"
      open={open}
      onCancel={onClose}
      width={860}
      mask={{ closable: false }}
      destroyOnHidden
      okText={preview ? `确认入库（${preview.total} 题）` : '确认入库'}
      okButtonProps={{ disabled: !preview || parsing, loading: importing }}
      onOk={() => { void handleImport() }}
      cancelText="取消"
    >
      {parseError ? (
        <Alert
          type="error"
          showIcon
          title="这份文档没有解析出题目"
          description={`${file.name}：${parseError}`}
        />
      ) : (
        <div className="space-y-4">
          <Space wrap>
            <Text strong>{file.name}</Text>
            {parsing ? (
              <Text type="secondary">正在解析…</Text>
            ) : preview ? (
              <>
                <Tag color="blue">解析出 {preview.total} 题</Tag>
                <Text type="secondary" className="text-xs">
                  确认后整份题库共用下面的主题和 SOP号；同一编号 + 同题干已在题库里的不重复入库
                </Text>
              </>
            ) : null}
          </Space>
          <Form form={form} layout="vertical">
            <Form.Item
              name="topic"
              label="主题"
              required
              extra="从厂级培训计划 / 年度培训计划的培训内容里选，确认后这份题库就关联那条计划，培训时（一级、二级）自动带出；SOP培训从培训文件登记表里选记录，题目严格绑定那条登记；计划里没有的主题直接输入，不关联计划"
              rules={[{
                validator: (_rule, value: QuestionBankTopicValue | undefined) =>
                  value?.subject?.trim() ? Promise.resolve() : Promise.reject(new Error('请选择题库主题')),
              }]}
            >
              <QuestionBankTopicSelect placeholder="输入关键词查找计划的培训内容，或直接输入主题" />
            </Form.Item>
            <Form.Item
              name="file_no"
              label="SOP号（选填）"
              extra="填了写进这份题库的每一道题；不填则保留文档里各题自带的文件编号"
            >
              {/* 上限 64：库里 file_no 列就是 64 位 */}
              <Input placeholder="如：SOP.13.2111.010" maxLength={64} allowClear />
            </Form.Item>
          </Form>
          <div>
            <Text type="secondary">题目预览</Text>
            <Table
              rowKey="key"
              size="small"
              loading={parsing}
              // 预览行是静态列表：按下标给一份带 key 的数据（antd 6 的 rowKey 不再保证拿到 index）
              dataSource={(preview?.questions ?? []).map((question, index) => ({ ...question, key: `preview-${index}` }))}
              columns={columns}
              pagination={false}
              scroll={{ y: 260 }}
              locale={{ emptyText: parsing ? '正在解析…' : '没有解析出题目' }}
            />
          </div>
        </div>
      )}
    </Modal>
  )
}
