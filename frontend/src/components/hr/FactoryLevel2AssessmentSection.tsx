'use client'

// 「生成材料」弹窗里的二级考核材料区（仿一级的考核材料区，按部门）：二级转训考的是同一场
// 培训的内容，题目默认用批次（一级）那套，大多数部门不用动；这个部门要不一样的，只能从
// 一级培训生成的题目池里勾选（批次那套 + 题库里按这场培训主题归档的题），其他题库的题目
// 不显示，也没有 AI 生成/上传/手工录入——要出别的题回「生成一级材料」弹窗里生成。
// 考核方式跟随这场培训（在「生成一级材料」弹窗里定），这里只管这个部门考哪些题。

import { useState } from 'react'
import { App, Button, Tag, Typography } from 'antd'
import { FormOutlined } from '@ant-design/icons'
import { fetchFactoryQuestionPool, setFactoryRecordQuestions } from '@/actions/hr'
import { setFactoryRecordFullScores } from '@/lib/api/hr'
import { useHasPermission } from '@/hooks/hr'
import type { AssessmentQuestion } from '@/types/hr'
import type { FactoryBatchDetail, FactoryDeptRecord } from '@/types/hr/factoryTraining'
import FullScoreSetting from './FullScoreSetting'
import QuestionPickerModal from './QuestionPickerModal'

const { Text } = Typography

interface FactoryLevel2AssessmentSectionProps {
  batch: FactoryBatchDetail
  /** 这个部门的二级转训记录（保存题目后父组件会换成批次详情里的新记录） */
  record: FactoryDeptRecord
  /** 保存题目后回传新批次（records 里该部门的题目已更新） */
  onBatchChange: (batch: FactoryBatchDetail) => void
}

export default function FactoryLevel2AssessmentSection({
  batch, record, onBatchChange,
}: FactoryLevel2AssessmentSectionProps) {
  const { message } = App.useApp()
  // 保存满分名单要 培训管理 / 厂级培训 任一权限（接口口径）；只有文档权限的人看得到名单、改不了
  const canSetFullScores = useHasPermission('hr:training:manage', 'hr:training:factory')
  const [saving, setSaving] = useState(false)
  const [poolLoading, setPoolLoading] = useState(false)
  // 选题弹窗：每次打开换 key 重新挂载，带入这个部门当前用的那套题；题目池打开时现取
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSeq, setPickerSeq] = useState(0)
  const [pool, setPool] = useState<AssessmentQuestion[]>()

  const own = record.assessment_questions // null=跟随批次那套；[]=明确清空；否则自己选的
  const effective = own ?? batch.assessment_questions
  const batchCount = batch.assessment_questions.length
  const score = effective.reduce((sum, q) => sum + (q.score || 0), 0)

  const openPicker = async () => {
    setPoolLoading(true)
    try {
      // 题目池 = 一级培训生成的题：批次上那套 + 题库里按这场培训主题归档的题（打开时现取，改过题也最新）
      setPool((await fetchFactoryQuestionPool(batch.id)).questions)
      setPickerSeq((n) => n + 1)
      setPickerOpen(true)
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '获取题目池失败')
    } finally {
      setPoolLoading(false)
    }
  }

  // 保存失败要抛给调用方（选题弹窗接住：不关弹窗、保住这次选的题，review 21 同 SOP 口径）
  const save = async (questions: AssessmentQuestion[] | null, tip: string) => {
    setSaving(true)
    try {
      onBatchChange(await setFactoryRecordQuestions(batch.id, record.id, questions))
      message.success(tip)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="border rounded-lg p-3 mb-4 space-y-3">
      <Text strong>考核材料（{record.department}）</Text>
      <div className="flex items-center gap-3 flex-wrap">
        <Text type="secondary">考核方式</Text>
        <Text>
          {batch.assessment_method}
          <Text type="secondary" className="text-xs">（跟随这场培训，要改在「生成一级材料」弹窗里改）</Text>
        </Text>
      </div>
      <div className="text-sm">
        {batch.assessment_method === '问答'
          ? '另出一份问答实操记录表：考题印在上面，得分情况按考核矩阵随机赋分的口径随机生成并定稿存住——重新导出、写台账都是同一份成绩（题目或名单变了会重新定稿）。'
          : '另出培训试卷和参考答案：试卷人手一份不带答案，参考答案单独给阅卷的人。'}
      </div>
      <div className="flex items-center gap-3 flex-wrap">
        <Text type="secondary">题目</Text>
        {own === null ? (
          batchCount > 0 ? (
            <>
              <Tag color="blue">用一级那套 · {batchCount} 题</Tag>
              <Text type="secondary">满分 {score} 分</Text>
            </>
          ) : (
            <Text type="warning">一级还没设题：问答实操记录表的考题区会留空白行手写</Text>
          )
        ) : own.length > 0 ? (
          <>
            <Tag color="blue">这个部门自己选的 · {own.length} 题</Tag>
            <Text type="secondary">满分 {score} 分</Text>
          </>
        ) : (
          <Text type="warning">这个部门清空了题目：考题区留空白行手写</Text>
        )}
        <Button
          size="small"
          icon={<FormOutlined />}
          loading={poolLoading || saving}
          onClick={() => { void openPicker() }}
        >
          {own && own.length > 0 ? '更换题目' : '设置题目'}
        </Button>
        {own !== null && batchCount > 0 && (
          <Button
            size="small"
            loading={saving}
            onClick={() => {
              save(null, '已改回用一级那套题').catch((err: unknown) => {
                message.error(err instanceof Error && err.message ? err.message : '保存失败，请重试')
              })
            }}
          >
            改回用一级那套
          </Button>
        )}
      </div>
      <Text type="secondary" className="text-xs">
        考核材料按部门走：没自己选就用一级那套；要不一样，从一级培训生成的题目和这份培训关联的题库里勾选或随机抽题（其他题库的题目不显示）。
      </Text>
      {/* 满分设置只对问答记录表有意义：从这场参训名单里选，按场次存 */}
      {batch.assessment_method === '问答' && (
        <FullScoreSetting
          canEdit={canSetFullScores}
          candidates={record.trainees || []}
          value={record.full_score_names ?? []}
          onSave={async (names) => { onBatchChange(await setFactoryRecordFullScores(batch.id, record.id, names)) }}
        />
      )}

      <QuestionPickerModal
        key={`factory-record-questions-${pickerSeq}`}
        open={pickerOpen}
        subject={batch.subject}
        assessmentMethod={batch.assessment_method === '问答' ? '问答' : '笔试'}
        initialQuestions={effective}
        scopedPool={pool}
        onConfirm={async (questions: AssessmentQuestion[]) => {
          await save(
            questions,
            questions.length > 0 ? `已保存 ${questions.length} 道题` : '已清空这个部门的题目',
          )
        }}
        onClose={() => setPickerOpen(false)}
      />
    </div>
  )
}
