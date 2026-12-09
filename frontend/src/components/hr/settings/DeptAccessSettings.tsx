'use client'

// 系统配置 →「部门数据权限」：为培训管理员等用户授予指定部门的数据范围。
// 作用范围包括培训人员名单、SOP 培训二级表及员工档案（无档案读取权限者不可见档案，但仍受此范围约束）。

import { useCallback, useEffect, useState } from 'react'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { App, Button, Form, Popconfirm, Select, Table } from 'antd'
import type { TableColumnsType } from 'antd'
import { createUserDeptAccess, deleteUserDeptAccess, fetchHrDepartments, fetchTrainingAdmins, fetchUserDeptAccess } from '@/actions/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

interface UserDeptAccessRecord {
  id: string
  user_id: string
  user_name: string
  department: string
  created_at: string | null
}

interface TrainingAdmin {
  id: string
  name: string
  employee_no: string | null
}

interface GrantFormValues {
  user_id: string
  department: string
}

export default function DeptAccessSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<GrantFormValues>()
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const [records, setRecords] = useState<UserDeptAccessRecord[]>([])
  const [depts, setDepts] = useState<string[]>([])
  const [admins, setAdmins] = useState<TrainingAdmin[]>([])

  const loadData = useCallback(async () => {
    setLoading(true)
    try {
      const [res, deptRes, adminRes] = await Promise.all([
        fetchUserDeptAccess({ page_size: 200 }),
        fetchHrDepartments(),
        fetchTrainingAdmins(),
      ])
      setRecords((res.data || []) as UserDeptAccessRecord[])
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
      await createUserDeptAccess({ user_id: values.user_id, department: values.department })
      message.success('授权已添加')
      form.resetFields()
      void loadData()
    } catch (err: unknown) {
      if (err instanceof Error && err.message) message.error(err.message)
    } finally {
      setAdding(false)
    }
  }

  const handleDelete = async (id: string) => {
    try {
      await deleteUserDeptAccess(id)
      message.success('授权已移除')
      void loadData()
    } catch (err: unknown) {
      message.error(err instanceof Error ? err.message : '移除失败')
    }
  }

  const columns: TableColumnsType<UserDeptAccessRecord> = [
    { title: '培训管理员', dataIndex: 'user_name', key: 'user_name', width: 200, ellipsis: true },
    { title: '可访问部门', dataIndex: 'department', key: 'department', ellipsis: true },
    {
      title: '授权时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 200,
      render: (v: string | null) => (v ? new Date(v).toLocaleString('zh-CN') : '—'),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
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
      description="为培训管理员等用户授予指定部门的数据范围，作用范围包括培训人员名单、SOP 培训二级表及员工档案。无档案读取权限的用户仍看不到档案。"
      actions={<Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>刷新</Button>}
    >
      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>添加授权</h3>
            <p className={styles.panelMeta}>选择人员和可访问的部门后添加。</p>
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
    </SettingsSection>
  )
}
