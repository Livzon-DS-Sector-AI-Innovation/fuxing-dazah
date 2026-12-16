'use client'

// 转正发起通知弹窗：转正申请由员工本人在飞书审批里发起，
// HR 从这里推送提醒卡片给待转正员工（含发起入口说明）。
// 从名册拆出；syncMode 下仍开放——推送通知不改写本地档案。
// 转正申请与审批都在飞书里办：平台不跟踪审批进度，也不在办结后改员工状态。

import { useState } from 'react'
import { App, Modal } from 'antd'
import { notifyProbationStart } from '@/actions/hr'
import type { Employee } from '@/types/hr'
import styles from './employee.module.css'

interface ProbationReviewModalProps {
  open: boolean
  employee: Employee | null
  onClose: () => void
}

const STEPS = [
  '在飞书工作台进入「审批 → 发起申请」，搜索「试用期员工转正申请」，填写个人总结（表单自动带出姓名、部门、职务、安全考试情况）。',
  '依次经直接上级、分管领导、部门经理、HR、部门总监审批。',
]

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
    } catch (e) {
      message.error(e instanceof Error ? e.message : '推送失败')
    } finally {
      setSending(false)
    }
  }

  return (
    <Modal
      title="通知发起转正"
      open={open}
      onCancel={onClose}
      onOk={handleSend}
      okText="推送通知"
      cancelText="取消"
      confirmLoading={sending}
      width={520}
    >
      {employee && (
        <p className="mt-0 text-[14px] text-[var(--color-slate)]">
          将给 <b className="text-[var(--color-ink)]">{employee.name}</b>（{employee.department}
          {employee.position ? ` / ${employee.position}` : ''}）飞书私发一张「请发起转正申请」的提醒卡片。
          {employee.computed_probation_end && <>转正到期日 {employee.computed_probation_end.slice(0, 10)}。</>}
          {employee.is_key_position && '这是重点岗位，须先有安全考试合格记录。'}
        </p>
      )}
      <ol className={styles.steps}>
        {STEPS.map((text, i) => (
          <li key={text} className={styles.step}>
            <span className={styles.stepNo} aria-hidden="true">{i + 1}</span>
            <span>{text}</span>
          </li>
        ))}
      </ol>
      <p className={`${styles.callout} mt-4 mb-0`}>
        审批在飞书里办；办结后请到多维表格的员工信息表更新「员工性质」，系统每日同步后员工状态随之更新。
      </p>
    </Modal>
  )
}
