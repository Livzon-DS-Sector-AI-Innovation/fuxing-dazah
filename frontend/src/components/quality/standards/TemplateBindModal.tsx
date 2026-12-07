'use client'

import { useState } from 'react'
import { App, Modal, Select, Typography } from 'antd'
import { bindTemplate, fetchTemplatePaths, unbindDocCoaBinding } from '@/actions/quality'
import { useQualityMutation, useQualityQuery } from '@/hooks/quality'
import { templateSimilarityScore } from '@/lib/quality'
import type { StandardDocument } from '@/types/quality'

interface TemplateBindModalProps {
  /** 要绑定模板的标准文档；null 表示关闭。调用方按文档 id 设 key，每次打开重新初始化已选值 */
  doc: StandardDocument | null
  onClose: () => void
}

/** 把标准文档绑定到一份 COA 模板（一份 COA 唯一绑定一份 SOP）；选「（不绑定模板）」即解绑。 */
export function TemplateBindModal({ doc, onClose }: TemplateBindModalProps) {
  const { message } = App.useApp()
  const [value, setValue] = useState(doc?.coa_binding?.template_path ?? undefined)
  // 先取出 id 再进闭包：React Compiler 会把闭包里 doc!.id 的属性访问当成 memo 依赖，doc 为 null 时会直接抛错
  const docId = doc?.id
  const currentPath = doc?.coa_binding?.template_path ?? undefined
  // 模板列表在本弹窗里取：失败不阻塞弹窗（选项为空也能完成解绑 / 保留）
  const templates = useQualityQuery(['quality', 'templates', 'paths'], () => fetchTemplatePaths(), { enabled: !!docId })
  const bind = useQualityMutation(
    (v: { templatePath: string; description?: string }) => {
      if (!docId) throw new Error('未选择标准文档')
      return bindTemplate(v.templatePath, docId, true, v.description)
    },
    { invalidate: [['quality', 'standards']] },
  )
  const unbind = useQualityMutation(
    async () => {
      if (!docId) throw new Error('未选择标准文档')
      return unbindDocCoaBinding(docId)
    },
    { invalidate: [['quality', 'standards']] },
  )

  const handleOk = () => {
    // 无变化直接关闭：此前「不改直接保存」会删除该文档全部绑定只重建一条
    if (value === currentPath) {
      onClose()
      return
    }
    if (value) {
      bind.mutate(
        { templatePath: value, description: doc?.coa_binding?.description ?? undefined },
        { onSuccess: () => { message.success('模板绑定已保存'); onClose() } },
      )
    } else {
      unbind.mutate(undefined, { onSuccess: () => { message.success('已解绑'); onClose() } })
    }
  }

  const docNo = doc?.file_no ?? ''
  const options = (templates.data?.data ?? [])
    .map((x) => ({ p: x.path, s: doc ? templateSimilarityScore(doc, x.path) : 0, owner: x.bound_sop_no }))
    .sort((a, b) => b.s - a.s)
    .map((x) => ({
      label: `${x.p}${x.owner && x.owner !== docNo ? `（已绑定：${x.owner}）` : ''}${x.s > 0 ? '（号码相近）' : ''}`,
      value: x.p,
    }))

  return (
    <Modal
      title={doc ? `绑定 COA 模板 —— ${doc.product_code || ''}（${doc.file_no}）` : '绑定 COA 模板'}
      open={!!doc}
      onCancel={onClose}
      onOk={handleOk}
      okText="保存"
      width={560}
      confirmLoading={bind.isPending || unbind.isPending}
    >
      <div className="mt-4 space-y-3">
        <Typography.Text type="secondary">
          模板号码与 SOP 号码相近的自动排在前面；请先在「报告模板」页上传模板，再回到这里绑定。
        </Typography.Text>
        <Select
          showSearch
          style={{ width: '100%' }}
          placeholder="选择模板路径"
          value={value}
          onChange={setValue}
          loading={templates.isFetching}
          options={[{ label: '（不绑定模板）', value: '' }, ...options]}
        />
      </div>
    </Modal>
  )
}
