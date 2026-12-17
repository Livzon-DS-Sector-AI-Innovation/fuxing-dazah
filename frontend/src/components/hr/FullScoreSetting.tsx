'use client'

// 问答实操记录表的「满分设置」（12-16 用户）：生成材料的弹窗里选人，选中的人在这套材料的问答实操记录表上
// 恒为满分、算进优秀人数、不参与随机——优秀配额先分给他们，剩下的名额才在其余人里随机。
// 只能从本场记录表的受训人里选。名单存在后端（厂级批次/场次、SOP 登记记录/条目），保存不改已定稿的
// 成绩，下一次出记录表 / 写台账按新名单重新定稿。厂级一级/二级、SOP 总表/二级表四个生成材料弹窗共用。

import { useState } from 'react'
import { Alert, App, Button, Checkbox, Empty, Input, Modal, Space, Tag, Typography } from 'antd'
import { SearchOutlined, UserOutlined } from '@ant-design/icons'

const { Text } = Typography

export interface FullScorePerson {
  name: string
  employee_number?: string
}

interface FullScorePickerModalProps {
  candidates: FullScorePerson[]
  /** 打开时的已选名单：每次打开重新挂载，直接当初值，不用 effect 复位 */
  initial: string[]
  onClose: () => void
  /** 保存（传全量名单，空数组=清除）；抛错=保存失败，弹窗不关 */
  onSave: (names: string[]) => Promise<void>
}

/** 选人弹窗：搜索框 + 复选列表。名单长的（一级名单上百人）比多选下拉好翻、勾了谁一目了然 */
function FullScorePickerModal({ candidates, initial, onClose, onSave }: FullScorePickerModalProps) {
  const { message } = App.useApp()
  const [selected, setSelected] = useState<string[]>(initial)
  const [keyword, setKeyword] = useState('')
  const [saving, setSaving] = useState(false)

  // 成绩按姓名记，同名的人在记录表上也是一行：候选按姓名去重，免得两个同名勾一个动两个
  const people = candidates.filter(
    (p, i) => candidates.findIndex((q) => q.name === p.name) === i,
  )
  const kw = keyword.trim()
  const shown = kw
    ? people.filter((p) => p.name.includes(kw) || (p.employee_number || '').includes(kw))
    : people
  const checked = new Set(selected)

  const toggle = (name: string, value: boolean) => {
    setSelected((prev) => (value ? [...prev, name] : prev.filter((n) => n !== name)))
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      await onSave(selected)
      message.success(selected.length ? `已设置 ${selected.length} 人恒满分` : '已清空满分名单')
      onClose()
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '保存满分名单失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title="满分设置"
      open
      onCancel={onClose}
      width={560}
      mask={{ closable: false }}
      destroyOnHidden
      footer={
        <Space>
          <Button disabled={saving || selected.length === 0} onClick={() => setSelected([])}>清空</Button>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={() => { void handleSave() }}>保存</Button>
        </Space>
      }
    >
      <Alert
        type="info"
        showIcon
        title="选中的问答实操记录表上恒为满分、计入优秀人数，不参与随机；其余人按比例随机。"
        style={{ marginBottom: 12 }}
      />
      <Input
        allowClear
        prefix={<SearchOutlined className="text-gray-400" />}
        placeholder="搜索姓名 / 工号"
        value={keyword}
        onChange={(e) => setKeyword(e.target.value)}
        style={{ marginBottom: 8 }}
      />
      <div className="border rounded-lg max-h-72 overflow-y-auto px-3 py-2">
        {shown.length > 0 ? (
          <div className="flex flex-col gap-2">
            {shown.map((p) => (
              <Checkbox
                key={p.name}
                checked={checked.has(p.name)}
                onChange={(e) => toggle(p.name, e.target.checked)}
              >
                {p.name}
                {p.employee_number && (
                  <span className="ml-2 text-xs text-gray-400">{p.employee_number}</span>
                )}
              </Checkbox>
            ))}
          </div>
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={kw ? '没有匹配的人' : '本场还没有受训人员'} />
        )}
      </div>
      <div className="mt-2 text-xs text-gray-500">
        已选 <b className="text-gray-700">{selected.length}</b> 人
        {selected.length > 0 && `：${selected.join('、')}`}
      </div>
    </Modal>
  )
}

interface FullScoreSettingProps {
  /** 本场问答记录表上的受训人（只能从这里选） */
  candidates: FullScorePerson[]
  /** 已设的满分名单 */
  value: string[]
  /** 保存（传全量名单，空数组=清除） */
  onSave: (names: string[]) => Promise<void>
  /**
   * 能不能改。保存满分名单要培训管理权限，而生成材料的弹窗只要有培训文档权限就能打开——
   * 没权限的人只看名单（不出选人按钮），免得选完人点保存才吃 403。缺省可改
   */
  canEdit?: boolean
}

/** 「满分设置」条：已设的人 + 选人按钮。放在生成材料弹窗的考核材料区，考核方式是问答时才渲染 */
export default function FullScoreSetting({ candidates, value, onSave, canEdit = true }: FullScoreSettingProps) {
  // 选人弹窗：每次打开换 key 重新挂载，带入当前已设的名单
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerSeq, setPickerSeq] = useState(0)

  // 名单刷新后已不在名单上的人不再显示（后端出分时同样只认名单上的人）
  const known = new Set(candidates.map((p) => p.name))
  const active = value.filter((n) => known.has(n))

  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2 flex-wrap">
        <Text type="secondary">满分设置</Text>
        {active.length > 0 ? (
          <span className="flex items-center gap-1 flex-wrap">
            {active.map((name) => <Tag key={name} color="gold">{name}</Tag>)}
          </span>
        ) : (
          <Text type="secondary">未设置</Text>
        )}
        {canEdit && (
          <Button
            size="small"
            icon={<UserOutlined />}
            onClick={() => { setPickerSeq((n) => n + 1); setPickerOpen(true) }}
          >
            {active.length > 0 ? '调整' : '选择人员'}
          </Button>
        )}
      </div>
      <Text type="secondary" className="text-xs">
        {canEdit
          ? '选中的问答实操记录表上恒为满分、计入优秀人数，不参与随机；改了之后下一次生成材料按新名单重新定稿。'
          : '选中的问答实操记录表上恒为满分、计入优秀人数，不参与随机；满分名单由培训管理员设置。'}
      </Text>
      {canEdit && pickerOpen && (
        <FullScorePickerModal
          key={`full-score-picker-${pickerSeq}`}
          candidates={candidates}
          initial={active}
          onClose={() => setPickerOpen(false)}
          onSave={onSave}
        />
      )}
    </div>
  )
}
