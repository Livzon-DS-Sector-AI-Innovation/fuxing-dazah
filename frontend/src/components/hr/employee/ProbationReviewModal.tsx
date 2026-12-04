'use client'

// 转正发起通知弹窗：转正申请由员工本人在飞书审批里发起，
// HR 从这里推送提醒卡片给待转正员工（含发起入口说明）。
// 从 EmployeeTable 拆出；syncMode 下仍开放——推送通知不改写本地档案。

import { useState } from 'react'
import { App, Modal } from 'antd'
import { notifyProbationStart } from '@/actions/hr'
import { Employee } from '@/types/hr'

interface ProbationReviewModalProps {
  open: boolean
  employee: Employee | null
  onClose: () => void
}

export default function ProbationReviewModal({ open, employee, onClose }: ProbationReviewModalProps) {
  const { message } = App.useApp()
  const [sending, setSending] = useState(false)

  const handleSend = async () => {
    if (!employee) return
    setSending(true)
    try {
      const r = await notifyProbationStart(employee.id)
      message.success(r.message || '已推送转正发起通知')
      onClose()
    } catch (e) { message.error(e instanceof Error ? e.message : '推送失败') }
    finally { setSending(false) }
  }

  return (
    <Modal title={`通知发起转正 — ${employee?.name || ''}`} open={open}
      onCancel={onClose}
      onOk={handleSend} okText="推送通知" confirmLoading={sending}>
      {employee && (
        <div className="text-xs text-gray-500 mb-3">
          {employee.department} · {employee.position} ｜ 入职 {employee.hire_date?.slice(0, 10)}
          {employee.computed_probation_end && ` ｜ 转正到期 ${employee.computed_probation_end.slice(0, 10)}`}
          {employee.is_key_position ? ' ｜ 重点岗位（须有安全考试合格记录）' : ''}
        </div>
      )}
      <div className="rounded-md border border-[var(--color-hairline)] p-3 text-xs text-gray-600 space-y-1">
        <div>推送后，员工在<b>飞书工作台 → 审批 → 发起申请</b>搜索「试用期员工转正申请」发起：</div>
        <div>① 填写个人总结（表单自动带姓名/部门/职务/安全考试情况）</div>
        <div>② 依次经直接上级、分管领导、部门经理、HR、部门总监审批</div>
        <div>③ 流转到「部门经理审批」时，部门经理会收到评估意见卡，意见归入员工档案</div>
        <div className="text-gray-400">审批进度实时同步到系统转正管理面板；办结后自动转正生效（建议延长的转人事处理）。</div>
      </div>
    </Modal>
  )
}
