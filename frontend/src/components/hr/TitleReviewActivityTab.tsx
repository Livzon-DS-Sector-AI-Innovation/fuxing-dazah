'use client'

import { useRef, useState } from 'react'
import {
  App, Button, DatePicker, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Table, Tag, Tooltip,
  Typography,
} from 'antd'
import { DeleteOutlined, PlusOutlined, ReloadOutlined, SyncOutlined, TeamOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { usePermission } from '@/hooks/usePermission'
import { useDebouncedCallback } from '@/hooks/hr'
import type {
  Employee, TitleReviewActivityListItem, TitleReviewDeptCommittee, TitleReviewLevel,
} from '@/types/hr'
import {
  bindTitleTables, closeTitleActivity, createTitleActivity, deleteTitleActivity,
  fetchEmployeesAction, fetchTitleActivity, fetchTitleCommittees, fetchTitleDepartments,
  openTitleActivity, reconcileTitleActivity, saveTitleCommittee, deleteTitleCommittee,
  startTitleReview, updateTitleActivity,
} from '@/actions/hr' 

const STATUS_META: Record<string, { label: string; color: string }> = {
  draft: { label: '配置中', color: 'default' },
  open: { label: '申报中', color: 'processing' },
  reviewing: { label: '评审中', color: 'warning' },
  closed: { label: '已结束', color: 'default' },
}

const DEFAULT_LEVELS: TitleReviewLevel[] = [
  // 技术助理已取消（2026 年起不再设置）；评审标准文本与终审 v3 取消，只保留序列+职级名
  { sequence: '技术职级', level_name: '技术员' },
  { sequence: '技术职级', level_name: '助理工程师' },
  { sequence: '技术职级', level_name: '工程师' },
  { sequence: '技术职级', level_name: '高级工程师' },
  { sequence: '技术职级', level_name: '专家' },
  { sequence: '职业技能', level_name: '初级工' },
  { sequence: '职业技能', level_name: '中级工' },
  { sequence: '职业技能', level_name: '高级工' },
  { sequence: '职业技能', level_name: '技师' },
  { sequence: '职业技能', level_name: '高级技师' },
]

interface Props {
  activities: TitleReviewActivityListItem[]
  onRefresh: () => void
  onSelectActivity: (id: string) => void
}

export default function TitleReviewActivityTab({ activities, onRefresh }: Props) {
  const { message, modal } = App.useApp()
  const { hasPermission } = usePermission()
  const [form] = Form.useForm()
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<TitleReviewActivityListItem | null>(null)
  const [levels, setLevels] = useState<TitleReviewLevel[]>(DEFAULT_LEVELS)
  const [saving, setSaving] = useState(false)
  // 远程搜索竞态防护：慢的旧响应不得覆盖新关键词结果
  const searchSeq = useRef(0)

  const [committeeOpen, setCommitteeOpen] = useState(false)
  const [committees, setCommittees] = useState<TitleReviewDeptCommittee[]>([])
  const [committeeForm] = Form.useForm()
  const [committeeSaving, setCommitteeSaving] = useState(false)
  const [employeeOptions, setEmployeeOptions] = useState<Employee[]>([])
  // 已选评定小组成员（独立状态保存，避免远程搜索替换选项后已选标签丢失文字）
  const [selectedMembers, setSelectedMembers] = useState<
    { employee_id: string; name: string; employee_no?: string }[]
  >([])
  const [departmentOptions, setDepartmentOptions] = useState<string[]>([])

  const canManage = hasPermission('hr:title:manage')

  const openCreate = () => {
    setEditing(null)
    form.resetFields()
    // 通过比例在表单里按百分比填写（50–100 整数），提交时再除以 100。
    // 默认 2/3 保留精确值 66.67（输入框按整数显示为 67），不能取整成 67：否则默认比例变成 0.67，
    // 「2 人同意、1 人反对」这类恰好 2/3 的票型会由通过变成不通过
    form.setFieldsValue({ pass_ratio: (2 / 3) * 100 })
    setLevels(DEFAULT_LEVELS)
    setModalOpen(true)
  }

  const openEdit = async (activity: TitleReviewActivityListItem) => {
    setEditing(activity)
    setModalOpen(true)
    try {
      const d = await fetchTitleActivity(activity.id)
      const detail = d.data
      form.setFieldsValue({
        name: detail.name,
        // 回填为百分比；历史值不取整（如 2/3 → 66.67，输入框显示 67），原样保存才不会改动已生效的判定口径
        pass_ratio: detail.pass_ratio * 100,
        apply_deadline: detail.apply_deadline ? dayjs(detail.apply_deadline) : undefined,
        review_deadline: detail.review_deadline ? dayjs(detail.review_deadline) : undefined,
        feishu_app_token: detail.feishu_app_token,
        apply_table_id: detail.apply_table_id,
        approval_code: detail.approval_code,
      })
      setLevels(detail.levels || [])
    } catch (err: any) {
      message.error(err.message || '加载活动详情失败')
      setModalOpen(false)
    }
  }

  const handleSave = async () => {
    const values = await form.validateFields()
    const payload = {
      name: values.name,
      // 表单为百分比，接口按 0–1 小数存储
      pass_ratio: values.pass_ratio / 100,
      // 清空截止时间显式传 null（undefined 会被 JSON 序列化丢弃，后端不更新）
      apply_deadline: values.apply_deadline ? (values.apply_deadline as Dayjs).toISOString() : null,
      review_deadline: values.review_deadline ? (values.review_deadline as Dayjs).toISOString() : null,
      feishu_app_token: values.feishu_app_token,
      apply_table_id: values.apply_table_id,
      approval_code: values.approval_code,
    }
    setSaving(true)
    try {
      if (editing) {
        const editable = editing.status === 'draft'
        const body: any = {
          name: editable ? payload.name : undefined,
          levels: editable ? levels : undefined,
          apply_deadline: payload.apply_deadline,
          review_deadline: payload.review_deadline,
          pass_ratio: payload.pass_ratio,
          feishu_app_token: editable ? payload.feishu_app_token : undefined,
          apply_table_id: editable ? payload.apply_table_id : undefined,
          approval_code: editable ? payload.approval_code : undefined,
        }
        const d = await updateTitleActivity(editing.id, body)
        message.success(d.message || '活动已更新')
      } else {
        const d = await createTitleActivity({ ...payload, levels } as any)
        message.success(d.message || '活动创建成功')
      }
      setModalOpen(false)
      onRefresh()
    } catch (err: any) {
      message.error(err.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const runAction = async (fn: (id: string) => Promise<any>, id: string, successMsg: string) => {
    try {
      const d = await fn(id)
      // 已迁移为结构化返回的 action 不再 throw：统一按 ok 分支提示；未迁移的原样走
      if (d && typeof d === 'object' && 'ok' in d) {
        if (!d.ok) { message.error(d.error); return }
        message.success(d.data?.message || successMsg)
      } else {
        message.success(d.message || successMsg)
      }
      onRefresh()
    } catch (err: any) {
      message.error(err.message || '操作失败')
    }
  }

  // 不可逆的状态流转（开启申报/开始评审/结束）先确认，写清是哪个活动、后果是什么
  const confirmTransition = (
    fn: (id: string) => Promise<unknown>, r: TitleReviewActivityListItem,
    title: string, content: string, successMsg: string,
  ) => {
    modal.confirm({
      title,
      content: (
        <div>
          <div className="mb-1">活动：<b>{r.name}</b></div>
          <div>{content}</div>
        </div>
      ),
      okText: '确认',
      onOk: () => runAction(fn, r.id, successMsg),
    })
  }

  // 手动对账：弹窗展示本次同步明细（新增/更新/移除/票数），避免用户不知道发生了什么
  const handleReconcile = async (id: string) => {
    try {
      const d = await reconcileTitleActivity(id)
      const s: Record<string, any> = d?.data || {}
      const parts: string[] = []
      if (s.approval_synced) parts.push(`审批写入 ${s.approval_synced} 条`)
      if (s.approval_updated) parts.push(`审批更新 ${s.approval_updated} 条`)
      if (s.applications_created) parts.push(`新增申报 ${s.applications_created} 条`)
      if (s.applications_updated) parts.push(`更新申报 ${s.applications_updated} 条`)
      if (s.applications_removed) parts.push(`移除申报 ${s.applications_removed} 条`)
      if (s.votes_updated) parts.push(`票数更新 ${s.votes_updated} 条`)
      if (s.errors?.length) parts.push(`失败 ${s.errors.length} 项`)
      const msg = parts.length ? `对账完成：${parts.join('，')}` : '对账完成：本次无变化'
      if (s.errors?.length) {
        // 失败时把第一条错误原因直接展示（截断，避免超长 URL 刷屏）
        const reason = String(s.errors[0]).slice(0, 150)
        message.warning(`${msg}；原因：${reason}`, 8)
      } else {
        message.success(msg)
      }
      onRefresh()
    } catch (err: any) {
      message.error(err.message || '对账失败')
    }
  }

  const openCommittees = async () => {
    setCommitteeOpen(true)
    try {
      const [c, e, d] = await Promise.all([
        fetchTitleCommittees(),
        fetchEmployeesAction({ status: '在职', page: 1, page_size: 200 }),
        fetchTitleDepartments(),
      ])
      setCommittees(c?.data || [])
      setEmployeeOptions(e?.data || [])
      setDepartmentOptions(d?.data || [])
    } catch (err: any) {
      message.error(err.message || '加载部门评审组失败')
    }
  }

  // 员工远程搜索（在职员工 1200+，仅前端过滤前 200 条会搜不到）
  const [employeeSearching, setEmployeeSearching] = useState(false)
  const searchEmployees = async (keyword: string) => {
    const seq = ++searchSeq.current
    setEmployeeSearching(true)
    try {
      const d = await fetchEmployeesAction({
        status: '在职',
        keyword: keyword || undefined,
        page: 1,
        page_size: keyword ? 50 : 200,
      })
      if (seq !== searchSeq.current) return  // 过期响应丢弃
      setEmployeeOptions(d?.data || [])
    } catch (err: any) {
      if (seq !== searchSeq.current) return
      message.error(err.message || '搜索员工失败')
    } finally {
      if (seq === searchSeq.current) setEmployeeSearching(false)
    }
  }

  // 远程搜索防抖 300ms（此前每敲一个字发一次请求）；首拉全量仍直接调 searchEmployees('')
  const { run: debouncedSearchEmployees } = useDebouncedCallback(searchEmployees, 300)

  const handleSaveCommittee = async () => {
    const values = await committeeForm.validateFields()
    const memberIds: string[] = values.committee_members || []
    const payload = {
      department: values.department,
      committee_members: memberIds.map((id) => {
        const m = selectedMembers.find((x) => x.employee_id === id)
        return { employee_id: id, name: m?.name || '', employee_no: m?.employee_no || '' }
      }),
    }
    setCommitteeSaving(true)
    try {
      const d = await saveTitleCommittee(payload)
      message.success(d.message || '已保存')
      committeeForm.resetFields()
      setSelectedMembers([])
      const c = await fetchTitleCommittees()
      setCommittees(c?.data || [])
    } catch (err: any) {
      message.error(err.message || '保存失败')
    } finally {
      setCommitteeSaving(false)
    }
  }

  const columns = [
    { title: '活动名称', dataIndex: 'name', key: 'name', width: 220, ellipsis: true },
    {
      title: '状态', dataIndex: 'status', key: 'status', width: 90,
      render: (s: string) => <Tag color={STATUS_META[s]?.color}>{STATUS_META[s]?.label || s}</Tag>,
    },
    { title: '通过比例', dataIndex: 'pass_ratio', key: 'pass_ratio', width: 90, render: (v: number) => (v * 100).toFixed(0) + '%' },
    { title: '申报数', dataIndex: 'application_count', key: 'application_count', width: 80 },
    {
      title: '投票进度', key: 'votes', width: 100,
      render: (_: unknown, r: TitleReviewActivityListItem) =>
        (r.total_judge_count || 0) > 0 ? `${r.voted_judge_count || 0}/${r.total_judge_count || 0}` : '-',
    },
    {
      title: '申报截止', dataIndex: 'apply_deadline', key: 'apply_deadline', width: 130,
      render: (v?: string) => (v ? dayjs(v).format('MM-DD HH:mm') : '-'),
    },
    {
      title: '操作', key: 'actions', width: 360,
      render: (_: unknown, r: TitleReviewActivityListItem) => (
        <Space size={4} wrap>
          {r.status === 'draft' && canManage && <Button size="small" onClick={() => openEdit(r)}>编辑</Button>}
          {r.status === 'draft' && canManage && (
            <Button size="small" icon={<ReloadOutlined />} onClick={() => runAction(bindTitleTables, r.id, '绑定成功')}>绑定表格</Button>
          )}
          {r.status === 'draft' && canManage && (
            <Button size="small" type="primary" onClick={() => confirmTransition(
              openTitleActivity, r, '开启申报？',
              '开启后活动配置不可再修改，员工可在飞书表单提交申报；此操作不可回退。', '已开启申报',
            )}>开启申报</Button>
          )}
          {r.status === 'open' && canManage && (
            <Button size="small" type="primary" onClick={() => confirmTransition(
              startTitleReview, r, '开始评审？',
              '开启后评委即可在系统内投票；此操作不可回退。', '已开启评审',
            )}>开始评审</Button>
          )}
          {(r.status === 'open' || r.status === 'reviewing') && canManage && (
            <Button size="small" icon={<SyncOutlined />} onClick={() => handleReconcile(r.id)}>同步</Button>
          )}
          {(r.status === 'open' || r.status === 'reviewing') && canManage && (
            <Button size="small" danger onClick={() => confirmTransition(
              closeTitleActivity, r, '结束该活动？',
              `结束后不可恢复。当前投票进度 ${r.voted_judge_count || 0}/${r.total_judge_count || 0}，请确认评委已投完。`,
              '活动已结束',
            )}>结束</Button>
          )}
          {canManage && (
            <Popconfirm
              title="确认删除该活动？"
              description="将同时删除该活动下的全部申报、评委与评分数据，不可恢复。"
              onConfirm={async () => {
                const res = await deleteTitleActivity(r.id)
                if (!res.ok) {
                  message.error(res.error)
                  return
                }
                message.success('已删除')
                onRefresh()
              }}
            >
              <Tooltip title="删除活动">
                <Button size="small" danger icon={<DeleteOutlined />} aria-label={`删除活动「${r.name}」`} />
              </Tooltip>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ]

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <Typography.Text type="secondary">
          配置中的活动可设置职级组并绑定飞书表格；开启申报后员工即可在飞书表单提交申报
        </Typography.Text>
        <Space>
          {canManage && (
            <Button icon={<TeamOutlined />} onClick={openCommittees}>部门评审组</Button>
          )}
          {canManage && (
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建活动</Button>
          )}
        </Space>
      </div>

      <Table rowKey="id" size="middle" columns={columns} dataSource={activities} pagination={false} scroll={{ x: 1150 }} />

      {/* 活动创建/编辑 */}
      <Modal
        title={editing ? `编辑活动：${editing.name}` : '新建评定活动'}
        open={modalOpen}
        width={860}
        confirmLoading={saving}
        onCancel={() => setModalOpen(false)}
        onOk={handleSave}
        okText="保存"
      >
        <Form form={form} layout="vertical" className="mt-4">
          <div className="grid grid-cols-2 gap-x-4">
            <Form.Item name="name" label="活动名称" rules={[{ required: true, message: '请输入活动名称' }]}>
              <Input placeholder="如：2026年度技术职级评定" disabled={!!editing && editing.status !== 'draft'} />
            </Form.Item>
            <Form.Item name="pass_ratio" label="通过比例（同意÷(同意+不同意)）" rules={[{ required: true, message: '请输入通过比例' }]}>
              <InputNumber min={50} max={100} step={1} precision={0} suffix="%" style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="apply_deadline" label="申报截止时间">
              <DatePicker showTime style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="review_deadline" label="评审截止时间">
              <DatePicker showTime style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="feishu_app_token" label="飞书多维表格 app_token（绑定现有表）">
              <Input placeholder="粘贴 /base/ 链接中的 token" disabled={!!editing && editing.status !== 'draft'} />
            </Form.Item>
            <div className="grid grid-cols-2 gap-x-4">
              <Form.Item name="apply_table_id" label="申报表 table_id">
                <Input placeholder="tbl 开头" disabled={!!editing && editing.status !== 'draft'} />
              </Form.Item>
              <Form.Item name="approval_code" label="飞书审批定义编码（可选，审批先行模式）">
                <Input placeholder="如 3A2D82F4-xxx；填了则员工先走飞书审批，通过后自动同步" disabled={!!editing && editing.status !== 'draft'} />
              </Form.Item>
            </div>
          </div>

          <Typography.Title level={5} className="!mb-2">职级组（{levels.length} 组，仅配置中的活动可修改）</Typography.Title>
          <div className="space-y-2 max-h-72 overflow-y-auto pr-2">
            {levels.map((lv, idx) => {
              const disabled = !!editing && editing.status !== 'draft'
              return (
                <div key={idx} className="flex items-center gap-2">
                  <Select
                    style={{ width: 120 }}
                    value={lv.sequence}
                    disabled={disabled}
                    onChange={(v) => setLevels(levels.map((x, i) => (i === idx ? { ...x, sequence: v } : x)))}
                    options={[{ value: '技术职级', label: '技术职级' }, { value: '职业技能', label: '职业技能' }]}
                  />
                  <Input
                    style={{ width: 160 }}
                    value={lv.level_name}
                    disabled={disabled}
                    placeholder="职级名"
                    onChange={(e) => setLevels(levels.map((x, i) => (i === idx ? { ...x, level_name: e.target.value } : x)))}
                  />
                </div>
              )
            })}
          </div>
        </Form>
      </Modal>

      {/* 部门评审组 */}
      <Modal title="部门评审组配置" open={committeeOpen} width={760} onCancel={() => setCommitteeOpen(false)} footer={null}
        styles={{ body: { maxHeight: '70vh', overflowY: 'auto' } }}>
        <div className="mt-4 space-y-3">
          <Form form={committeeForm} layout="vertical" className="grid grid-cols-2 gap-x-4">
            <Form.Item name="department" label="部门名称（与员工档案实际部门一致）" rules={[{ required: true, message: '请选择部门' }]}>
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择部门"
                options={departmentOptions.map((d) => ({ value: d, label: d }))}
              />
            </Form.Item>
            <Form.Item name="committee_members" label="职级评定小组（默认评委）" className="col-span-2">
              <Select
                mode="multiple"
                showSearch
                filterOption={false}
                loading={employeeSearching}
                onSearch={debouncedSearchEmployees}
                maxTagTextLength={40}
                placeholder="输入姓名/工号远程搜索在职员工"
                options={[
                  ...selectedMembers.map((m) => ({
                    value: m.employee_id,
                    label: `${m.name}（${m.employee_no || ''}）`,
                  })),
                  ...employeeOptions
                    .filter((e) => !selectedMembers.some((m) => m.employee_id === e.id))
                    .map((e) => ({
                      value: e.id,
                      label: `${e.name}（${e.employee_number}）`,
                    })),
                ]}
                onChange={(ids: string[]) => {
                  const next = ids.map((id) => {
                    const existing = selectedMembers.find((m) => m.employee_id === id)
                    if (existing) return existing
                    const emp = employeeOptions.find((x) => x.id === id)
                    return { employee_id: id, name: emp?.name || id, employee_no: emp?.employee_number }
                  })
                  setSelectedMembers(next)
                  // 表单只存 id（Select 的 value 必须与选项 value 同构才能显示标签文字）
                  committeeForm.setFieldsValue({ committee_members: next.map((m) => m.employee_id) })
                }}
                value={selectedMembers.map((m) => m.employee_id)}
              />
            </Form.Item>
            <div className="col-span-2 text-right">
              <Button type="primary" loading={committeeSaving} onClick={handleSaveCommittee}>保存评审组</Button>
            </div>
          </Form>
          <Table
            rowKey="id"
            size="small"
            pagination={false}
            dataSource={committees}
            columns={[
              { title: '部门', dataIndex: 'department', key: 'department', width: 120 },
              {
                title: '评定小组', key: 'members', ellipsis: true,
                render: (_: unknown, r: TitleReviewDeptCommittee) => (r.committee_members || []).map((m) => m.name).join('、') || '-',
              },
              {
                title: '操作', key: 'actions', width: 70,
                render: (_: unknown, r: TitleReviewDeptCommittee) => (
                  <Popconfirm
                    title="确认删除？"
                    onConfirm={async () => {
                      const res = await deleteTitleCommittee(r.id)
                      if (!res.ok) {
                        message.error(res.error)
                        return
                      }
                      message.success('已删除')
                      setCommittees(await fetchTitleCommittees().then((c) => c?.data || []))
                    }}
                  >
                    <Tooltip title="删除评审组">
                      <Button size="small" danger icon={<DeleteOutlined />} aria-label={`删除${r.department}评审组`} />
                    </Tooltip>
                  </Popconfirm>
                ),
              },
            ]}
          />
        </div>
      </Modal>
    </div>
  )
}
