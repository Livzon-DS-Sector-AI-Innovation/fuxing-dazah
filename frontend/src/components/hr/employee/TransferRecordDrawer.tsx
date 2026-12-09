'use client'

// 异动记录抽屉：历史异动时间线 + 登记新异动（部门与岗位联动）。挂在名册行内「异动记录」。
// 仅在未启用多维表格同步时出现（同步模式下档案在飞书维护，这里不改写）。

import { useEffect, useState } from 'react'
import { App, Button, DatePicker, Drawer, Empty, Form, Input, Select, Timeline } from 'antd'
import type { Dayjs } from 'dayjs'
import { createTransfer, fetchTransfers } from '@/actions/hr'
import type { Employee, EmployeeTransfer } from '@/types/hr'
import { useHrDepartments, useHrPositions } from '@/hooks/hr'
import styles from './employee.module.css'

interface TransferRecordDrawerProps {
  open: boolean
  employee: Employee | null
  onClose: () => void
}

interface TransferFormValues {
  transfer_type: string
  effective_date: Dayjs
  from_department?: string
  to_department?: string
  from_position?: string
  to_position?: string
  reason?: string
}

const TRANSFER_TYPES = [
  { label: '晋升', value: '晋升' },
  { label: '转岗', value: '转岗' },
  { label: '产假复岗', value: '产假复岗' },
]

export default function TransferRecordDrawer({ open, employee, onClose }: TransferRecordDrawerProps) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  const [transfers, setTransfers] = useState<EmployeeTransfer[]>([])
  const [saving, setSaving] = useState(false)
  const watchedFromDept = Form.useWatch('from_department', form)
  const watchedToDept = Form.useWatch('to_department', form)
  const { departments } = useHrDepartments({ pageSize: 200 })
  const { positionsByDept } = useHrPositions()

  const deptOptions = departments.map((d) => ({ label: d.name, value: d.name }))

  // 某部门下的职位（该部门岗位在前，其余岗位兜底可选）
  const getPositions = (dept: string | undefined) => {
    const deptPositions = (dept && positionsByDept[dept]) ? positionsByDept[dept] : []
    const all = [...deptPositions]
    Object.values(positionsByDept).forEach((arr) => arr.forEach((p) => { if (!all.includes(p)) all.push(p) }))
    return all.map((p) => ({ label: p, value: p }))
  }

  // 打开时重置表单、自动填入当前部门/岗位，并拉取该员工的异动记录
  useEffect(() => {
    if (!open || !employee) return
    form.resetFields()
    form.setFieldsValue({
      from_department: employee.department || undefined,
      from_position: employee.position || undefined,
    })
    fetchTransfers({ employee_id: employee.id, page_size: 50 })
      .then((d) => setTransfers(d.data || []))
      .catch(() => setTransfers([]))
  }, [open, employee, form])

  // 换部门后若已选岗位不在新部门编制内则清掉，避免提交非法组合
  const handleDeptChange = (deptField: string, value: string) => {
    const posField = deptField === 'from_department' ? 'from_position' : 'to_position'
    const currentPos = form.getFieldValue(posField)
    if (currentPos && positionsByDept[value] && !positionsByDept[value].includes(currentPos)) {
      form.setFieldValue(posField, undefined)
    }
  }

  const handleCreate = async () => {
    let values: TransferFormValues
    try {
      values = await form.validateFields()
    } catch {
      return // 校验失败只走表单行内提示
    }
    setSaving(true)
    try {
      await createTransfer({
        employee_id: employee!.id,
        transfer_type: values.transfer_type,
        from_department: values.from_department || null,
        to_department: values.to_department || null,
        from_position: values.from_position || null,
        to_position: values.to_position || null,
        effective_date: values.effective_date.format('YYYY-MM-DD'),
        reason: values.reason || null,
      })
      message.success('异动记录已添加')
      form.resetFields()
      const d = await fetchTransfers({ employee_id: employee!.id, page_size: 50 })
      setTransfers(d.data || [])
    } catch (err) {
      message.error(err instanceof Error ? err.message : '添加失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Drawer
      title={employee ? `${employee.name}的异动记录` : '异动记录'}
      size={560}
      open={open}
      onClose={onClose}
      footer={(
        <div className="flex items-center justify-between gap-3">
          <span className="text-[13px] text-[var(--color-steel)]">共 {transfers.length} 条记录</span>
          <Button type="primary" loading={saving} onClick={handleCreate}>添加异动</Button>
        </div>
      )}
    >
      {transfers.length > 0 ? (
        <Timeline
          items={transfers.map((t) => ({
            color: t.transfer_type === '晋升' ? 'green' : t.transfer_type === '降职' ? 'red' : 'blue',
            content: (
              <>
                <div className="font-medium text-[var(--color-ink)]">
                  {t.transfer_type}
                  <span className="ml-2 font-normal text-[var(--color-slate)]">
                    {t.from_department || '—'} → {t.to_department || '—'}
                  </span>
                </div>
                <div className="text-[13px] text-[var(--color-steel)]">
                  {t.from_position || '—'} → {t.to_position || '—'}，{t.effective_date} 生效
                </div>
                {t.reason && <div className="text-[12px] text-[var(--color-steel)]">原因：{t.reason}</div>}
              </>
            ),
          }))}
        />
      ) : (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有异动记录" className={styles.emptyBlock} />
      )}

      <div className={styles.sectionDivider} />

      <h3 className={styles.sectionTitle}>登记异动</h3>
      <Form form={form} layout="vertical" className={styles.formGrid}>
        <Form.Item name="transfer_type" label="异动类型" rules={[{ required: true, message: '请选择异动类型' }]}>
          <Select options={TRANSFER_TYPES} />
        </Form.Item>
        <Form.Item name="effective_date" label="生效日期" rules={[{ required: true, message: '请选择生效日期' }]}>
          <DatePicker className="w-full" />
        </Form.Item>
        <Form.Item label="部门" className={styles.formSpan2}>
          <div className={styles.inlinePair}>
            <Form.Item name="from_department" noStyle>
              <Select
                showSearch
                allowClear
                optionFilterProp="label"
                placeholder="原部门"
                aria-label="原部门"
                options={deptOptions}
                onChange={(v) => handleDeptChange('from_department', v)}
              />
            </Form.Item>
            <span className={styles.inlineArrow} aria-hidden="true">→</span>
            <Form.Item name="to_department" noStyle>
              <Select
                showSearch
                allowClear
                optionFilterProp="label"
                placeholder="新部门"
                aria-label="新部门"
                options={deptOptions}
                onChange={(v) => handleDeptChange('to_department', v)}
              />
            </Form.Item>
          </div>
        </Form.Item>
        <Form.Item label="岗位" className={styles.formSpan2}>
          <div className={styles.inlinePair}>
            <Form.Item name="from_position" noStyle>
              <Select showSearch allowClear optionFilterProp="label" placeholder="原岗位" aria-label="原岗位" options={getPositions(watchedFromDept)} />
            </Form.Item>
            <span className={styles.inlineArrow} aria-hidden="true">→</span>
            <Form.Item name="to_position" noStyle>
              <Select showSearch allowClear optionFilterProp="label" placeholder="新岗位" aria-label="新岗位" options={getPositions(watchedToDept)} />
            </Form.Item>
          </div>
        </Form.Item>
        <Form.Item name="reason" label="异动原因" className={styles.formSpan2}>
          <Input.TextArea rows={2} maxLength={200} placeholder="选填" />
        </Form.Item>
      </Form>
    </Drawer>
  )
}
