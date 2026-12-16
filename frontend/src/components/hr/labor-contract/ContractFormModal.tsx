'use client'

// 合同表单弹窗：录入（mode=create）/ 编辑（edit）。
// 合同没有流转状态，续签的合同也在这里按「录入一份新合同」登记（签订次数放进这位员工的合同
// 时间线自动推算，可人工指定）；期限按合同上实际的起止日期填，不按次数硬算。

import { useRef, useState } from 'react'
import { App, Checkbox, DatePicker, Form, Input, Modal, Select } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import {
  createLaborContract,
  fetchContractEntryPreview,
  updateLaborContract,
} from '@/actions/hr'
import { seqLabel } from '@/lib/hr'
import type { ContractEntryPreview, LaborContract } from '@/types/hr'
import styles from './laborContract.module.css'

export type ContractFormMode = 'create' | 'edit'

interface Props {
  open: boolean
  mode: ContractFormMode
  contract?: LaborContract | null
  onClose: () => void
  /** 保存成功；带上后端返回的那份合同 */
  onSaved: (saved?: LaborContract) => void
}

interface FormValues {
  employee_option?: { value: string; label: string }
  /** 'auto' = 放进合同时间线自动推算；数字 = 人工指定 */
  seq_option?: 'auto' | number
  start_date?: Dayjs
  open_ended?: boolean
  end_date?: Dayjs
  sign_date?: Dayjs
  position?: string
  remark?: string
}

/** 可选的签订次数：到「已有份数 + 2」，至少到第 5 次 */
function seqOptions(existing: number): { value: number; label: string }[] {
  const top = Math.max(5, existing + 2)
  return Array.from({ length: top }, (_, index) => {
    const seqNo = index + 1
    return { value: seqNo, label: seqLabel(seqNo) }
  })
}

/** 弹窗里的「这份合同会是什么样」摘要 */
function FactStrip({ items }: { items: { label: string; value: string }[] }) {
  return (
    <div className={styles.factStrip}>
      {items.map((item) => (
        <div key={item.label} className={styles.fact}>
          <span className={styles.factLabel}>{item.label}</span>
          <span className={styles.factValue}>{item.value}</span>
        </div>
      ))}
    </div>
  )
}

const TITLE: Record<ContractFormMode, string> = { create: '录入劳动合同', edit: '编辑合同' }

export default function ContractFormModal(props: Props) {
  // 只在打开时挂载：表单实例随弹窗创建、销毁，每次打开读到的都是这份合同的最新值
  return props.open ? <ContractFormDialog {...props} /> : null
}

