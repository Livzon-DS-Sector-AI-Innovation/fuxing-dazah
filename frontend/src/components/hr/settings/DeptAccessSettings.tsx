'use client'

// 系统配置 →「部门数据权限」：为培训管理员等用户授予指定部门的数据范围。
// 每条授权可以选「可管理内容」：不选 = 全部内容；选了则这个部门只在所选内容里生效。
// 每条授权还可以选「品种限定」：不选 = 不限定；选了则这个部门里只能看到/操作这些品种
// 关联的人员（品种 ∪ 兼任品种匹配，没填品种的人恒可见——见后端 variety_scope）。
// 培训人员名单是基础项，授权了部门就能看能改（资料下载、培训台账、培训通知、厂级培训选人都走名单）。
// 无档案读取权限的用户仍看不到档案。

import { useCallback, useEffect, useState } from 'react'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { App, Button, Form, Modal, Popconfirm, Select, Space, Table, Tag } from 'antd'
import type { TableColumnsType } from 'antd'
import {
  createUserDeptAccess,
  deleteUserDeptAccess,
  fetchHrDepartments,
  fetchTrainingAdmins,
  fetchUserDeptAccess,
  updateUserDeptAccess,
} from '@/actions/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

interface UserDeptAccessRecord {
  id: string
  user_id: string
  user_name: string
  department: string
  scopes: string[] // 可管理内容；空数组 = 全部内容
  varieties: string[] // 品种限定；空数组 = 不限定
  created_at: string | null
}

interface GrantScopeOption {
  key: string
  label: string
  description: string
}

interface TrainingAdmin {
  id: string
  name: string
  employee_no: string | null
}

interface GrantFormValues {
  user_id: string
  department: string
  scopes?: string[]
  varieties?: string[]
}

const SCOPE_HINT = '不选 = 全部内容。选了之后，这个部门只在所选内容里生效；培训人员名单不受这里限制，授权了就能看能改。'
const VARIETY_HINT = '不选 = 不限定。选了之后，这个部门里只能看到/操作所选品种关联的人员（含兼任品种）；名单上没填品种的人不受影响，始终可见。'

