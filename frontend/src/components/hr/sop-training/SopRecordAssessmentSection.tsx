'use client'

// 「生成材料」弹窗里的登记表考核材料区（12-17 生成材料选题赋分 + 考核方式可改）：
// 考核方式默认按培训方式推导（R→阅读并理解 / T→问答），在这里可以改、写回登记记录；
// 题目与分值存登记记录快照（null=按登记文件的编号从题库自动带出），二级表条目跟随这里的口径。
// 分值只在选题时赋——确认前每道题都要有分值（QuestionPickerModal 已强制）。

import { useState } from 'react'
import { App, Button, Select, Tag, Typography } from 'antd'
import { FormOutlined } from '@ant-design/icons'
import { setSopRecordQuestions, updateSopTrainingRecord } from '@/actions/hr'
import type { AssessmentQuestion, SopMaterialsPreview, SopTrainingRecord } from '@/types/hr'
import QuestionPickerModal from '../QuestionPickerModal'
import { assessmentDocs } from '../FactoryLevel1AssessmentSection'

const { Text } = Typography

// 考核方式下拉：__default__=按培训方式推导（后端 _effective_assessment 同口径）
const DEFAULT_METHOD = '__default__'

interface SopRecordAssessmentSectionProps {
  record: SopTrainingRecord
  /** 预览数据：effective questions（快照或题库带出）与是否存过快照 */
  preview: SopMaterialsPreview | null
  /** 记录字段变了（改考核方式）后回传 */
  onRecordChange: (record: SopTrainingRecord) => void
  /** 存完题目 / AI 出题入库后让父组件重新预览（题数/满分刷新） */
  onPreviewRefresh: () => void
  canManage: boolean
}

export default function SopRecordAssessmentSection({
  record, preview, onRecordChange, onPreviewRefresh, canManage,
}: SopRecordAssessmentSectionProps) {
  const { message } = App.useApp()
  const [savingMethod, setSavingMethod] = useState(false)
  const [savingQuestions, setSavingQuestions] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSeq, setPickerSeq] = useState(0)

  const effectiveMethod = preview?.assessment_method ?? record.assessment_method ?? null
  const effective = preview?.questions ?? null
  const custom = preview?.questions_custom ?? false
  const score = (effective ?? []).reduce((sum, q) => sum + (q.score || 0), 0)
  const docs = assessmentDocs(effectiveMethod, (effective ?? []).length)
  // 选题弹窗按考核方式出（问答/笔试）；阅读并理解不出考核材料，不给选题
  const pickerMethod = effectiveMethod === '笔试' ? '笔试' : '问答'

  const handleMethodChange = async (value: string) => {
    if (!canManage) return
    setSavingMethod(true)
    try {
      await updateSopTrainingRecord(record.id, {
        assessment_method: value === DEFAULT_METHOD ? null : value,
      } as Partial<SopTrainingRecord>)
      onRecordChange({ ...record, assessment_method: value === DEFAULT_METHOD ? null : value })
      message.success(value === DEFAULT_METHOD ? '已改回按培训方式默认' : `考核方式已改为${value}`)
      onPreviewRefresh()
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '考核方式保存失败')
    } finally {
      setSavingMethod(false)
    }
  }

  // 保存失败要抛给调用方（选题弹窗接住：不关弹窗、保住这次选的题，review 21）
  const saveQuestions = async (questions: AssessmentQuestion[] | null, tip: string) => {
    setSavingQuestions(true)
    try {
      const res = await setSopRecordQuestions(record.id, questions)
      if (!res.ok) throw new Error(res.error)
      onRecordChange(res.data)
      onPreviewRefresh()
      message.success(tip)
    } finally {
      setSavingQuestions(false)
    }
  }

  return (
    <div className="mb-4 space-y-3 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-3">
        <Text strong>考核材料</Text>
        <Text type="secondary">考核方式</Text>
        {canManage ? (
          <Select
            value={record.assessment_method ?? DEFAULT_METHOD}
            loading={savingMethod}
            onChange={(value) => { void handleMethodChange(value) }}
            style={{ width: 320 }}
            options={[
              { value: DEFAULT_METHOD, label: '按培训方式默认（R→阅读并理解 / T→问答）' },
              { value: '阅读并理解', label: '阅读并理解' },
              { value: '问答', label: '问答' },
              { value: '笔试', label: '笔试' },
            ]}
          />
        ) : (
          <Text>{effectiveMethod || '按培训方式默认'}</Text>
        )}
      </div>
      <div className="text-sm">
        {effectiveMethod ? (
          <>
            培训通知、签到表、效果评估表上的考核方式写「{effectiveMethod}」；
            {docs.length > 0 ? (
              <>另出 <b>{docs.join(' + ')}</b></>
            ) : effectiveMethod === '笔试' ? (
              <Text type="warning">考核方式是笔试，但还没有题目：设置题目后才会出试卷和参考答案</Text>
            ) : (
              '这种考核方式不出考核材料'
            )}
          </>
        ) : (
          <Text type="secondary">按培训方式推导考核方式（R→阅读并理解，T→问答），也可以在上面改</Text>
        )}
      </div>
      {['问答', '笔试'].includes(effectiveMethod || '') && (
        <div className="flex flex-wrap items-center gap-3">
          <Text type="secondary">题目</Text>
          {custom && (effective ?? []).length > 0 ? (
            <>
              <Tag color="blue">{(effective ?? []).length} 题 · 满分 {score} 分</Tag>
              {canManage && (
                <>
                  <Button size="small" icon={<FormOutlined />} loading={savingQuestions} onClick={() => { setPickerSeq((n) => n + 1); setPickerOpen(true) }}>
                    更换题目
                  </Button>
                  <Button
                    size="small"
                    loading={savingQuestions}
                    onClick={() => {
                      saveQuestions(null, '已恢复按文件编号从题库自动带题').catch((err: unknown) => {
                        // 恢复也是保存（review 2nd-6）：失败要提示，不能 unhandled rejection
                        message.error(err instanceof Error && err.message ? err.message : '恢复失败，请重试')
                      })
                    }}
                  >
                    恢复自动带题
                  </Button>
                </>
              )}
            </>
          ) : (
            <>
              {(effective ?? []).length > 0 ? (
                <Tag color="default">题库自动带出 {(effective ?? []).length} 题（按登记文件的编号）</Tag>
              ) : (
                <Text type="secondary">题库里还没有这批文件的题目</Text>
              )}
              {canManage && (
                <Button size="small" icon={<FormOutlined />} loading={savingQuestions} onClick={() => { setPickerSeq((n) => n + 1); setPickerOpen(true) }}>
                  设置题目
                </Button>
              )}
            </>
          )}
          <Text type="secondary" className="text-xs">
            问答实操记录表/试卷印这套题与分值；没有题目时考题区留空白行手写
          </Text>
        </div>
      )}

      <QuestionPickerModal
        key={`record-questions-${pickerSeq}`}
        open={pickerOpen}
        subject={record.file_name}
        assessmentMethod={pickerMethod}
        sopRecordId={record.id}
        initialQuestions={effective ?? []}
        onConfirm={async (questions: AssessmentQuestion[]) => {
          // 抛错时弹窗自己会留下并报错；只有保存成功才走到关闭
          await saveQuestions(questions, `已保存 ${questions.length} 道题`)
        }}
        onClose={() => setPickerOpen(false)}
      />
    </div>
  )
}
