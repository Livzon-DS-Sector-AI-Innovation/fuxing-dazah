'use client'

import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import {
  App,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Space,
  Table,
  Tag,
  Tooltip,
  Upload,
} from 'antd'
import {
  PlusOutlined,
  DeleteOutlined,
  SearchOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { fetchQuestionBank, addQuestionBankItems, deleteQuestionBankItem } from '@/actions/hr'
import { QuestionBankItem, QuestionBankTopicValue } from '@/types/hr'
import PageHeader from './PageHeader'
import QuestionBankImportModal from './QuestionBankImportModal'
import QuestionBankTopicSelect from './QuestionBankTopicSelect'
import { PageGuideButton } from './shared/PageGuideButton'

/** 主题必填的校验：选了计划主题或手输了文字都算（下拉清空后是空值，不是 undefined） */
const topicRequired = {
  validator: (_rule: unknown, value: QuestionBankTopicValue | undefined | null) =>
    value?.subject?.trim() ? Promise.resolve() : Promise.reject(new Error('请选择题库主题')),
}

/** 后端 / 请求抛出的错误里的中文文案（没有就退回默认提示） */
const errorText = (err: unknown, fallback: string) => (err instanceof Error && err.message ? err.message : fallback)

export default function QuestionBankClient() {
  const { message } = App.useApp()

  const [items, setItems] = useState<QuestionBankItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)
  const [fileNo, setFileNo] = useState('')
  const [keyword, setKeyword] = useState('')
  // 输入草稿与已提交查询分离：只有点「搜索」/回车才发请求（此前每敲一键发一次）
  const [fileNoQuery, setFileNoQuery] = useState('')
  const [keywordQuery, setKeywordQuery] = useState('')
  // 主题精确筛选：点行里的主题（或导入 / 手工添加成功后）带上，列出同一主题下的整份题库
  const [subjectQuery, setSubjectQuery] = useState('')
  // 手动重查的序号：筛选条件都没变、但要刷新列表时（入库 / 导入成功后主题本来就对得上）用它触发 effect
  const [reloadSeq, bumpReload] = useReducer((n: number) => n + 1, 0)

  // 上传题库文档：选完文件先进「完善题库信息」弹窗（解析预览 → 填主题 / SOP号 → 确认入库）
  const [pendingFile, setPendingFile] = useState<{ file: File; seq: number } | null>(null)

  const [addOpen, setAddOpen] = useState(false)
  const [adding, setAdding] = useState(false)
  const [addForm] = Form.useForm<{ topic: QuestionBankTopicValue; file_no?: string; question: string; answer?: string }>()

  // 请求序号：连续检索时旧关键词的慢响应晚归要丢弃，别盖到新结果上
  const loadSeqRef = useRef(0)
  const loadBank = useCallback(async (p = 1) => {
    const seq = ++loadSeqRef.current
    setLoading(true)
    try {
      const res = await fetchQuestionBank({ file_no: fileNoQuery, keyword: keywordQuery, subject: subjectQuery, page: p, page_size: 50 })
      if (seq !== loadSeqRef.current) return
      setItems(res.data || [])
      setTotal(res.meta?.total || 0)
      setPage(p)
    } catch (err: unknown) {
      if (seq === loadSeqRef.current) message.error(errorText(err, '检索失败'))
    } finally {
      if (seq === loadSeqRef.current) setLoading(false)
    }
  }, [fileNoQuery, keywordQuery, subjectQuery, message])

  useEffect(() => { loadBank(1) }, [loadBank, reloadSeq])

  const commitSearch = () => {
    setFileNoQuery(fileNo)
    setKeywordQuery(keyword)
  }

  // 只按主题看（点行里的主题，或入库 / 导入成功后切到这道题的主题）：把关键词 / 编号查询一并清掉——
  // 只换主题的话旧关键词还在生效，刚入库的题可能一条都不显示
  const filterBySubject = (subject: string) => {
    setKeyword('')
    setFileNo('')
    setKeywordQuery('')
    setFileNoQuery('')
    setSubjectQuery(subject)
    bumpReload() // 主题本来就是这个时 effect 不会重查，手动刷一遍
  }

  const handleAdd = async () => {
    let values: { topic: QuestionBankTopicValue; file_no?: string; question: string; answer?: string }
    try {
      values = await addForm.validateFields()
    } catch {
      return // 校验没过：表单里已经标红
    }
    const topic = values.topic
    setAdding(true)
    try {
      // 结构化返回：失败原因（关联的计划已删 / 不在可见范围内等）拿得到，生产构建下也不会被脱敏
      const res = await addQuestionBankItems([{
        question: values.question,
        answer: values.answer,
        file_no: (topic.file_no || values.file_no || '').trim() || undefined,
        subject: topic.subject.trim(),
      }], '手工录入', topic.plan_item_id, topic.sop_record_id)
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(res.data.message || '已入库')
      setAddOpen(false)
      addForm.resetFields()
      // 新加的题在刚选的主题下：列表跳到那个主题（关键词 / 编号查询一并清掉，免得把刚入库的题筛掉）
      filterBySubject(topic.subject.trim())
    } finally { setAdding(false) }
  }

  return (
    <div className="space-y-4">
      <PageHeader title="题库" description="上传题库文档后完善归属板块（年度计划 / 厂级计划 / SOP培训）和主题；培训时自动带出关联的题库" actions={
        <Space>
          <Upload accept=".docx" showUploadList={false}
            beforeUpload={(file) => {
              // 先解析预览，上传者在弹窗里完善主题 / SOP号 后才入库
              setPendingFile({ file: file as File, seq: Date.now() })
              return false
            }}
          >
            <Button icon={<UploadOutlined />}>导入题库文档</Button>
          </Upload>
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setAddOpen(true)}>手工添加</Button>
          <PageGuideButton />
        </Space>
      } />

      <Card>
        <Space wrap className="mb-3">
          <Input placeholder="SOP号 / 文件编号" value={fileNo} onChange={e => setFileNo(e.target.value)}
            onPressEnter={commitSearch}
            style={{ width: 180 }} allowClear />
          <Input placeholder="题干/主题关键词" value={keyword} onChange={e => setKeyword(e.target.value)}
            onPressEnter={commitSearch}
            style={{ width: 220 }} allowClear />
          <Button icon={<SearchOutlined />} onClick={() => {
            // 查询词没变时也要能手动刷新；变了就走 commitSearch 触发 effect 重查
            if (fileNo === fileNoQuery && keyword === keywordQuery) loadBank(1)
            else commitSearch()
          }}>搜索</Button>
          {subjectQuery && (
            <Tag color="blue" closable onClose={() => setSubjectQuery('')}>主题：{subjectQuery}</Tag>
          )}
        </Space>
        <Table rowKey="id" loading={loading} dataSource={items}
          pagination={{ current: page, pageSize: 50, total, onChange: (p) => loadBank(p) }}
          columns={[
            { title: 'SOP号 / 文件编号', dataIndex: 'file_no', width: 150, ellipsis: true,
              render: (v: string | null) => v || '—' },
            { title: '主题 / 归属板块', dataIndex: 'subject', width: 260, ellipsis: true,
              // 点主题 = 按这个主题精确筛，列出同一主题下的整份题库
              render: (v: string | null, item: QuestionBankItem) => (
                <div className="flex flex-wrap items-center gap-1">
                  {item.file_no || item.sop_record_id
                    ? <Tag color="blue">SOP培训</Tag>
                    : item.plan_kind === 'factory'
                      ? <Tag color="purple">厂级计划</Tag>
                      : item.plan_kind === 'annual'
                        ? <Tag color="green">年度计划</Tag>
                        : <Tag>其它</Tag>}
                  {v
                    ? <Button type="link" size="small" className="px-0" onClick={() => filterBySubject(v)}>{v}</Button>
                    : <span className="text-[var(--color-stone)]">—</span>}
                </div>
              ) },
            { title: '考题', dataIndex: 'question', ellipsis: true },
            { title: '答案', dataIndex: 'answer', ellipsis: true, width: 200 },
            { title: '来源', dataIndex: 'source', width: 84,
              render: (v: string) => <Tag color={v === 'AI生成' ? 'purple' : v === '历史导入' ? 'orange' : 'blue'}>{v}</Tag> },
            { title: '使用次数', dataIndex: 'usage_count', width: 80, align: 'center' as const },
            { title: '最近使用', dataIndex: 'last_used_date', width: 100 },
            { title: '操作', width: 60,
              render: (_: unknown, item: QuestionBankItem) => (
                <Popconfirm title="确认删除该题？" onConfirm={async () => {
                  const r = await deleteQuestionBankItem(item.id)
                  if (!r.ok) {
                    message.error(r.error)
                    return
                  }
                  message.success('已删除')
                  // 删的是本页最后一条且不是第一页时回退一页，否则停在越界空页
                  if (items.length === 1 && page > 1) loadBank(page - 1)
                  else loadBank(page)
                }}>
                  <Tooltip title="删除">
                    <Button size="small" danger icon={<DeleteOutlined />} aria-label="删除" />
                  </Tooltip>
                </Popconfirm>
              ),
            },
          ]}
        />
      </Card>

      {/* 有待入库的文件才挂载；换 key = 每次打开都是新弹窗 */}
      {pendingFile && (
        <QuestionBankImportModal
          key={`qbank-import-${pendingFile.seq}`}
          open
          file={pendingFile.file}
          onClose={() => setPendingFile(null)}
          onImported={(result) => {
            setPendingFile(null)
            // 入库后列表只看这份题库的主题（关键词 / 编号查询一并清掉，免得把刚入库的题筛掉）
            filterBySubject(result.subject)
          }}
        />
      )}

      <Modal title="手工添加题目" open={addOpen} onCancel={() => setAddOpen(false)} onOk={handleAdd} confirmLoading={adding} width={560}>
        <Form form={addForm} layout="vertical">
          <Form.Item name="topic" label="主题" required rules={[topicRequired]}
            extra="从厂级培训计划 / 年度培训计划的培训内容里选，选中后这道题就关联那条计划；SOP培训从培训文件登记表里选记录，题目严格绑定那条登记；计划里没有的直接输入">
            <QuestionBankTopicSelect />
          </Form.Item>
          <Form.Item name="file_no" label="SOP号 / 文件编号（选填）">
            {/* 上限 64：库里 file_no 列就是 64 位 */}
            <Input placeholder="如：SOP.13.2111.010" maxLength={64} allowClear />
          </Form.Item>
          <Form.Item name="question" label="考题" rules={[{ required: true, message: '请填写考题' }]}>
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item name="answer" label="答案">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item name="score" label="分值">
            <InputNumber min={0} style={{ width: '100%' }} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