export default function DeptAccessSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<GrantFormValues>()
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const [records, setRecords] = useState<UserDeptAccessRecord[]>([])
  const [scopeOptions, setScopeOptions] = useState<GrantScopeOption[]>([])
  const [varietyOptions, setVarietyOptions] = useState<string[]>([])
  const [depts, setDepts] = useState<string[]>([])
  const [admins, setAdmins] = useState<TrainingAdmin[]>([])
  // 行内「修改」：一次只改一条授权的可管理内容与品种限定
  const [editing, setEditing] = useState<UserDeptAccessRecord | null>(null)
  const [editScopes, setEditScopes] = useState<string[]>([])
  const [editVarieties, setEditVarieties] = useState<string[]>([])
  const [saving, setSaving] = useState(false)

  const loadData = useCallback(async () => {
    setLoading(true)
    try {
      const [res, deptRes, adminRes] = await Promise.all([
        fetchUserDeptAccess({ page_size: 200 }),
        fetchHrDepartments(),
        fetchTrainingAdmins(),
      ])
      setRecords((res.data || []) as UserDeptAccessRecord[])
      // 可管理内容的目录与品种选项随列表下发，前后端只维护后端这一份
      const meta = (res.meta || {}) as { grant_scopes?: GrantScopeOption[]; grant_varieties?: string[] }
      setScopeOptions(meta.grant_scopes || [])
      setVarietyOptions(meta.grant_varieties || [])
      const deptList: string[] = (deptRes?.data || []).map((d: { name?: string } | string) => (typeof d === 'string' ? d : d.name || ''))
      setDepts(deptList)
      setAdmins((adminRes?.data || []) as TrainingAdmin[])
    } catch (err: unknown) {
      message.error('加载数据失败: ' + (err instanceof Error ? err.message : '未知错误'))
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => {
    // 加载函数入口处会同步置 loading（沿用原「部门权限」的写法）
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadData()
  }, [loadData])

  const handleAdd = async () => {
    // 校验失败只走行内提示
    let values: GrantFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    if (!values.user_id || !values.department) return
    setAdding(true)
    try {
      const added = await createUserDeptAccess({
        user_id: values.user_id,
        department: values.department,
        // 不选就是全部内容 / 不限定，不传对应字段
        ...(values.scopes && values.scopes.length > 0 ? { scopes: values.scopes } : {}),
        ...(values.varieties && values.varieties.length > 0 ? { varieties: values.varieties } : {}),
      })
      if (!added.ok) {
        message.error(added.error)
        return
      }
      message.success('授权已添加')
      form.resetFields()
      void loadData()
    } finally {
      setAdding(false)
    }
  }

  const handleDelete = async (id: string) => {
    const removed = await deleteUserDeptAccess(id)
    if (removed.ok) {
      message.success('授权已移除')
      void loadData()
    } else {
      message.error(removed.error)
    }
  }

  const openEdit = (record: UserDeptAccessRecord) => {
    setEditScopes(record.scopes || [])
    setEditVarieties(record.varieties || [])
    setEditing(record)
  }

  const handleSaveEdit = async () => {
    if (!editing) return
    setSaving(true)
    try {
      const saved = await updateUserDeptAccess(editing.id, editScopes, editVarieties)
      if (!saved.ok) {
        message.error(saved.error)
        return
      }
      message.success('授权已保存')
      setEditing(null)
      void loadData()
    } finally {
      setSaving(false)
    }
  }

  const scopeLabel = (key: string) => scopeOptions.find((s) => s.key === key)?.label || key
  const scopeSelectOptions = scopeOptions.map((s) => ({ value: s.key, label: s.label }))
  const varietySelectOptions = varietyOptions.map((v) => ({ value: v, label: v }))

  // 列宽合计要留出「可管理内容」的弹性空间：定宽加多了，「可访问部门」会被挤到只剩省略号
  const columns: TableColumnsType<UserDeptAccessRecord> = [
    { title: '培训管理员', dataIndex: 'user_name', key: 'user_name', width: 150, ellipsis: true },
    { title: '可访问部门', dataIndex: 'department', key: 'department', width: 160, ellipsis: true },
    {
      title: '可管理内容',
      dataIndex: 'scopes',
      key: 'scopes',
      render: (scopes: string[] | null | undefined, record) => {
        const list = scopes || []
        return (
          <Space size={[4, 4]} wrap>
            {list.length === 0 ? <Tag>全部</Tag> : list.map((k) => <Tag key={k}>{scopeLabel(k)}</Tag>)}
            <Button size="small" type="link" onClick={() => openEdit(record)}>修改</Button>
          </Space>
        )
      },
    },
    {
      title: '品种限定',
      dataIndex: 'varieties',
      key: 'varieties',
      width: 180,
      render: (varieties: string[] | null | undefined) => {
        const list = varieties || []
        return (
          <Space size={[4, 4]} wrap>
            {list.length === 0 ? <Tag>全部人员</Tag> : list.map((v) => <Tag key={v}>{v}</Tag>)}
          </Space>
        )
      },
    },
    {
      title: '授权时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (v: string | null) => (v ? new Date(v).toLocaleString('zh-CN') : '—'),
    },
    {
      title: '操作',
      key: 'actions',
      width: 80,
      render: (_, record) => (
        <Popconfirm title="确认移除该授权？" okText="移除" okButtonProps={{ danger: true }} onConfirm={() => void handleDelete(record.id)}>
          <Button danger size="small" type="text">移除</Button>
        </Popconfirm>
      ),
    },
  ]

  return (
    <SettingsSection
      title="部门数据权限"
      description="为培训管理员等用户授予指定部门的数据范围。「可管理内容」不选表示全部内容，选了则该部门只在所选内容里生效；「品种限定」不选表示不限定，选了则该部门里只能看到所选品种关联的人员。培训人员名单不受「可管理内容」限制。无档案读取权限的用户仍看不到档案。"
      actions={<Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>刷新</Button>}
    >
      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>添加授权</h3>
            <p className={styles.panelMeta}>选择人员、可访问的部门、可管理内容和品种限定后添加。</p>
          </div>
        </div>
        <Form form={form} layout="vertical" className={styles.formGrid}>
          <Form.Item name="user_id" label="培训管理员" rules={[{ required: true, message: '请选择培训管理员' }]}>
            <Select
              showSearch
              placeholder="按姓名搜索培训管理员"
              optionFilterProp="label"
              options={admins.map(a => ({
                value: a.id,
                label: `${a.name}${a.employee_no ? ` (${a.employee_no})` : ''}`,
              }))}
            />
          </Form.Item>
          <Form.Item name="department" label="可访问的部门" rules={[{ required: true, message: '请选择部门' }]}>
            <Select
              showSearch
              placeholder="选择部门"
              optionFilterProp="label"
              options={depts.map(d => ({ value: d, label: d }))}
            />
          </Form.Item>
          <Form.Item name="scopes" label="可管理内容" className={styles.formSpan2} extra={SCOPE_HINT}>
            <Select
              mode="multiple"
              allowClear
              maxTagCount="responsive"
              placeholder="全部内容"
              optionFilterProp="label"
              options={scopeSelectOptions}
              // 目录 9 项、每项 44px：默认高度 256 只显示得下 6 项左右，要滚动才看得到最后一项
              listHeight={440}
            />
          </Form.Item>
          <Form.Item name="varieties" label="品种限定" className={styles.formSpan2} extra={VARIETY_HINT}>
            <Select
              mode="multiple"
              allowClear
              maxTagCount="responsive"
              placeholder="全部人员"
              optionFilterProp="label"
              options={varietySelectOptions}
              listHeight={440}
            />
          </Form.Item>
        </Form>
        <div className={`${styles.footer} ${styles.footerFlush}`}>
          <Button type="primary" icon={<PlusOutlined />} loading={adding} onClick={() => void handleAdd()}>
            添加授权
          </Button>
        </div>
      </div>

      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>已有授权</h3>
            <p className={styles.panelMeta}>共 {records.length} 条。</p>
          </div>
        </div>
        <Table
          rowKey="id"
          size="small"
          columns={columns}
          dataSource={records}
          loading={loading}
          pagination={{ pageSize: 10, hideOnSinglePage: true, size: 'small', showSizeChanger: false }}
          locale={{ emptyText: '还没有授权记录' }}
        />
      </div>

      <Modal
        title={editing ? `修改授权：${editing.user_name} · ${editing.department}` : '修改授权'}
        open={editing !== null}
        okText="保存"
        confirmLoading={saving}
        onOk={() => void handleSaveEdit()}
        onCancel={() => setEditing(null)}
        destroyOnHidden
      >
        <div className="flex flex-col gap-2 pt-2">
          <Select
            mode="multiple"
            allowClear
            maxTagCount="responsive"
            placeholder="全部内容"
            optionFilterProp="label"
            options={scopeSelectOptions}
            listHeight={440}
            value={editScopes}
            onChange={(v) => setEditScopes(v)}
          />
          <span className="text-[12px] text-[var(--color-steel)]">{SCOPE_HINT}</span>
          <Select
            mode="multiple"
            allowClear
            maxTagCount="responsive"
            placeholder="全部人员"
            optionFilterProp="label"
            options={varietySelectOptions}
            listHeight={440}
            value={editVarieties}
            onChange={(v) => setEditVarieties(v)}
          />
          <span className="text-[12px] text-[var(--color-steel)]">{VARIETY_HINT}</span>
        </div>
      </Modal>
    </SettingsSection>
  )
}
