'use client'

// 新增 / 编辑员工表单（弹窗 + 五个分区页签）。员工档案页和入职台账「新建入职」共用，入参不变。
// 布局按业务填写顺序分区：身份 → 任职 → 个人与证件 → 联系人 → 教育 → 合同与离职。
// 只重排界面：字段、校验规则、提交口径都不变。

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { App, Button, DatePicker, Form, Input, Modal, Select, Spin, Tabs } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { Employee, EmployeeCreateInput, EmployeeUpdateInput } from '@/types/hr'
import { createEmployee, fetchEmployeesAction, updateEmployee, createPosition } from '@/actions/hr'
import { useDebouncedCallback, useHrDepartments, useHrPositions } from '@/hooks/hr'
import styles from './employee/employee.module.css'

interface EmployeeFormProps {
  open: boolean
  employee: Employee | null
  onClose: () => void
  onSuccess: () => void
}

type TabKey = 'basic' | 'personal' | 'contact' | 'edu' | 'work'

interface FieldOptions {
  required?: boolean
  disabled?: boolean
  /** 三列网格里占几列（默认 1 列） */
  span?: 2 | 3
  placeholder?: string
  tooltip?: ReactNode
}

// 各页签下的字段：校验没过时据此切到第一个出错字段所在的页签
const TAB_FIELDS: Record<TabKey, string[]> = {
  basic: ['employee_number', 'name', 'gender', 'domain_account', 'department', 'position', 'hire_date', 'duty', 'level', 'report_grade', 'status_category', 'status', 'job_category', 'is_key_position', 'direct_manager_name', 'hr_analysis'],
  personal: ['native_place', 'ethnicity', 'marital_status', 'household_type', 'birth_year', 'birth_month', 'birth_day', 'id_card', 'id_card_expiry'],
  contact: ['phone', 'current_address', 'emergency_contact_name', 'emergency_contact_phone', 'emergency_contact_relation'],
  edu: ['education', 'degree_type', 'classification', 'school', 'major', 'graduation_date', 'graduation_certificate', 'certificates'],
  work: ['work_start_date', 'transfer_history', 'contract_start_date', 'contract_end_date', 'departure_date', 'departure_reason'],
}

const FIELD_TAB: Record<string, TabKey> = Object.fromEntries(
  (Object.keys(TAB_FIELDS) as TabKey[]).flatMap((tab) => TAB_FIELDS[tab].map((field) => [field, tab])),
)

const DATE_FIELDS = ['hire_date', 'work_start_date', 'departure_date', 'graduation_date', 'contract_start_date', 'contract_end_date']

const option = (value: string) => ({ value, label: value })
const JOB_CATEGORIES = ['生产', '生产辅助', '职能管理', '研发', '后勤辅助'].map(option)
const LEVELS = [
  ...Array.from({ length: 12 }, (_, i) => `S${i + 1}`),
  ...Array.from({ length: 8 }, (_, i) => `M${i + 1}`),
].map(option)
const REPORT_GRADES = ['职业技能岗位', 'S10以上管理', '技术职级', '主操'].map(option)
const STATUS_CATEGORIES = ['转正员工', '试用期', '实习转试用', '实习生', '退休返聘'].map(option)
const STATUSES = ['在职', '试用期', '离职', '待审批', '病假', '产假', '产假复岗'].map(option)
const HR_ANALYSIS = ['生产一线', '技术一线', '研发一线', '职能人员', '生产辅助', '后勤服务'].map(option)

// antd 校验没过时 reject 的是 { errorFields, values, outOfDate }，没有 message
const errorFieldsOf = (err: unknown): string[] => {
  if (typeof err !== 'object' || err === null || !('errorFields' in err)) return []
  const fields = (err as { errorFields?: { name?: (string | number)[] }[] }).errorFields
  return (Array.isArray(fields) ? fields : []).map((f) => String(f.name?.[0] ?? ''))
}

/** 表单里的一个分区：小标题 + 三列字段网格 */
function FormSection({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className={styles.formSection}>
      {title && <h3 className={styles.formSectionTitle}>{title}</h3>}
      <div className={styles.formCols3}>{children}</div>
    </section>
  )
}

const spanClass = (span?: number) => (span === 3 ? styles.formSpan3 : span === 2 ? styles.formSpan2of3 : undefined)

