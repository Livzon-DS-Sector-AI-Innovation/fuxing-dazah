'use client'

// SOP 培训二级表：给一条二级表记录选「自定义分类」和「分类人员」。
// 选人交互抽在 ClassificationPeoplePicker（与厂级二级转训「按分类拉人」共用）：
// 分类仅本人创建的可见，可多选；选分类后跨部门联动带出并集人员并默认全选，
// 已保存过人员的记录不覆盖；picker 的 personnel 即最终名单。
// 每次打开由父组件换 key 整体重挂，选中值直接用 useState 初始化，不用 effect 复位。

import { useState } from 'react'
import { App, Modal } from 'antd'
import ClassificationPeoplePicker, {
  type ClassificationPeopleValue,
} from '@/components/hr/ClassificationPeoplePicker'
import { fetchSopClassifications, fetchSopPersonnel, updateSopTrainingEntry } from '@/actions/hr'
import { useUnsavedConfirm } from '@/hooks/hr'
import type { SopTrainingEntry } from '@/types/hr'
import { splitSopEntryClassifications } from './cells'

interface SopEntryPersonnelModalProps {
  open: boolean
  entry: SopTrainingEntry | null
  onClose: () => void
  onSaved: () => void
}

export default function SopEntryPersonnelModal({
  open,
  entry,
  onClose,
  onSaved,
}: SopEntryPersonnelModalProps) {
  const { message } = App.useApp()
  const [pickerValue, setPickerValue] = useState<ClassificationPeopleValue>(() => ({
    classifications: splitSopEntryClassifications(entry?.classification),
    personnel: entry?.personnel || [],
  }))
  const [peopleLoading, setPeopleLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)

  // 只在弹窗打开且确有改动时拦，放弃/保存后复位 dirty：组件关闭后仍挂着，
  // 不复位的话之后每次刷新都会被 beforeunload 的「离开站点？」拦住
  const guardClose = useUnsavedConfirm(dirty && open, () => {
    setDirty(false)
    onClose()
  }, {
    content: '分类和人员的选择还没保存，关闭后会丢失，确定放弃吗？',
  })

  const handlePickerChange = (v: ClassificationPeopleValue) => {
    setPickerValue(v)
    setDirty(true)
  }

  const handleOk = async () => {
    if (!entry) return
    if (peopleLoading) return // 人员还在加载时保存会把已选人员清空
    if (!pickerValue.personnel.length) {
      message.warning('请选择人员')
      return
    }
    setSaving(true)
    try {
      await updateSopTrainingEntry(entry.id, {
        classification: pickerValue.classifications.join('；'),
        personnel: pickerValue.personnel,
      })
      message.success('已保存')
      setDirty(false)
      onSaved()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title={
        <span className="flex items-baseline gap-3">
          分类人员
          <span className="text-[13px] font-normal text-[var(--color-steel)]">{entry?.department}</span>
        </span>
      }
      open={open}
      onCancel={guardClose}
      onOk={() => { void handleOk() }}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      // 人员还在加载时保存会把已选人员清空
      okButtonProps={{ disabled: peopleLoading }}
      width={640}
      destroyOnHidden
      mask={{ closable: false }}
    >
      <div className="mt-2">
        <ClassificationPeoplePicker
          value={pickerValue}
          onChange={handlePickerChange}
          savedPeople={entry?.personnel}
          fetchOptions={() => fetchSopClassifications().then((r) => r.data)}
          fetchPeople={(cls) => fetchSopPersonnel(cls).then((r) => r.data)}
          onLoadingChange={setPeopleLoading}
        />
      </div>
    </Modal>
  )
}
