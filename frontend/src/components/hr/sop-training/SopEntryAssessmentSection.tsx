'use client'

// 「生成材料」弹窗里的二级表条目考核材料区（12-17 选题赋分）：条目考哪些题、每道题多少分
// 在这里定，保存后存在条目上，生成材料/写台账按这套题与分值走（重新定稿按新题目与分值）。
// 题目来源：条目所属登记记录的文件编号下的题库题（默认自动带出的就是这批）；
// 分值只在选题时赋——确认前每道题都要有分值，不再默认 10 分。

import { useState } from 'react'
import { App, Button, Tag, Typography } from 'antd'
import { FormOutlined } from '@ant-design/icons'
import { setSopEntryQuestions } from '@/actions/hr'
import type { AssessmentQuestion, SopTrainingEntry } from '@/types/hr'
import QuestionPickerModal from '../QuestionPickerModal'

const { Text } = Typography

interface SopEntryAssessmentSectionProps {
  /** 这条二级表条目（保存题目后父组件会换成接口返回的新条目） */
  entry: SopTrainingEntry
  /** 保存题目后回传新条目 */
  onEntryChange: (entry: SopTrainingEntry) => void
  /** 考核方式：决定题目区显示（问答要赋分；笔试只用题面） */
  assessmentMethod: string
  /** 能否管理题目（培训管理权限，review 2nd-9）：只读的人看得到题、点不了选题 */
  canManage: boolean
}

export default function SopEntryAssessmentSection({
  entry, onEntryChange, assessmentMethod, canManage,
}: SopEntryAssessmentSectionProps) {
  const { message } = App.useApp()
  const [saving, setSaving] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSeq, setPickerSeq] = useState(0)

  const own = entry.questions // null=按编号自动带出；[]=明确清空；否则自己选的
  const effective = own ?? []
  const score = effective.reduce((sum, q) => sum + (q.score || 0), 0)

  const openPicker = () => {
    setPickerSeq((n) => n + 1)
    setPickerOpen(true)
  }

  // 保存失败要抛给调用方（选题弹窗接住：不关弹窗、保住这次选的题，review 21）
  const save = async (questions: AssessmentQuestion[] | null, tip: string) => {
    setSaving(true)
    try {
      const res = await setSopEntryQuestions(entry.id, questions)
      if (!res.ok) throw new Error(res.error)
      onEntryChange(res.data)
      message.success(tip)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="border rounded-lg p-3 mb-4 space-y-3">
      <div className="flex items-center gap-3 flex-wrap">
        <Text strong>考核材料（{entry.department}）</Text>
        <Text type="secondary">考核方式</Text>
        <Text>{assessmentMethod || '—'}</Text>
      </div>
      <div className="flex items-center gap-3 flex-wrap">
        {own === null ? (
          <Tag color="default">题目按登记记录的文件编号从题库自动带出</Tag>
        ) : own.length === 0 ? (
          <Tag color="red">已明确清空：不出考核材料</Tag>
        ) : (
          <Tag color="blue">{own.length} 题 · 满分 {score} 分</Tag>
        )}
        {/* 题目操作按钮按 manage 权限收口（review 2nd-9）：只读的人看得到题、点不了 */}
        {canManage && (
          <>
            <Button
              size="small"
              icon={<FormOutlined />}
              loading={saving}
              onClick={openPicker}
            >
              {own === null ? '选题赋分' : '调整题目与分值'}
            </Button>
            {own !== null && (
              <Button
                size="small"
                type="text"
                loading={saving}
                onClick={() => {
                  save(null, '已恢复按编号自动带出').catch((err: unknown) => {
                    message.error(err instanceof Error && err.message ? err.message : '恢复失败，请重试')
                  })
                }}
              >
                恢复自动带出
              </Button>
            )}
          </>
        )}
      </div>

      <QuestionPickerModal
        key={`sop-entry-picker-${pickerSeq}`}
        open={pickerOpen}
        subject={entry.file_name || entry.file_no || entry.department}
        assessmentMethod={(assessmentMethod as '问答' | '笔试') || '问答'}
        initialBankFileNo={entry.file_no || undefined}
        sopRecordId={entry.record_id}
        initialQuestions={own ?? []}
        onConfirm={async (questions) => {
          // 抛错时弹窗自己会留下并报错；只有保存成功才走到关闭
          await save(questions, '考核题目已保存')
          setPickerOpen(false)
        }}
        onClose={() => setPickerOpen(false)}
      />
    </div>
  )
}
