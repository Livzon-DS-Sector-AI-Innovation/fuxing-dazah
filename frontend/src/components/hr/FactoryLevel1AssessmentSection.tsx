'use client'

// 「生成一级材料」弹窗里的考核材料区：定这场培训实际怎么考、用哪套题。
// 考核方式默认取年度计划的「考核方式」列，在这里改了记在培训执行批次上（年度计划明细的考核方式在页面上改不了）；
// 题目存在批次上，一级材料印的和考核矩阵录成绩的是同一套，下次生成不用重选。

import { useState } from 'react'
import { App, Button, Select, Tag, Typography } from 'antd'
import { FormOutlined } from '@ant-design/icons'
import { setFactoryBatchQuestions, updateFactoryBatch } from '@/actions/hr'
import { setFactoryLevel1FullScores } from '@/lib/api/hr'
import { useHasPermission } from '@/hooks/hr'
import type { AssessmentQuestion } from '@/types/hr'
import type { FactoryBatchDetail } from '@/types/hr/factoryTraining'
import FullScoreSetting from './FullScoreSetting'
import QuestionPickerModal from './QuestionPickerModal'

const { Text } = Typography

// 下拉的四个选项：null=跟随年度计划，''=不出考核材料
type MethodChoice = 'plan' | '问答' | '笔试' | 'none'

const choiceOf = (batch: FactoryBatchDetail): MethodChoice => {
  if (batch.assessment_method_override === null) return 'plan'
  if (batch.assessment_method_override === '') return 'none'
  return batch.assessment_method_override as '问答' | '笔试'
}

/** 按考核方式，这次会多出哪几份考核材料（一级、二级同口径） */
export const assessmentDocs = (
  method: string | null, questionCount: number,
): string[] => {
  if (method === '问答') return ['问答实操记录表']
  if (method === '笔试') return questionCount > 0 ? ['培训试卷', '试卷参考答案'] : []
  return []
}

interface FactoryLevel1AssessmentSectionProps {
  batch: FactoryBatchDetail
  /** 批次有更新（改考核方式、保存题目）后回传给父组件 */
  onBatchChange: (batch: FactoryBatchDetail) => void
}

export default function FactoryLevel1AssessmentSection({ batch, onBatchChange }: FactoryLevel1AssessmentSectionProps) {
  const { message } = App.useApp()
  // 保存满分名单要 培训管理 / 厂级培训 任一权限（接口口径）；只有文档权限的人看得到名单、改不了
  const canSetFullScores = useHasPermission('hr:training:manage', 'hr:training:factory')
  const [savingMethod, setSavingMethod] = useState(false)
  // 选题弹窗：每次打开换 key 重新挂载，带入批次上已存的那套题
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSeq, setPickerSeq] = useState(0)

  const choice = choiceOf(batch)
  const planMethod = batch.plan_assessment_method
  const planLabel = planMethod
    ? planMethod === '问答' || planMethod === '笔试'
      ? `跟随年度计划（${planMethod}）`
      : `跟随年度计划（${planMethod}，不出考核材料）`
    : '跟随年度计划（年度计划没填，不出考核材料）'
  const docs = assessmentDocs(batch.assessment_method, batch.assessment_questions.length)

  const handleMethodChange = async (value: MethodChoice) => {
    setSavingMethod(true)
    try {
      const res = await updateFactoryBatch(batch.id, {
        assessment_method: value === 'plan' ? null : value === 'none' ? '' : value,
      })
      onBatchChange(res.batch)
      message.success(value === 'plan' ? '已改回跟随年度计划的考核方式' : `这场培训的考核方式已改为${value === 'none' ? '不出考核材料' : value}`)
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '考核方式保存失败')
    } finally {
      setSavingMethod(false)
    }
  }

  return (
    <div className="border rounded-lg p-3 mb-4 space-y-3">
      <Text strong>考核材料</Text>
      <div className="flex items-center gap-3 flex-wrap">
        <Text type="secondary">考核方式</Text>
        <Select
          value={choice}
          loading={savingMethod}
          onChange={(value) => { void handleMethodChange(value) }}
          style={{ width: 300 }}
          options={[
            { value: 'plan', label: planLabel },
            { value: '问答', label: '问答' },
            { value: '笔试', label: '笔试' },
            { value: 'none', label: '不出考核材料' },
          ]}
        />
      </div>
      <div className="text-sm">
        {batch.assessment_method ? (
          <>
            培训通知、签到表、效果评估表上的考核方式写「{batch.assessment_method}」；
            {docs.length > 0 ? (
              <>另出 <b>{docs.join(' + ')}</b></>
            ) : batch.assessment_method === '笔试' ? (
              <Text type="warning">考核方式是笔试，但还没有题目：设置题目后才会出试卷和参考答案</Text>
            ) : (
              '这种考核方式不出考核材料'
            )}
          </>
        ) : (
          <Text type="secondary">年度计划没填考核方式：不出考核材料，要出的话在上面选「问答」或「笔试」</Text>
        )}
      </div>
      <div className="flex items-center gap-3 flex-wrap">
        <Text type="secondary">题目</Text>
        {batch.assessment_questions.length > 0 ? (
          <>
            <Tag color="blue">{batch.assessment_questions.length} 题</Tag>
            <Text type="secondary">满分 {batch.assessment_questions.reduce((sum, q) => sum + (q.score || 0), 0)} 分</Text>
          </>
        ) : (
          <Text type="secondary">还没设置</Text>
        )}
        <Button
          size="small"
          icon={<FormOutlined />}
          onClick={() => { setPickerSeq((n) => n + 1); setPickerOpen(true) }}
        >
          {batch.assessment_questions.length > 0 ? '更换题目' : '设置题目'}
        </Button>
        <Text type="secondary" className="text-xs">
          {batch.assessment_method === '问答'
            ? '问答实操记录表的考题区印这套题，得分情况导出时随机生成并定稿存住（重导、写台账同一份）；没有题目时考题区和得分留空白行手写'
            : '上传题库时主题选了这条计划的，打开选题弹窗会自动带出；也可以从题库选、上传题目、AI 生成'}
        </Text>
      </div>
      {/* 满分设置只对问答记录表有意义：从一级名单（学员）里选，存批次上 */}
      {batch.assessment_method === '问答' && (
        <FullScoreSetting
          canEdit={canSetFullScores}
          candidates={batch.level1_roster}
          value={batch.level1_full_score_names ?? []}
          onSave={async (names) => { onBatchChange(await setFactoryLevel1FullScores(batch.id, names)) }}
        />
      )}

      <QuestionPickerModal
        key={`factory-questions-${pickerSeq}`}
        open={pickerOpen}
        subject={batch.subject}
        // 这场培训关联的年度计划明细：上传题库时主题选了这条计划的，选题弹窗打开即自动带出
        planItemId={batch.plan_item_id}
        assessmentMethod={batch.assessment_method === '问答' ? '问答' : '笔试'}
        initialQuestions={batch.assessment_questions}
        onConfirm={async (questions: AssessmentQuestion[]) => {
          onBatchChange(await setFactoryBatchQuestions(batch.id, questions))
          message.success(`已保存 ${questions.length} 道题`)
        }}
        onClose={() => setPickerOpen(false)}
      />
    </div>
  )
}
