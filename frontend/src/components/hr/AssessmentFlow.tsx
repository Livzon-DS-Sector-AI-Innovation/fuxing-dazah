'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  App,
  Button,
  DatePicker,
  Input,
  InputNumber,
  Modal,
  Space,
  Table,
  Tag,
} from 'antd'
import {
  DownloadOutlined,
  SearchOutlined,
  DatabaseOutlined,
  PlusOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import {
  fetchQuestionBank,
  fetchQaAssessmentDetail,
  createQaAssessment,
  saveQaAssessmentScores,
  syncQaAssessmentLedger,
  downloadQaAssessmentRecord,
  downloadQaAssessmentEvaluation,
  downloadQaAssessmentScores,
  randomizeQaScores,
} from '@/actions/hr'
import { downloadBase64File } from '@/lib/hr'
import { QaAssessment, QuestionBankItem } from '@/types/hr'

interface AssessmentFlowProps {
  subject: string
  department: string
  trainingDate: string
  trainingMethod: string
  trainer?: string
  employeeNames: string[]
  employeeNumberMap: Record<string, string>
}

interface ScoreRow {
  employee_name: string
  employee_number?: string
  wrong: Set<number>
}

export default function AssessmentFlow({
  subject, department, trainingDate, trainingMethod, trainer,
  employeeNames, employeeNumberMap,
}: AssessmentFlowProps) {
  const { message, modal } = App.useApp()

  // 题库
  const [bankItems, setBankItems] = useState<QuestionBankItem[]>([])
  const [bankTotal, setBankTotal] = useState(0)
  const [bankPage, setBankPage] = useState(1)
  const [bankLoading, setBankLoading] = useState(false)
  const [bankFileNo, setBankFileNo] = useState('')
  const [bankKeyword, setBankKeyword] = useState(subject)

  // 选题
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickedQuestions, setPickedQuestions] = useState<QuestionBankItem[]>([])
  const [pickedIds, setPickedIds] = useState<string[]>([])

  // 场次
  const [assessmentId, setAssessmentId] = useState<string | null>(null)
  const [assessment, setAssessment] = useState<QaAssessment | null>(null)
  const [creating, setCreating] = useState(false)
  const [exporting, setExporting] = useState<string | null>(null)

  // 成绩
  const [scoreRows, setScoreRows] = useState<ScoreRow[]>([])
  const [assessedDate, setAssessedDate] = useState<dayjs.Dayjs | null>(null)
  const [saving, setSaving] = useState(false)
  // 随机赋分弹窗
  const [randomOpen, setRandomOpen] = useState(false)
  const [randomRatio, setRandomRatio] = useState(0.3)
  const [randomPassRatio, setRandomPassRatio] = useState(0.7)
  const [randomizing, setRandomizing] = useState(false)

  // 历史列表

  const loadBank = useCallback(async (p = 1, fileNo?: string, keyword?: string) => {
    setBankLoading(true)
    try {
      const res = await fetchQuestionBank({
        file_no: fileNo ?? bankFileNo, keyword: keyword ?? bankKeyword, page: p, page_size: 50,
      })
      setBankItems(res.data || [])
      setBankTotal(res.meta?.total || 0)
      setBankPage(p)
    } catch (err: any) {
      message.error(err.message || '题库检索失败')
    } finally { setBankLoading(false) }
  }, [bankFileNo, bankKeyword, message])

  useEffect(() => { loadBank(1, '', subject) }, [])

  const handleCreate = async () => {
    if (pickedQuestions.length === 0) { message.warning('请先从题库选题'); return }
    setCreating(true)
    try {
      const data = await createQaAssessment({
        subject, department,
        training_date: trainingDate,
        training_method: trainingMethod, trainer,
        question_count: pickedQuestions.length,
        questions: pickedQuestions.map((q) => ({
          file_no: q.file_no, question: q.question, answer: q.answer, score: q.score,
        })),
        trainee_names: employeeNames,
      })
      const id = data.data?.id
      if (!id) throw new Error('创建失败：未返回ID')
      setAssessmentId(id)
      // 加载场次配置（优秀/合格线、满分），前端等级判定与后端一致
      fetchQaAssessmentDetail(id)
        .then((d) => setAssessment((d.data as any)?.assessment || null))
        .catch(() => {})
      // 初始化成绩行
      setScoreRows(employeeNames.map((name) => ({
        employee_name: name,
        employee_number: employeeNumberMap[name],
        wrong: new Set<number>(),
      })))
      setAssessedDate(trainingDate ? dayjs(trainingDate) : null)
      message.success('考核场次已创建，默认全对，请录入错题')
    } catch (err: any) { message.error(err.message || '创建失败') }
    finally { setCreating(false) }
  }

  const questionScores = useMemo(() => {
    if (!assessment) return {}
    const map: Record<number, number> = {}
    if (assessment.questions?.length) {
      assessment.questions.forEach((q: any, i: number) => { map[i + 1] = q.score || 0 })
    } else {
      const per = Math.floor(assessment.full_score / (assessment.question_count || 10))
      for (let i = 1; i <= (assessment.question_count || 10); i++) map[i] = per
    }
    return map
  }, [assessment, pickedQuestions])

  const computeRow = (row: ScoreRow) => {
    if (!assessment) {
      const per = pickedQuestions.reduce((s, q) => s + (q.score || 0), 0) / Math.max(1, pickedQuestions.length)
      const deduction = [...row.wrong].reduce((s, n) => s + (pickedQuestions[n - 1]?.score || per || 0), 0)
      const total = Math.max(0, pickedQuestions.reduce((s, q) => s + (q.score || 0), 0) - deduction)
      return { total, grade: total >= 90 ? '优秀' : total >= 80 ? '合格' : '不合格' }
    }
    const deduction = [...row.wrong].reduce((s, n) => s + (questionScores[n] || 0), 0)
    const total = Math.max(0, assessment.full_score - deduction)
    const grade = total >= assessment.excellent_line ? '优秀' : total >= assessment.pass_line ? '合格' : '不合格'
    return { total, grade }
  }

  const toggleWrong = (name: string, q: number) => {
    setScoreRows((rows) => rows.map((r) => {
      if (r.employee_name !== name) return r
      const wrong = new Set(r.wrong)
      wrong.has(q) ? wrong.delete(q) : wrong.add(q)
      return { ...r, wrong }
    }))
  }

  const handleExport = async (kind: 'record' | 'evaluation' | 'scores') => {
    if (!assessmentId) return
    setExporting(`${kind}-${assessmentId}`)
    try {
      if (kind === 'record') {
        const r = await downloadQaAssessmentRecord(assessmentId)
        downloadBase64File(r.base64, r.filename)
      } else if (kind === 'evaluation') {
        const r = await downloadQaAssessmentEvaluation(assessmentId)
        downloadBase64File(r.base64, r.filename)
      } else {
        // 先保存成绩（含台账同步）：保存失败即中止，不下载
        // 否则用户拿到成绩单但台账实际未同步、且毫不知情
        const saveData = await saveQaAssessmentScores(assessmentId, {
          assessed_date: assessedDate ? assessedDate.format('YYYY-MM-DD') : undefined,
          scores: scoreRows.map((r) => ({
            employee_name: r.employee_name,
            employee_number: r.employee_number,
            wrong_questions: [...r.wrong].sort((a, b) => a - b),
          })),
        })
        // 再下载成绩单
        const r = await downloadQaAssessmentScores(assessmentId)
        downloadBase64File(r.base64, r.filename)
        message.success((saveData as any)?.message || '成绩单已导出，已同步培训台账')
        return
      }
      message.success('导出成功')
    } catch (err: any) { message.error(err.message || '导出失败') }
    finally { setExporting(null) }
  }

  const handleSyncLedger = async () => {
    if (!assessmentId) { message.warning('请先创建考核场次'); return }
    // 先保存成绩，再同步台账
    setSaving(true)
    try {
      await saveQaAssessmentScores(assessmentId, {
        assessed_date: assessedDate ? assessedDate.format('YYYY-MM-DD') : undefined,
        scores: scoreRows.map((r) => ({
          employee_name: r.employee_name,
          employee_number: r.employee_number,
          wrong_questions: [...r.wrong].sort((a, b) => a - b),
        })),
      })
      // 再同步台账
      const syncData = await syncQaAssessmentLedger(assessmentId)
      message.success(syncData.message || '已同步到培训台账')
    } catch (err: any) { message.error(err.message || '操作失败') }
    finally { setSaving(false) }
  }

  const handleRandomize = async () => {
    if (!assessmentId) { message.warning('请先创建考核场次'); return }
    if (randomRatio + randomPassRatio > 1) {
      message.error('优秀率与合格率之和不能超过 1')
      return
    }
    setRandomizing(true)
    try {
      const res = await randomizeQaScores(assessmentId, {
        excellent_ratio: randomRatio,
        pass_ratio: randomPassRatio,
      })
      const generated = res.data?.scores || []
      // 直接回填矩阵，可继续点击格子调整随机结果
      setScoreRows((rows) => rows.map((r) => {
        const g = generated.find((s) => s.employee_name === r.employee_name)
        return g ? { ...r, employee_number: g.employee_number || r.employee_number, wrong: new Set(g.wrong_questions || []) } : r
      }))
      if (!assessedDate) setAssessedDate(dayjs())
      setRandomOpen(false)
      message.success(res.message || `已随机生成 ${generated.length} 人成绩`)
    } catch (e: any) { message.error(e.message || '随机赋分失败') }
    finally { setRandomizing(false) }
  }

  // 重新选题：已标记过错题/成绩时先确认，避免误点直接丢弃
  const handleRepick = () => {
    const reset = () => { setAssessmentId(null); setAssessment(null) }
    if (!scoreRows.some((r) => r.wrong.size > 0)) {
      reset()
      return
    }
    modal.confirm({
      title: '确认重新选题',
      content: '重新选题会清空已标记的错题和已录成绩，确定？',
      okText: '确定',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: reset,
    })
  }

  const questionCount = assessment?.question_count || pickedQuestions.length || 0
  const scoreColumns = useMemo(() => {
    const cols: any[] = [
      { title: '姓名', dataIndex: 'employee_name', fixed: 'left' as const, width: 90 },
      ...Array.from({ length: questionCount }, (_, i) => {
        const q = i + 1
        return {
          title: `题${q}`, width: 52, align: 'center' as const,
          render: (_: any, row: ScoreRow) => (
            <Tag color={row.wrong.has(q) ? 'red' : 'green'}
              style={{ cursor: 'pointer', marginInlineEnd: 0, userSelect: 'none' }}
              onClick={() => toggleWrong(row.employee_name, q)}>
              {row.wrong.has(q) ? '✗' : '✓'}
            </Tag>
          ),
        }
      }),
      { title: '总分', width: 64, align: 'center' as const, fixed: 'right' as const,
        render: (_: any, row: ScoreRow) => <b>{computeRow(row).total}</b> },
      { title: '等级', width: 72, align: 'center' as const, fixed: 'right' as const,
        render: (_: any, row: ScoreRow) => {
          const g = computeRow(row).grade
          // grade 的取值是「优秀/合格/不合格」（此前判断的是 '优'，优秀永远落到红色）
          return <Tag color={g === '优秀' ? 'green' : g === '合格' ? 'blue' : 'red'}>{g}</Tag>
        }},
    ]
    return cols
  }, [questionCount, questionScores, assessment])

  const bankColumns = [
    { title: '文件编号', dataIndex: 'file_no', width: 140 },
    { title: '考题', dataIndex: 'question', ellipsis: true },
    { title: '答案', dataIndex: 'answer', ellipsis: true, width: 180 },
    { title: '分', dataIndex: 'score', width: 50, align: 'center' as const },
    { title: '来源', dataIndex: 'source', width: 72,
      render: (v: string) => <Tag color={v === 'AI生成' ? 'purple' : 'blue'}>{v}</Tag> },
    { title: '使用次数', dataIndex: 'usage_count', width: 70, align: 'center' as const },
  ]

  return (
    <div className="space-y-4">
      {/* 考核材料区 */}
      <div className="border rounded-lg p-4 bg-blue-50">
        <h3 className="font-semibold mb-2">考核材料</h3>
        {!assessmentId ? (
          <Space orientation="vertical" className="w-full">
            <div className="text-sm text-gray-600">
              培训内容：<b>{subject}</b> · 部门：{department} · 方式：{trainingMethod}
              {trainer ? ` · 培训师：${trainer}` : ''} · 受训 {employeeNames.length} 人
            </div>
            <div className="flex items-center gap-3">
              <Button icon={<DatabaseOutlined />} type="primary" onClick={() => {
                setPickedIds(pickedQuestions.map(q => q.id))
                setPickerOpen(true)
                loadBank(1, '', '')
              }}>
                从题库选题（已选 {pickedQuestions.length} 题）
              </Button>
              {employeeNames.length === 0 ? (
                <span className="text-orange-600 text-sm">请先在表单中选择受训部门及应出席人员</span>
              ) : (
                <Button
                  icon={<PlusOutlined />}
                  loading={creating}
                  disabled={pickedQuestions.length === 0}
                  onClick={handleCreate}
                >
                  确认选题，创建考核
                </Button>
              )}
            </div>
            {pickedQuestions.length > 0 && (
              <div className="max-h-24 overflow-auto text-xs text-gray-500 border rounded p-2 bg-white">
                {pickedQuestions.map((q, i) => (
                  <span key={q.id}>{i + 1}. {q.file_no ? `[${q.file_no}] ` : ''}{q.question}（{q.score}分）{' | '}</span>
                ))}
              </div>
            )}
          </Space>
        ) : (
          <div className="space-y-3">
            {/* 成绩矩阵 */}
            <div className="flex items-center justify-between gap-3 flex-wrap">
              <div className="text-sm text-gray-600">
                已创建 {questionCount} 题 · 满分 {assessment?.full_score || pickedQuestions.reduce((s, q) => s + (q.score || 0), 0)} 分
              </div>
              <Space wrap>
                <DatePicker size="small" placeholder="考核日期" value={assessedDate} onChange={setAssessedDate} />
                <Button size="small" icon={<DownloadOutlined />}
                  loading={exporting === `record-${assessmentId}`}
                  onClick={() => handleExport('record')}>导出记录表</Button>
                <Button size="small" icon={<DownloadOutlined />}
                  loading={exporting === `evaluation-${assessmentId}`}
                  onClick={() => handleExport('evaluation')}>导出评估表</Button>
                <Button size="small" icon={<DownloadOutlined />}
                  loading={exporting === `scores-${assessmentId}`}
                  onClick={() => handleExport('scores')}>导出成绩单</Button>
                <Button size="small" onClick={() => setRandomOpen(true)}>随机赋分</Button>
                <Button size="small" icon={<DatabaseOutlined />} type="primary"
                  loading={saving}
                  onClick={handleSyncLedger}>同步到台账</Button>
                <Button size="small" onClick={handleRepick}>重新选题</Button>
              </Space>
            </div>
            <p className="text-xs text-gray-500">默认全对（绿✓），点击格子标记错题（红✗），点击「同步到台账」保存并写入台账</p>
            <Table
              rowKey="employee_name" size="small" dataSource={scoreRows} columns={scoreColumns}
              pagination={false} scroll={{ x: 'max-content' }}
            />
          </div>
        )}
      </div>

      {/* 有勾选的题目时点遮罩不应直接关闭（会丢掉本次勾选） */}
      <Modal title="从题库选题" open={pickerOpen} onCancel={() => setPickerOpen(false)} width={900}
        mask={{ closable: false }}
        onOk={() => {
          const map = new Map(bankItems.map(i => [i.id, i]))
          const already = new Map(pickedQuestions.map(q => [q.id, q]))
          const selected = pickedIds.map(id => map.get(id) || already.get(id)).filter(Boolean) as QuestionBankItem[]
          setPickedQuestions(selected)
          setPickerOpen(false)
        }}
        okText={`确定（已选 ${pickedIds.length} 题）`}>
        <Space wrap className="mb-3">
          <Input placeholder="SOP编号" value={bankFileNo} onChange={e => setBankFileNo(e.target.value)} style={{ width: 160 }} allowClear />
          <Input placeholder="关键词" value={bankKeyword} onChange={e => setBankKeyword(e.target.value)} style={{ width: 200 }} allowClear />
          <Button icon={<SearchOutlined />} onClick={() => loadBank(1)}>搜索</Button>
        </Space>
        <Table rowKey="id" size="small" loading={bankLoading} dataSource={bankItems}
          rowSelection={{ selectedRowKeys: pickedIds, onChange: (keys) => setPickedIds(keys as string[]), preserveSelectedRowKeys: true }}
          pagination={{ current: bankPage, pageSize: 50, total: bankTotal, onChange: (p) => loadBank(p) }}
          columns={bankColumns} scroll={{ y: 380 }} />
      </Modal>

      {/* 随机赋分弹窗 */}
      <Modal
        title="随机赋分"
        open={randomOpen}
        onCancel={() => setRandomOpen(false)}
        onOk={handleRandomize}
        okText="生成随机成绩"
        confirmLoading={randomizing}
        width={420}
      >
        <div className="space-y-3 py-2">
          <p className="text-sm text-gray-600">
            按比例随机分配「优秀 / 合格 / 不合格」三档成绩，错题位置随机分布。
            生成后可继续在矩阵中点击格子微调，最后「同步到台账」保存。
          </p>
          <div className="flex items-center gap-3">
            <span className="text-sm">优秀率：</span>
            <InputNumber
              min={0} max={1} step={0.05}
              value={randomRatio}
              onChange={(v) => setRandomRatio(v ?? 0)}
              style={{ width: 120 }}
            />
            <span className="text-xs text-gray-400">0-1</span>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-sm">合格率：</span>
            <InputNumber
              min={0} max={1} step={0.05}
              value={randomPassRatio}
              onChange={(v) => setRandomPassRatio(v ?? 0)}
              style={{ width: 120 }}
            />
            <span className="text-xs text-gray-400">0-1</span>
          </div>
          <p className="text-xs text-gray-500">
            剩余比例（{Math.max(0, Math.round((1 - randomRatio - randomPassRatio) * 100))}%）自动为「不合格」
          </p>
        </div>
      </Modal>
    </div>
  )
}

