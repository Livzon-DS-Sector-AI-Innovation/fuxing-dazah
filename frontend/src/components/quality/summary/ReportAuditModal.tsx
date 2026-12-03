'use client'

import { useState } from 'react'
import { App, Button, Input, Modal, Space, Typography } from 'antd'
import { EyeOutlined } from '@ant-design/icons'
import { useRouter } from 'next/navigation'
import { auditReport, fetchReportConsistency } from '@/actions/quality'
import { useQualityMutation, useQualityQuery } from '@/hooks/quality'
import { getErrMsg } from '@/lib/quality'
import type { ReportRecord } from '@/types/quality'
import { ReportConsistencyPanel } from './ReportConsistencyPanel'

interface ReportAuditModalProps {
  /** 要审核的报告单；null 表示关闭。调用方按报告 id + 打开状态设 key，让每次打开都是干净的备注框 */
  report: ReportRecord | null
  onClose: () => void
  onPreview: (report: ReportRecord) => void
}

/** 报告单审核：先看一致性校验，再「通过」或「退回」（退回请填原因）。 */
export function ReportAuditModal({ report, onClose, onPreview }: ReportAuditModalProps) {
  const router = useRouter()
  const { message } = App.useApp()
  const [comment, setComment] = useState('')
  // 先取出 id 再进闭包：React Compiler 会把闭包里 report!.id 的属性访问当成 memo 依赖，report 为 null 时会直接抛错
  const reportId = report?.id
  // 一致性校验失败不弹提示：只是少一块参考信息，不阻塞审核
  const consistency = useQualityQuery(
    ['quality', 'reports', 'consistency', reportId],
    () => fetchReportConsistency(reportId ?? ''),
    { enabled: !!reportId, silent: true },
  )
  const audit = useQualityMutation(
    async (v: { action: 'approve' | 'reject'; comment?: string }) => {
      if (!reportId) throw new Error('未选择报告单')
      return auditReport(reportId, v.action, v.comment)
    },
    { invalidate: [['quality', 'reports']], silent: true },
  )

  const submit = (action: 'approve' | 'reject') => {
    audit.mutate({ action, comment: comment || undefined }, {
      onSuccess: () => {
        message.success(action === 'approve' ? '审核已通过' : '报告单已退回')
        onClose()
      },
      onError: (err) => { message.error(getErrMsg(err) || '审核提交失败') },
    })
  }

  return (
    <Modal
      title={`报告单审核（${report?.serial_no ?? ''}｜批号 ${report?.batch_number ?? ''}）`}
      open={!!report}
      onCancel={onClose}
      footer={[
        <Button key="cancel" onClick={onClose}>取消</Button>,
        <Button key="reject" danger loading={audit.isPending} onClick={() => submit('reject')}>退回</Button>,
        <Button key="approve" type="primary" loading={audit.isPending} onClick={() => submit('approve')}>通过</Button>,
      ]}
    >
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Typography.Text type="secondary">
          审核前请先在任务详情比对原始证据（计算表/图谱）；可先点「预览」查看报告单内容。
        </Typography.Text>
        <Space>
          <Button size="small" icon={<EyeOutlined />} onClick={() => report && onPreview(report)}>
            预览报告单
          </Button>
          {report?.test_task_id && (
            <Button size="small" onClick={() => router.push(`/quality/task/${report.test_task_id}`)}>
              打开任务原始证据
            </Button>
          )}
        </Space>
        {consistency.data?.data && <ReportConsistencyPanel consistency={consistency.data.data} />}
        <Input.TextArea
          rows={3}
          placeholder="审核备注（退回时请填写原因）"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
        />
      </Space>
    </Modal>
  )
}
