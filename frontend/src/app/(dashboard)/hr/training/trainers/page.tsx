'use client'

import { useEffect, useRef, useState } from 'react'
import {
  App, Button, Card, Table, Input, Select, Space, Tag, Upload, Modal, Form,
  DatePicker, Popconfirm, Tabs, Tooltip,
} from 'antd'
import type { Dayjs } from 'dayjs'
import { SearchOutlined, UploadOutlined, EditOutlined, DeleteOutlined, PlusOutlined, DownloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { downloadBlob } from '@/lib/hr'

import {
  fetchTrainingDepartmentOptions, fetchTrainers, createTrainer, updateTrainer, deleteTrainer,
  clearTrainers,
  fetchDeptTrainingPersonnel, createDeptTrainingPersonnel, updateDeptTrainingPersonnel,
  deleteDeptTrainingPersonnel, fetchDeptPersonnelNameOptions,
} from '@/actions/hr'
import { uploadDeptTrainingPersonnel, exportTrainerDirectory, uploadTrainers } from '@/lib/api/hr'

// ─── 内训师台账 Tab ───

function TrainersTab() {
  const { message } = App.useApp()
  const [data, setData] = useState<any[]>([])
  const [loading, setLoading] = useState(false)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [keyword, setKeyword] = useState('')
  const [dept, setDept] = useState<string | undefined>()
  const [level1, setLevel1] = useState<string | undefined>()
  const [depts, setDepts] = useState<{ value: string; label: string }[]>([])
  const [modalOpen, setModalOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [editing, setEditing] = useState<any>(null)
  const [form] = Form.useForm()
  // 新增时由认证日期自动带出的日期（认证日期 3 年后）
  const autoFilledDate = useRef<Dayjs | null>(null)
  // 列表最近一次加载实际带的筛选：导出名录按它取人。搜索框里敲了字还没回车时列表仍是旧结果，导出也跟列表一致
  const appliedFilters = useRef<{ keyword?: string; department?: string; is_level1?: string }>({})
  const [exporting, setExporting] = useState(false)

  useEffect(() => {
    fetchTrainingDepartmentOptions()
      .then((res) => setDepts((res.data || []).map((d: string) => ({ value: d, label: d }))))
      .catch(() => {})
  }, [])

  const load = async (p = 1) => {
    appliedFilters.current = { keyword: keyword || undefined, department: dept, is_level1: level1 }
    setLoading(true)
    try {
      const d = await fetchTrainers({ ...appliedFilters.current, page: p, page_size: 50 })
      setData(d.data || [])
      setTotal(d.meta?.total || 0)
    } catch (err) {
      message.error((err as Error)?.message || '加载内训师列表失败')
    } finally { setLoading(false) }
  }

  useEffect(() => { load(page) }, [page, dept, level1])

  const openEdit = (record?: any) => {
    if (record) {
      setEditing(record)
      form.setFieldsValue({
        ...record,
        trainable_departments: record.trainable_departments
          ? record.trainable_departments.split(',').map((s: string) => s.trim())
          : [],
        certification_date: record.certification_date ? dayjs(record.certification_date) : null,
        confirmation_date: record.confirmation_date ? dayjs(record.confirmation_date) : null,
        confirmation_reminder: record.confirmation_reminder ? dayjs(record.confirmation_reminder) : null,
      })
    } else {
      setEditing(null)
      form.resetFields()
      autoFilledDate.current = null
    }
    setModalOpen(true)
  }

  // 第一次录入（新增）：确认日期默认取认证日期 3 年后，确认提醒与确认日期一致。
  // 只在新增时联动；编辑已有记录时不改任何日期，按实际日期手动填。
  const handleCertificationDateChange = (value: Dayjs | null) => {
    if (editing) return
    if (!value) {
      // 认证日期被清空：只清掉仍是自动带出值的那个日期，手动改过的不动
      const auto = autoFilledDate.current
      autoFilledDate.current = null
      const clearedIfAuto = (field: string) => {
        const current = form.getFieldValue(field) as Dayjs | null | undefined
        return current && auto && current.isSame(auto, 'day') ? null : current
      }
      form.setFieldsValue({
        confirmation_date: clearedIfAuto('confirmation_date'),
        confirmation_reminder: clearedIfAuto('confirmation_reminder'),
      })
      return
    }
    const confirmationDate = value.add(3, 'year')
    autoFilledDate.current = confirmationDate
    form.setFieldsValue({ confirmation_date: confirmationDate, confirmation_reminder: confirmationDate })
  }

  const handleConfirmationDateChange = (value: Dayjs | null) => {
    if (editing) return
    form.setFieldsValue({ confirmation_reminder: value })
  }

  const handleSave = async () => {
    const vals = await form.validateFields()
    const payload = { ...vals }
    if (Array.isArray(payload.trainable_departments))
      payload.trainable_departments = payload.trainable_departments.join(',')
    if (payload.certification_date) payload.certification_date = payload.certification_date.format('YYYY-MM-DD')
    if (payload.confirmation_date) payload.confirmation_date = payload.confirmation_date.format('YYYY-MM-DD')
    if (payload.confirmation_reminder) payload.confirmation_reminder = payload.confirmation_reminder.format('YYYY-MM-DD')

    setSaving(true)
    try {
      if (editing) await updateTrainer(editing.id, payload)
      else await createTrainer(payload)
      message.success(editing ? '已更新' : '已创建')
      setModalOpen(false)
      load(page)
    } catch (err: any) {
      message.error(err.message || '操作失败')
    } finally { setSaving(false) }
  }

  const handleDelete = async (id: string) => {
    const r = await deleteTrainer(id)
    if (!r.ok) {
      message.error(r.error)
      return
    }
    message.success('已删除')
    load(page)
  }

  const handleExport = async () => {
    setExporting(true)
    try {
      const { blob, filename } = await exportTrainerDirectory(appliedFilters.current)
      downloadBlob(blob, filename)
    } catch (err) {
      message.error((err as Error)?.message || '导出内训师名录失败')
    } finally { setExporting(false) }
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="内训师"
        actions={
          <Space>
            <Button icon={<PlusOutlined />} onClick={() => openEdit()}>新增内训师</Button>
            <Upload accept=".xlsx" showUploadList={false} customRequest={async ({ file }) => {
              const fd = new FormData(); fd.append('file', file as File)
              try {
                const d = await uploadTrainers(fd)
                message.success(`上传完成：新增${d.data.created}，更新${d.data.updated}`)
                load(1)
              } catch (err) { message.error((err as Error)?.message || '上传失败') }
            }}>
              <Button icon={<UploadOutlined />}>上传内训师</Button>
            </Upload>
            <Tooltip title="按列表当前的筛选导出 Word 名录：部门、搜索、一级培训师筛选都会带上">
              <Button icon={<DownloadOutlined />} loading={exporting} onClick={handleExport}>导出名录</Button>
            </Tooltip>
            <PageGuideButton />
          </Space>
        }
      />
      {/* 危险操作不与「新增」并排，放到表格卡片右上角 */}
      <Card extra={
        <Popconfirm title="确认清空全部内训师？此操作不可恢复" onConfirm={async () => {
          try {
            await clearTrainers()
            message.success('已清空')
            load(1)
          } catch {
            message.error('清空失败')
          }
        }}>
          <Button danger>清空全部</Button>
        </Popconfirm>
      }>
        <Space wrap style={{ marginBottom: 16 }}>
          <Input prefix={<SearchOutlined />} placeholder="搜索姓名" value={keyword}
            onChange={(e) => setKeyword(e.target.value)} onPressEnter={() => load(1)} style={{ width: 200 }} />
          <Select placeholder="部门" allowClear value={dept} onChange={(v) => { setDept(v); setPage(1) }}
            options={depts} style={{ width: 200 }} />
          <Select placeholder="一级培训师" allowClear value={level1} style={{ width: 140 }}
            onChange={(v) => { setLevel1(v); setPage(1) }}
            options={[{ value: '一级培训师', label: '是' }, { value: '-', label: '否' }]} />
        </Space>
        <Table dataSource={data} rowKey="id" loading={loading} scroll={{ x: 1400 }} size="small"
          pagination={{ current: page, pageSize: 50, total, onChange: (p) => setPage(p) }}
          columns={[
            { title: '可培训部门', dataIndex: 'trainable_departments', width: 200,
              render: (v: string) => v ? v.split(',').map((d: string) => <Tag key={d}>{d.trim()}</Tag>) : '-' },
            { title: '姓名', dataIndex: 'name', width: 80, fixed: 'left' as const },
            { title: '部门', dataIndex: 'department', width: 140 },
            { title: '任期', dataIndex: 'period', width: 130, render: (v: string | null) => v || '-' },
            { title: '资格范围', dataIndex: 'qualification_scope', width: 240, ellipsis: true },
            { title: '认证日期', dataIndex: 'certification_date', width: 110 },
            { title: '确认日期', dataIndex: 'confirmation_date', width: 110 },
            { title: '确认提醒', dataIndex: 'confirmation_reminder', width: 110 },
            { title: '备注', dataIndex: 'remarks', width: 120, ellipsis: true },
            { title: '一级培训师', dataIndex: 'is_level1', width: 100,
              render: (v: string) => v === '一级培训师' ? <Tag color="blue">是</Tag> : <Tag>-</Tag> },
            { title: '培训管理员', dataIndex: 'admin', width: 90 },
            { title: '操作', width: 100, fixed: 'right' as const,
              render: (_: any, record: any) => (
                <Space size="small">
                  <Tooltip title="编辑">
                    <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(record)} aria-label="编辑" />
                  </Tooltip>
                  <Popconfirm title="确认删除？" onConfirm={() => handleDelete(record.id)}>
                    <Tooltip title="删除">
                      <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="删除" />
                    </Tooltip>
                  </Popconfirm>
                </Space>
              )},
          ]} />
      </Card>

      <Modal title={editing ? '编辑内训师' : '新增内训师'} open={modalOpen}
        onCancel={() => setModalOpen(false)} onOk={handleSave} okText="保存" confirmLoading={saving}
        mask={{ closable: false }} width={600}>
        <Form form={form} layout="vertical" className="mt-4">
          <Form.Item name="name" label="姓名" rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item name="department" label="部门" rules={[{ required: true }]}>
            <Select options={depts} showSearch /></Form.Item>
          <Form.Item name="trainable_departments" label="可培训部门">
            <Select mode="multiple" placeholder="选择可培训部门" options={depts} showSearch
              filterOption={(input, option) => (option?.label ?? '').toLowerCase().includes(input.toLowerCase())} />
          </Form.Item>
          <Form.Item name="qualification_scope" label="资格范围"><Input /></Form.Item>
          <Form.Item name="certification_date" label="认证日期">
            <DatePicker style={{ width: '100%' }} onChange={handleCertificationDateChange} />
          </Form.Item>
          <Form.Item name="confirmation_date" label="确认日期">
            <DatePicker style={{ width: '100%' }} onChange={handleConfirmationDateChange} />
          </Form.Item>
          <Form.Item name="confirmation_reminder" label="确认提醒"><DatePicker style={{ width: '100%' }} /></Form.Item>
          <Form.Item name="is_level1" label="是否一级培训师">
            <Select options={[{ value: '一级培训师', label: '一级培训师' }, { value: '-', label: '否' }]} /></Form.Item>
          <Form.Item name="remarks" label="备注"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>
    </div>
  )
}

// ─── 部门培训人员表 Tab ───

function DeptPersonnelTab() {
  const { message } = App.useApp()
  const [data, setData] = useState<any[]>([])
  const [loading, setLoading] = useState(false)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [keyword, setKeyword] = useState('')
  const [dept, setDept] = useState<string | undefined>()
  const [depts, setDepts] = useState<{ value: string; label: string }[]>([])
  const [modalOpen, setModalOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [editing, setEditing] = useState<any>(null)
  const [form] = Form.useForm()
  // 四个人员字段（培训管理员/部门负责人/安全员/一级培训师）的下拉选项：
  // 该「体现部门」的在职名单人员。存的是逗号分隔姓名串，弹窗里拆成数组多选、保存拼回。
  const [deptNameOptions, setDeptNameOptions] = useState<{ value: string; label: string }[]>([])
  const displayDepartment = Form.useWatch('display_department', form)
  // 没选体现部门（新行还没选到）不给选项，避免残留上一个部门的选项
  const nameOptions = displayDepartment ? deptNameOptions : []

  useEffect(() => {
    fetchTrainingDepartmentOptions()
      .then((res) => setDepts((res.data || []).map((d: string) => ({ value: d, label: d }))))
      .catch(() => {})
  }, [])

  useEffect(() => {
    if (!displayDepartment) return
    let cancelled = false
    fetchDeptPersonnelNameOptions(displayDepartment)
      .then((res) => {
        if (cancelled) return
        setDeptNameOptions((res.data?.names || []).map((n: string) => ({ value: n, label: n })))
      })
      .catch(() => { if (!cancelled) setDeptNameOptions([]) })
    return () => { cancelled = true }
  }, [displayDepartment])

  const load = async (p = 1) => {
    setLoading(true)
    try {
      const d = await fetchDeptTrainingPersonnel({
        keyword: keyword || undefined, department: dept, page: p, page_size: 50,
      })
      setData(d.data || [])
      setTotal(d.meta?.total || 0)
    } catch (err) {
      message.error((err as Error)?.message || '加载部门培训人员列表失败')
    } finally { setLoading(false) }
  }

  useEffect(() => { load(page) }, [page, dept])

  const openEdit = (record?: any) => {
    if (record) {
      setEditing(record)
      // 逗号分隔姓名串 → 数组（多选下拉的值）；trim 与保存侧对齐，防止存量数据带空格
      const splitNames = (v: string | null | undefined) =>
        v ? v.split(',').map((s) => s.trim()).filter(Boolean) : []
      form.setFieldsValue({
        ...record,
        training_admin: splitNames(record.training_admin),
        department_head: splitNames(record.department_head),
        safety_officer: splitNames(record.safety_officer),
        level1_trainer: splitNames(record.level1_trainer),
      })
    } else {
      setEditing(null)
      form.resetFields()
    }
    setModalOpen(true)
  }

  const handleSave = async () => {
    const vals = await form.validateFields()
    // 数组拼回逗号分隔姓名串；清空后的多选值是 undefined，必须显式转 null
    //（JSON.stringify 会把 undefined 字段丢掉，后端 exclude_unset 就当没改，清空存不上）
    const joinNames = (v: unknown) => Array.isArray(v)
      ? v.map((s) => String(s).trim()).filter(Boolean).join(',')
      : null
    const payload = {
      ...vals,
      training_admin: joinNames(vals.training_admin),
      department_head: joinNames(vals.department_head),
      safety_officer: joinNames(vals.safety_officer),
      level1_trainer: joinNames(vals.level1_trainer),
    }
    setSaving(true)
    try {
      if (editing) await updateDeptTrainingPersonnel(editing.id, payload)
      else await createDeptTrainingPersonnel(payload)
      message.success(editing ? '已更新' : '已创建')
      setModalOpen(false)
      load(page)
    } catch (err: any) {
      message.error(err.message || '操作失败')
    } finally { setSaving(false) }
  }

  const handleDelete = async (id: string) => {
    const r = await deleteDeptTrainingPersonnel(id)
    if (!r.ok) {
      message.error(r.error)
      return
    }
    message.success('已删除')
    load(page)
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="部门培训人员表"
        actions={
          <Space>
            <Button icon={<PlusOutlined />} onClick={() => openEdit()}>新增</Button>
            <Upload accept=".xlsx" showUploadList={false} customRequest={async ({ file }) => {
              const fd = new FormData(); fd.append('file', file as File)
              try {
                const d = await uploadDeptTrainingPersonnel(fd)
                message.success(`上传完成：新增${d.data.created}，更新${d.data.updated}`)
                load(1)
              } catch (err) { message.error((err as Error)?.message || '上传失败') }
            }}>
              <Button icon={<UploadOutlined />}>上传Excel</Button>
            </Upload>
            <PageGuideButton />
          </Space>
        }
      />
      <Card>
        <Space wrap style={{ marginBottom: 16 }}>
          <Input prefix={<SearchOutlined />} placeholder="搜索部门/人员" value={keyword}
            onChange={(e) => setKeyword(e.target.value)} onPressEnter={() => load(1)} style={{ width: 240 }} />
          <Select placeholder="部门筛选" allowClear value={dept} style={{ width: 200 }}
            onChange={(v) => { setDept(v); setPage(1) }} options={depts} />
        </Space>
        <Table dataSource={data} rowKey="id" loading={loading} scroll={{ x: 900 }} size="small"
          pagination={{ current: page, pageSize: 50, total, onChange: (p) => setPage(p) }}
          columns={[
            { title: '体现部门', dataIndex: 'display_department', width: 160 },
            { title: '品种', dataIndex: 'variety', width: 100, render: (v: string | null) => v || '-' },
            { title: '部门', dataIndex: 'department', width: 160 },
            {
              title: '培训管理员', dataIndex: 'training_admin', width: 160,
              render: (v: string | null) =>
                v ? v.split(',').map((n: string) => <Tag key={n}>{n.trim()}</Tag>) : '-',
            },
            { title: '部门负责人', dataIndex: 'department_head', width: 100 },
            { title: '安全员', dataIndex: 'safety_officer', width: 100 },
            { title: '一级培训师', dataIndex: 'level1_trainer', width: 100 },
            {
              title: '操作', width: 100,
              render: (_: any, record: any) => (
                <Space size="small">
                  <Tooltip title="编辑">
                    <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(record)} aria-label="编辑" />
                  </Tooltip>
                  <Popconfirm title="确认删除？" onConfirm={() => handleDelete(record.id)}>
                    <Tooltip title="删除">
                      <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="删除" />
                    </Tooltip>
                  </Popconfirm>
                </Space>
              ),
            },
          ]} />
      </Card>

      <Modal title={editing ? '编辑部门培训人员' : '新增部门培训人员'} open={modalOpen}
        onCancel={() => setModalOpen(false)} onOk={handleSave} okText="保存" confirmLoading={saving}
        mask={{ closable: false }} width={520}>
        <Form form={form} layout="vertical" className="mt-4">
          <Form.Item name="display_department" label="体现部门" rules={[{ required: true }]}>
            <Select options={depts} showSearch placeholder="选择体现部门" />
          </Form.Item>
          <Form.Item name="variety" label="品种"><Input placeholder="品种（可选）" /></Form.Item>
          <Form.Item name="department" label="部门" rules={[{ required: true }]}>
            <Select options={depts} showSearch placeholder="选择部门" />
          </Form.Item>
          {/* 四个人员字段：下拉选本部门在职名单人员，名单外的人（跨部门安全员等）保留手输；
              逗号/中文逗号分隔可一次录入多人 */}
          <Form.Item name="training_admin" label="培训管理员">
            <Select mode="tags" tokenSeparators={[',', '，']} showSearch placeholder="选择或输入姓名，可多人" options={nameOptions} />
          </Form.Item>
          <Form.Item name="department_head" label="部门负责人">
            <Select mode="tags" tokenSeparators={[',', '，']} showSearch placeholder="选择或输入姓名，可多人" options={nameOptions} />
          </Form.Item>
          <Form.Item name="safety_officer" label="安全员">
            <Select mode="tags" tokenSeparators={[',', '，']} showSearch placeholder="选择或输入姓名，可多人" options={nameOptions} />
          </Form.Item>
          <Form.Item name="level1_trainer" label="一级培训师">
            <Select mode="tags" tokenSeparators={[',', '，']} showSearch placeholder="选择或输入姓名，可多人" options={nameOptions} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}

// ─── Page ───

export default function TrainersPage() {
  return (
    <Tabs
      defaultActiveKey="trainers"
      items={[
        { key: 'trainers', label: '内训师台账', children: <TrainersTab /> },
        { key: 'dept-personnel', label: '部门培训人员表', children: <DeptPersonnelTab /> },
      ]}
    />
  )
}