export default function EmployeeForm({ open, employee, onClose, onSuccess }: EmployeeFormProps) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  const isEdit = !!employee
  // 部门/职位选项在弹窗打开时才加载（enabled 随 open 切换）
  const { departments } = useHrDepartments({ enabled: open })
  const { positions, refresh: refreshPositions } = useHrPositions({ enabled: open })
  const [activeTab, setActiveTab] = useState<TabKey>('basic')
  const [saving, setSaving] = useState(false)
  const [newPosModalOpen, setNewPosModalOpen] = useState(false)
  const [newPosName, setNewPosName] = useState('')
  const [newPosDept, setNewPosDept] = useState('')

  // 直属上级候选：在职员工远程搜索（选项带工号/部门，选中存精准姓名）
  const [managerOptions, setManagerOptions] = useState<{ value: string; label: string }[]>([])
  const [managerSearching, setManagerSearching] = useState(false)
  const managerSeq = useRef(0)
  const searchManagers = async (keyword: string) => {
    const seq = ++managerSeq.current
    setManagerSearching(true)
    try {
      const d = await fetchEmployeesAction({ status: '在职', keyword, page: 1, page_size: 20 })
      if (seq !== managerSeq.current) return
      setManagerOptions(d.data.map((e) => ({
        value: e.name,
        label: `${e.name}（${e.employee_number || '-'} · ${e.department || '-'}）`,
      })))
    } catch { /* 静默 */ }
    finally { if (seq === managerSeq.current) setManagerSearching(false) }
  }
  const { run: debouncedSearchManagers } = useDebouncedCallback(searchManagers, 300)
  useEffect(() => {
    // searchManagers 入口处会同步置 searching（沿用原写法）
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (open) void searchManagers('')
  }, [open])

  useEffect(() => {
    if (open) {
      if (employee) {
        const values: Record<string, unknown> = { ...employee }
        DATE_FIELDS.forEach((f) => {
          const val = employee[f as keyof Employee]
          if (val && typeof val === 'string') {
            values[f] = dayjs(val)
          }
        })
        form.setFieldsValue(values)
      } else {
        form.resetFields()
        form.setFieldsValue({ status: '在职' })
      }
    }
  }, [open, employee, form])

  const selectedDept = Form.useWatch('department', form)
  const positionOptions = (selectedDept ? positions.filter((p) => p.department === selectedDept) : positions)
    .map((p) => ({ value: p.name, label: p.name }))

  const handleSubmit = async () => {
    let values: Record<string, unknown>
    try {
      values = await form.validateFields()
    } catch (err) {
      // 校验没过：逐项红字已经在表单里，这里把人带到第一个出错的字段——
      // 弹窗里只有页签内容区滚动，出错的字段可能在折叠线以下，光切页签看不到红字
      const [firstError] = errorFieldsOf(err)
      const tab = FIELD_TAB[firstError]
      if (!tab) return
      // 先把出错字段所在的页签切过去并立刻渲染，再滚过去、把焦点交给它：页签还没显示出来时滚不动
      flushSync(() => setActiveTab(tab))
      form.scrollToField(firstError, { focus: true, block: 'center', scrollMode: 'if-needed' })
      return
    }
    setSaving(true)
    try {
      const payload: Record<string, unknown> = { ...values }
      DATE_FIELDS.forEach((f) => {
        if (values[f]) {
          payload[f] = (values[f] as Dayjs).format('YYYY-MM-DD')
        }
      })

      if (isEdit && employee) {
        await updateEmployee(employee.id, payload as EmployeeUpdateInput)
        message.success('员工更新成功')
      } else {
        await createEmployee(payload as unknown as EmployeeCreateInput)
        message.success('员工创建成功')
      }

      form.resetFields()
      onSuccess()
      onClose()
    } catch (err: unknown) {
      message.error(err instanceof Error && err.message ? err.message : '操作失败')
    } finally {
      setSaving(false)
    }
  }

  const textItem = (name: string, label: string, opts?: FieldOptions) => (
    <Form.Item
      name={name}
      label={label}
      className={spanClass(opts?.span)}
      tooltip={opts?.tooltip}
      rules={opts?.required ? [{ required: true, message: `请输入${label}` }] : undefined}
    >
      <Input placeholder={opts?.placeholder ?? `请输入${label}`} autoComplete="off" disabled={opts?.disabled} />
    </Form.Item>
  )

  const selectItem = (
    name: string,
    label: string,
    options: { value: string | boolean; label: string }[],
    opts?: FieldOptions & { remote?: boolean },
  ) => (
    <Form.Item
      name={name}
      label={label}
      className={spanClass(opts?.span)}
      tooltip={opts?.tooltip}
      rules={opts?.required ? [{ required: true, message: `请选择${label}` }] : undefined}
    >
      <Select
        placeholder={opts?.placeholder ?? (opts?.remote ? '搜索在职员工（姓名/工号）' : `请选择${label}`)}
        allowClear
        showSearch
        filterOption={opts?.remote ? false : undefined}
        optionFilterProp={opts?.remote ? undefined : 'label'}
        onSearch={opts?.remote ? debouncedSearchManagers : undefined}
        notFoundContent={opts?.remote && managerSearching ? <Spin size="small" /> : null}
        disabled={opts?.disabled}
        options={options}
      />
    </Form.Item>
  )

  const dateItem = (name: string, label: string, required?: boolean) => (
    <Form.Item name={name} label={label} rules={required ? [{ required: true, message: `请选择${label}` }] : undefined}>
      <DatePicker className="w-full" placeholder="请选择日期" />
    </Form.Item>
  )

  const departmentOptions = departments.map((d) => ({ value: d.name, label: d.name }))

  return (
    <Modal
      title={isEdit ? '编辑员工' : '新增员工'}
      open={open}
      onCancel={onClose}
      width={860}
      // 关上后回到第一页：弹窗常驻挂载，否则下次打开还停在上次看的页签
      afterOpenChange={(o) => { if (!o) setActiveTab('basic') }}
      footer={(
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={handleSubmit}>保存</Button>
        </div>
      )}
    >
      <Form form={form} layout="vertical" autoComplete="off">
        <Tabs
          className={styles.formTabs}
          activeKey={activeTab}
          onChange={(key) => setActiveTab(key as TabKey)}
          items={[
            { key: 'basic', label: '基本信息', children: (
              <>
                <FormSection title="身份">
                  {textItem('employee_number', '工号', { required: true, disabled: isEdit })}
                  {textItem('name', '姓名', { required: true, disabled: isEdit })}
                  {selectItem('gender', '性别', [{ value: '男', label: '男' }, { value: '女', label: '女' }], { disabled: isEdit })}
                  {textItem('domain_account', '域账号')}
                </FormSection>
                <FormSection title="任职信息">
                  {selectItem('department', '部门', departmentOptions, { required: true })}
                  <Form.Item name="position" label="岗位" rules={[{ required: true, message: '请选择岗位' }]}>
                    <Select
                      placeholder="请选择岗位"
                      allowClear
                      showSearch
                      optionFilterProp="label"
                      options={positionOptions}
                      popupRender={(menu) => (
                        <>
                          {menu}
                          <Button
                            type="link"
                            icon={<PlusOutlined />}
                            className={styles.popupAction}
                            onClick={() => {
                              const dept = form.getFieldValue('department')
                              if (!dept) { message.warning('请先选择部门'); return }
                              setNewPosDept(dept)
                              setNewPosName('')
                              setNewPosModalOpen(true)
                            }}
                          >
                            新建职位
                          </Button>
                        </>
                      )}
                    />
                  </Form.Item>
                  {dateItem('hire_date', '入职日期', true)}
                  {textItem('duty', '职务')}
                  {selectItem('level', '职级', LEVELS)}
                  {selectItem('report_grade', '岗位职级', REPORT_GRADES)}
                  {selectItem('status_category', '员工性质', STATUS_CATEGORIES)}
                  {selectItem('status', '状态', STATUSES, { required: true })}
                  {selectItem('job_category', '职能分类', JOB_CATEGORIES)}
                  {selectItem('is_key_position', '是否重点岗位', [
                    { value: true, label: '是（重点岗位）' },
                    { value: false, label: '否' },
                  ], { tooltip: '重点岗位：试用期 6 个月（一般 3 个月）、入职满 60 天安全考试、应交证件追加' })}
                  {selectItem('direct_manager_name', '直属上级', managerOptions, {
                    remote: true,
                    tooltip: '转正评估第一级审批人（从在职员工中搜索选择；通常由飞书源表同步）',
                  })}
                  {selectItem('hr_analysis', '人力资源分析', HR_ANALYSIS)}
                </FormSection>
              </>
            )},
            { key: 'personal', label: '个人信息', children: (
              <>
                <FormSection title="个人情况">
                  {textItem('native_place', '籍贯')}
                  {textItem('ethnicity', '民族')}
                  {selectItem('marital_status', '婚姻状况', ['未婚', '已婚', '离异', '丧偶'].map(option))}
                  {selectItem('household_type', '户口类型', ['城镇', '农村'].map(option))}
                  {/* 出生年 / 月 / 日是源表的三个字段，表单里合成一格填 */}
                  <Form.Item label="出生日期">
                    <div className={styles.dateParts}>
                      <Form.Item name="birth_year" noStyle>
                        <Input type="number" placeholder="年" aria-label="出生年份" />
                      </Form.Item>
                      <span className={styles.datePartsUnit}>年</span>
                      <Form.Item name="birth_month" noStyle>
                        <Input type="number" placeholder="月" aria-label="出生月份" />
                      </Form.Item>
                      <span className={styles.datePartsUnit}>月</span>
                      <Form.Item name="birth_day" noStyle>
                        <Input type="number" placeholder="日" aria-label="出生日期" />
                      </Form.Item>
                      <span className={styles.datePartsUnit}>日</span>
                    </div>
                  </Form.Item>
                </FormSection>
                <FormSection title="身份证">
                  {textItem('id_card', '身份证号', { disabled: isEdit, span: 2 })}
                  {textItem('id_card_expiry', '身份证有效期')}
                </FormSection>
              </>
            )},
            { key: 'contact', label: '联系信息', children: (
              <>
                <FormSection title="本人">
                  {textItem('phone', '联系电话')}
                  {textItem('current_address', '居住地址', { span: 2 })}
                </FormSection>
                <FormSection title="紧急联系人">
                  {textItem('emergency_contact_name', '姓名')}
                  {textItem('emergency_contact_phone', '联系电话')}
                  {textItem('emergency_contact_relation', '关系')}
                </FormSection>
              </>
            )},
            { key: 'edu', label: '教育信息', children: (
              <FormSection>
                {selectItem('education', '学历', ['博士', '硕士', '本科', '大专', '中专', '中专/中技', '高中', '初中', '其他'].map(option))}
                {textItem('degree_type', '学位类型')}
                {selectItem('classification', '学习形式', ['全日制', '非全日制'].map(option))}
                {textItem('school', '毕业院校')}
                {textItem('major', '专业')}
                {dateItem('graduation_date', '毕业时间')}
                {textItem('graduation_certificate', '毕业证书', { span: 2 })}
                {textItem('certificates', '证书', { span: 3 })}
              </FormSection>
            )},
            { key: 'work', label: '工作与合同', children: (
              <>
                <FormSection title="工作经历">
                  {dateItem('work_start_date', '参加工作时间')}
                  {textItem('transfer_history', '任命与岗位调动', { span: 2 })}
                </FormSection>
                <FormSection title="劳动合同">
                  {dateItem('contract_start_date', '合同开始日期')}
                  {dateItem('contract_end_date', '合同结束日期')}
                </FormSection>
                <FormSection title="离职信息">
                  {dateItem('departure_date', '离职日期')}
                  {selectItem('departure_reason', '离职原因', ['个人原因', '实习结束', '退休', '退休返聘到期', '调合成公司', '其他'].map(option))}
                </FormSection>
              </>
            )},
          ]}
        />
      </Form>

      <Modal
        title="新建职位"
        open={newPosModalOpen}
        onCancel={() => setNewPosModalOpen(false)}
        okText="创建"
        onOk={async () => {
          if (!newPosName.trim()) { message.warning('请输入职位名称'); return }
          try {
            await createPosition({ department: newPosDept, name: newPosName.trim() })
            message.success('职位创建成功')
            setNewPosModalOpen(false)
            await refreshPositions()
            form.setFieldValue('position', newPosName.trim())
          } catch (err) { message.error((err as Error)?.message || '创建失败') }
        }}
      >
        <div className="mt-4">
          <div className="mb-2 text-[13px] text-[var(--color-steel)]">
            部门：<span className="font-medium text-[var(--color-ink)]">{newPosDept}</span>
          </div>
          <Input
            placeholder="输入职位名称"
            value={newPosName}
            onChange={(e) => setNewPosName(e.target.value)}
          />
        </div>
      </Modal>
    </Modal>
  )
}
