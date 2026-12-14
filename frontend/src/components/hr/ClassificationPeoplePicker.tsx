'use client'

// 按员工分类标签选人：SOP 二级表「分类人员」与厂级二级转训「按分类拉人（分批次转训）」共用。
// 分类 = 本人创建的员工分类（清单 + 打过的标签，仅本人可见、跨部门联动）；
// 选分类后自动带出所选分类并集的人员并默认全选，可再增减。
// 作为受控组件（value/onChange）设计，可直接放进 antd Form.Item；
// onChange 吐出的 personnel 恒为「最终名单」：当前分类人员里勾选的 + 已保存但已不在
// 分类人员里仍被勾选的（与 SOP 弹窗原保存口径一致）。

import { useEffect, useMemo, useState } from 'react'
import { App, Button, Select } from 'antd'
import type { SopPersonnelOption } from '@/types/hr'

export interface ClassificationPeopleValue {
  classifications: string[]
  /** 最终选中的人员；空分类+空人员 = 未选择 */
  personnel: { employee_number: string; name: string }[]
}

const LINK_BUTTON_STYLE = { height: 'auto', lineHeight: 'inherit', padding: '0 4px' }

interface ClassificationPeoplePickerProps {
  value: ClassificationPeopleValue
  onChange: (v: ClassificationPeopleValue) => void
  /** 之前已保存/已选的人员（不在当前分类人员里也显示出来供勾选），不会被动覆盖 */
  savedPeople?: { employee_number: string; name: string }[]
  /** 分类选项（本人创建的分类与人数） */
  fetchOptions: () => Promise<{ tag_name: string; count: number }[]>
  /** 按分类拉人（多分类并集） */
  fetchPeople: (classifications: string[]) => Promise<SopPersonnelOption[]>
  classificationPlaceholder?: string
  personnelPlaceholder?: string
  disabled?: boolean
  /** 按分类拉人进行中（父组件可用来禁保存：加载中保存会把已选人员清空） */
  onLoadingChange?: (loading: boolean) => void
}

export default function ClassificationPeoplePicker({
  value, onChange, savedPeople, fetchOptions, fetchPeople,
  classificationPlaceholder = '选择分类（可多选），自动带出人员',
  personnelPlaceholder, disabled, onLoadingChange,
}: ClassificationPeoplePickerProps) {
  const { message } = App.useApp()
  const [classOptions, setClassOptions] = useState<{ label: string; value: string }[]>([])
  const [peopleOptions, setPeopleOptions] = useState<SopPersonnelOption[]>([])
  const [loading, setLoading] = useState(false)

  // 已保存、但已不在该分类当前人员里的名字也要能显示出来，不能只剩工号
  const personSelectOptions = useMemo(() => {
    const seen = new Set(peopleOptions.map((p) => p.employee_number))
    const saved = (savedPeople || [])
      .filter((p) => !seen.has(p.employee_number))
      .map((p) => ({ ...p, position: '', status: '' }))
    return [...peopleOptions, ...saved].map((p) => ({
      value: p.employee_number,
      label: `${p.name}（${p.employee_number}${p.position ? ` / ${p.position}` : ''}）`,
    }))
  }, [peopleOptions, savedPeople])

  const saved = savedPeople || []

  /** 把勾选的工号集合换算成最终名单（当前分类人员的名字优先，旧保存的人兜底） */
  const toPersonnel = (numbers: string[]) => {
    const selected = new Set(numbers)
    const inOptions = new Set(peopleOptions.map((p) => p.employee_number))
    return [
      ...peopleOptions
        .filter((p) => selected.has(p.employee_number))
        .map(({ employee_number, name }) => ({ employee_number, name })),
      ...saved.filter(
        (p) => selected.has(p.employee_number) && !inOptions.has(p.employee_number),
      ),
    ]
  }

  const loadPeople = async (classifications: string[]) => {
    try {
      return await fetchPeople(classifications)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '获取分类人员失败')
      return []
    }
  }

  const setBusy = (busy: boolean) => {
    setLoading(busy)
    onLoadingChange?.(busy)
  }

  // 打开即加载分类选项；已选过分类且还没带出人员时按分类默认全选（换人打开由父组件换 key 重挂）
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const options = await fetchOptions().catch(() => null)
      if (cancelled) return
      setClassOptions(
        (options || []).map((c) => ({ label: `${c.tag_name}（${c.count}人）`, value: c.tag_name })),
      )
      if (value.classifications.length && !value.personnel.length) {
        setBusy(true)
        const people = await loadPeople(value.classifications)
        if (cancelled) return
        setPeopleOptions(people)
        setBusy(false)
        if (people.length) onChange({ classifications: value.classifications, personnel: people })
      }
    })()
    return () => { cancelled = true }
    // 只在挂载时加载一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleClassificationChange = async (values: string[]) => {
    setPeopleOptions([])
    if (!values.length) {
      onChange({ classifications: [], personnel: [] })
      return
    }
    setBusy(true)
    try {
      const people = await loadPeople(values)
      setPeopleOptions(people)
      // 默认全选所选分类的并集人员，可自由调整
      onChange({ classifications: values, personnel: people })
    } finally {
      setBusy(false)
    }
  }

  const handlePersonnelChange = (numbers: string[]) => {
    onChange({ classifications: value.classifications, personnel: toPersonnel(numbers) })
  }

  return (
    <>
      <Select
        allowClear
        disabled={disabled}
        mode="multiple"
        showSearch
        optionFilterProp="label"
        style={{ width: '100%' }}
        placeholder={classificationPlaceholder}
        options={classOptions}
        value={value.classifications}
        onChange={(v) => { void handleClassificationChange(v as string[]) }}
      />
      <Select
        allowClear
        disabled={disabled}
        mode="multiple"
        showSearch
        optionFilterProp="label"
        style={{ width: '100%', marginTop: 8 }}
        maxTagCount="responsive"
        placeholder={personnelPlaceholder || (value.classifications.length ? '选择人员' : '请先选择分类')}
        loading={loading}
        options={personSelectOptions}
        value={value.personnel.map((p) => p.employee_number)}
        onChange={(v) => handlePersonnelChange(v as string[])}
        notFoundContent={loading ? '加载中…' : undefined}
      />
      {peopleOptions.length > 0 && (
        <div style={{ marginTop: 4 }}>
          已选 <b>{value.personnel.length}</b> / {peopleOptions.length} 人
          <Button
            type="link"
            size="small"
            style={LINK_BUTTON_STYLE}
            disabled={disabled || loading}
            onClick={() =>
              onChange({ classifications: value.classifications, personnel: peopleOptions })}
          >
            全选
          </Button>
          <Button
            type="link"
            size="small"
            style={LINK_BUTTON_STYLE}
            disabled={disabled || loading}
            onClick={() => onChange({ classifications: value.classifications, personnel: [] })}
          >
            清空
          </Button>
        </div>
      )}
    </>
  )
}