/** 弹窗本体（自带表单实例与录入推算状态） */
function ContractFormDialog({ open, mode, contract, onClose, onSaved }: Props) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [saving, setSaving] = useState(false)
  const isCreate = mode === 'create'

  // 员工下拉：录入时远程搜索在职员工（与提醒配置卡的口径一致）
  const [employeeOptions, setEmployeeOptions] = useState<{ value: string; label: string }[]>([])
  const [employeeSearching, setEmployeeSearching] = useState(false)

  // 录入预推：缺省签订次数 + 按规则算出的到期日（后端按入职日期、已有合同排时间线）
  const [preview, setPreview] = useState<ContractEntryPreview | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const previewSeqRef = useRef(0)
  // 上次自动填进表单的到期日：只有当前值仍等于它（或空着）才允许被新的推算结果覆盖
  const autoEndRef = useRef<string | null>(null)

  const seqOption = Form.useWatch('seq_option', form)
  const openEnded = Form.useWatch('open_ended', form) ?? false
  const chosenSeq = typeof seqOption === 'number' ? seqOption : null

  // 选人搜索序号：全模块唯一没守卫的远程搜索，慢响应晚归会把「李四」的
  // 输入框配上「张三」的候选，误选后合同录到错误员工名下
  const employeeSearchSeqRef = useRef(0)
  const searchEmployees = async (keyword: string) => {
    const seq = ++employeeSearchSeqRef.current
    setEmployeeSearching(true)
    try {
      const { fetchEmployeesAction } = await import('@/actions/hr')
      const d = await fetchEmployeesAction({
        status: '在职',
        keyword: keyword || undefined,
        page: 1,
        page_size: 20,
      })
      if (seq !== employeeSearchSeqRef.current) return
      setEmployeeOptions(
        d.data.map((e) => ({
          value: e.employee_number,
          label: `${e.name}（${e.employee_number || '-'}，${e.department || '-'}）`,
        })),
      )
    } catch { /* 静默：保留下拉里的上一次结果 */ }
    finally {
      if (seq === employeeSearchSeqRef.current) setEmployeeSearching(false)
    }
  }

  /** 换了员工或起始日就重新推算；到期日跟着推算结果走（人手动改过的不动） */
  const refreshPreview = async () => {
    if (!isCreate) return
    const values = form.getFieldsValue()
    const employeeNumber = values.employee_option?.value
    const start = values.start_date
    if (!employeeNumber || !start) {
      setPreview(null)
      return
    }
    const seq = ++previewSeqRef.current
    setPreviewLoading(true)
    try {
      const res = await fetchContractEntryPreview(employeeNumber, start.format('YYYY-MM-DD'))
      if (seq !== previewSeqRef.current) return
      setPreview(res.data)
      // 到期日还等于上次自动填的那个值（或空着）就换成新算的；人手动改过的不覆盖。
      // 只判断「有没有值」是不够的：改了起始日 / 换了员工后，旧自动值会留在表单里，
      // 摘要显示的是新算的到期日，两处不一致，保存下去就是错的日期。
      const current = form.getFieldValue('end_date') as Dayjs | undefined
      const currentText = current ? current.format('YYYY-MM-DD') : null
      if (!form.getFieldValue('open_ended') && (!currentText || currentText === autoEndRef.current)) {
        autoEndRef.current = res.data.end_date
        form.setFieldsValue({ end_date: res.data.end_date ? dayjs(res.data.end_date) : undefined })
      }
    } catch {
      if (seq === previewSeqRef.current) setPreview(null)
    } finally {
      if (seq === previewSeqRef.current) setPreviewLoading(false)
    }
  }

  const submit = async (values: FormValues) => {
    setSaving(true)
    let saved: LaborContract | undefined
    try {
      if (isCreate) {
        const r = await createLaborContract({
          employee_number: values.employee_option?.value || '',
          start_date: values.start_date!.format('YYYY-MM-DD'),
          end_date: values.open_ended || !values.end_date ? null : values.end_date.format('YYYY-MM-DD'),
          sign_date: values.sign_date ? values.sign_date.format('YYYY-MM-DD') : null,
          seq_no: typeof values.seq_option === 'number' ? values.seq_option : null,
          remark: values.remark?.trim() || null,
        })
        saved = r.data
      } else if (contract?.id) {
        const r = await updateLaborContract(contract.id, {
          seq_no: typeof values.seq_option === 'number' ? values.seq_option : (contract.seq_no ?? 1),
          start_date: values.start_date!.format('YYYY-MM-DD'),
          end_date: values.open_ended || !values.end_date ? null : values.end_date.format('YYYY-MM-DD'),
          sign_date: values.sign_date ? values.sign_date.format('YYYY-MM-DD') : null,
          position: values.position?.trim() || null,
          remark: values.remark?.trim() || null,
        })
        saved = r.data
      }
      message.success(isCreate ? '合同已录入' : '已保存')
      onSaved(saved)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  /** 校验失败把焦点交给第一个出错字段 */
  const handleOk = () => {
    form.validateFields()
      .then((v) => submit(v as FormValues))
      .catch(({ errorFields }) => {
        if (errorFields?.length) {
          form.scrollToField(errorFields[0].name, { focus: true, block: 'center', scrollMode: 'if-needed' })
        }
      })
  }

  const strip = chosenSeq != null
    ? [{ label: '签订次数', value: seqLabel(chosenSeq) }, { label: '合同期限', value: '按下面填的起止日期' }]
    : preview
      ? [
          { label: '签订次数', value: preview.seq_label },
          { label: '到期日', value: preview.end_date ?? '无固定期限（不设到期日）' },
          { label: '推算依据', value: preview.years_employed != null ? `司龄 ${preview.years_employed} 年` : '按已有合同排时间线' },
        ]
      : []

  return (
    <Modal
      open={open}
      title={contract ? `${TITLE[mode]}：${contract.name}` : TITLE[mode]}
      okText="保存"
      confirmLoading={saving}
      onCancel={onClose}
      onOk={handleOk}
    >
      <Form<FormValues>
        form={form}
        layout="vertical"
        initialValues={isCreate
          ? { seq_option: 'auto', open_ended: false }
          : {
              seq_option: contract?.seq_no ?? 1,
              start_date: contract?.start_date ? dayjs(contract.start_date) : undefined,
              open_ended: !contract?.end_date,
              end_date: contract?.end_date ? dayjs(contract.end_date) : undefined,
              sign_date: contract?.sign_date ? dayjs(contract.sign_date) : undefined,
              position: contract?.position || undefined,
              remark: contract?.remark || undefined,
            }}
        onValuesChange={(changed) => {
          if (isCreate && ('employee_option' in changed || 'start_date' in changed)) void refreshPreview()
          if ('open_ended' in changed && changed.open_ended) form.setFieldsValue({ end_date: undefined })
        }}
      >
        {isCreate && (
          <Form.Item
            name="employee_option"
            label="员工"
            rules={[{ required: true, message: '请选择员工' }]}
          >
            {/* labelInValue：表单值是 { value: 工号, label }，录入预推和提交都按 .value 取工号 */}
            <Select
              showSearch
              labelInValue
              filterOption={false}
              options={employeeOptions}
              loading={employeeSearching}
              placeholder="输入姓名 / 工号搜索在职员工"
              onSearch={(v) => void searchEmployees(v)}
              onOpenChange={(o) => { if (o && employeeOptions.length === 0) void searchEmployees('') }}
              notFoundContent={employeeSearching ? '搜索中…' : undefined}
            />
          </Form.Item>
        )}

        <Form.Item
          name="seq_option"
          label="签订次数"
          extra={isCreate ? '缺省把这份合同放进员工的合同时间线自动推算；非标准履历可人工指定' : undefined}
        >
          <Select
            loading={previewLoading}
            options={[
              ...(isCreate ? [{ value: 'auto' as const, label: preview ? `自动推算（${preview.seq_label}）` : '自动推算' }] : []),
              ...seqOptions(preview?.existing_contracts ?? 0),
            ]}
          />
        </Form.Item>

        {strip.length > 0 && <FactStrip items={strip} />}

        <Form.Item
          name="start_date"
          label="合同起始日"
          rules={[{ required: true, message: '请选择起始日' }]}
        >
          <DatePicker style={{ width: '100%' }} />
        </Form.Item>

        <div className={styles.inlineFields}>
          <Form.Item
            name="end_date"
            label="到期日"
            required={!openEnded}
            className={styles.fieldGrow}
            dependencies={['open_ended', 'start_date']}
            rules={[{
              validator: (_, value: Dayjs | undefined) => {
                if (openEnded) return Promise.resolve()
                if (!value) return Promise.reject(new Error('请选择到期日；无固定期限的请勾选右侧'))
                const start = form.getFieldValue('start_date') as Dayjs | undefined
                if (start && !value.isAfter(start)) return Promise.reject(new Error('到期日应晚于起始日'))
                return Promise.resolve()
              },
            }]}
          >
            <DatePicker style={{ width: '100%' }} disabled={openEnded} placeholder={openEnded ? '无固定期限' : '按合同上写的到期日填写'} />
          </Form.Item>
          <Form.Item name="open_ended" valuePropName="checked" label="&nbsp;" colon={false}>
            <Checkbox>无固定期限</Checkbox>
          </Form.Item>
        </div>

        <Form.Item name="sign_date" label="签订日（选填）">
          <DatePicker style={{ width: '100%' }} />
        </Form.Item>

        {!isCreate && (
          <Form.Item name="position" label="岗位（快照）">
            <Input maxLength={64} />
          </Form.Item>
        )}

        <Form.Item name="remark" label="备注" className="mb-0">
          <Input.TextArea rows={2} maxLength={500} placeholder="选填" />
        </Form.Item>
      </Form>
    </Modal>
  )
}
