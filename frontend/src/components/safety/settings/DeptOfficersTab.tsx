'use client'

import { useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Form, Input, Modal, Space, Table, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { PlusOutlined } from '@ant-design/icons'
import { fetchSafetyDeptOfficers, upsertSafetyDeptOfficer } from '@/lib/api/safety'
import { usePermission } from '@/hooks/usePermission'
import type { SafetyDeptOfficer } from '@/types/safety'
import { cardStyle, filterBarStyle } from '../shared'

interface OfficerFormValues {
  department_name: string
  leader_name?: string | null
  supervising_leader_name?: string | null
  safety_officer_name?: string | null
}

/** 后端 DeptOfficerIn：没传的字段保持原值，传 null 表示清空——表单统一把空串转成 null（明确清空） */
function toPayload(values: OfficerFormValues) {
  const pick = (value?: string | null) => {
    const text = (value ?? '').trim()
    return text === '' ? null : text
  }
  return {
    department_name: values.department_name.trim(),
    leader_name: pick(values.leader_name),
    supervising_leader_name: pick(values.supervising_leader_name),
    safety_officer_name: pick(values.safety_officer_name),
  }
}

/** 部门安全员配置（设置页页签）：列表按部门名排序，可按部门名或姓名关键字筛选；
 * 有 config:manage 权限才能新增／覆盖（提交前确认「会覆盖该部门现有配置」，留痕由后端逐字段完成）。 */
export function DeptOfficersTab() {
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('safety:config:manage')

  // 输入框文字与真正用于查询的关键字分开：点搜索（或清空）才触发请求
  const [keyword, setKeyword] = useState('')
  const [queryKeyword, setQueryKeyword] = useState('')
  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<SafetyDeptOfficer | null>(null)
  const [form] = Form.useForm<OfficerFormValues>()

  const listQuery = useQuery({
    queryKey: ['safety', 'dept-officers', queryKeyword],
    queryFn: () => fetchSafetyDeptOfficers(queryKeyword || undefined),
    placeholderData: keepPreviousData,
  })

  const saveMutation = useMutation({
    mutationFn: (payload: ReturnType<typeof toPayload>) => upsertSafetyDeptOfficer(payload),
    onSuccess: () => {
      message.success('已保存：有变化的字段已逐条留痕')
      setEditorOpen(false)
      void queryClient.invalidateQueries({ queryKey: ['safety', 'dept-officers'] })
    },
    onError: (error: Error) => message.error(`保存失败：${error.message}`),
  })

  const openCreate = () => {
    setEditing(null)
    form.setFieldsValue({ department_name: '', leader_name: '', supervising_leader_name: '', safety_officer_name: '' })
    setEditorOpen(true)
  }

  const openEdit = (row: SafetyDeptOfficer) => {
    setEditing(row)
    form.setFieldsValue({
      department_name: row.department_name,
      leader_name: row.leader_name ?? '',
      supervising_leader_name: row.supervising_leader_name ?? '',
      safety_officer_name: row.safety_officer_name ?? '',
    })
    setEditorOpen(true)
  }

  const submit = (values: OfficerFormValues) => {
    modal.confirm({
      title: editing ? `确认覆盖「${editing.department_name}」的现有配置？` : `确认新增「${values.department_name.trim()}」的配置？`,
      content: '提交会覆盖该部门现有配置：没填的字段会被清空；每一个有变化的字段都会留一条变更记录。',
      okText: '确认保存',
      cancelText: '再看看',
      onOk: () => saveMutation.mutateAsync(toPayload(values)).then(() => undefined),
    })
  }

  const columns: ColumnsType<SafetyDeptOfficer> = [
    {
      title: '部门',
      dataIndex: 'department_name',
      width: 200,
      render: (value: string) => <span style={{ fontWeight: 600 }}>{value}</span>,
    },
    { title: '部门负责人', dataIndex: 'leader_name', width: 140, render: (value: string | null) => value ?? '—' },
    {
      title: '分管领导',
      dataIndex: 'supervising_leader_name',
      width: 140,
      render: (value: string | null) => value ?? '—',
    },
    {
      title: '分管安全员',
      dataIndex: 'safety_officer_name',
      width: 140,
      render: (value: string | null) => value ?? '—',
    },
  ]
  if (canManage) {
    columns.push({
      title: '操作',
      key: 'actions',
      width: 110,
      render: (_value, row) => (
        <Button size="small" style={{ minHeight: 32 }} onClick={() => openEdit(row)}>
          覆盖配置
        </Button>
      ),
    })
  }

  return (
    <div style={cardStyle}>
      <div style={{ ...filterBarStyle, borderRadius: 12 }}>
        <Input.Search
          allowClear
          placeholder="部门名或任一姓名关键字"
          style={{ flex: '1 1 240px', minWidth: 220, maxWidth: 340, height: 44 }}
          value={keyword}
          onChange={(event) => setKeyword(event.target.value)}
          onSearch={(value) => setQueryKeyword(value.trim())}
        />
        <Space>
          {canManage ? (
            <Button type="primary" icon={<PlusOutlined />} style={{ height: 44 }} onClick={openCreate}>
              新增部门配置
            </Button>
          ) : (
            <Tag color="default">只读（没有 manage 权限）</Tag>
          )}
        </Space>
      </div>

      <div style={{ padding: 16 }}>
        {listQuery.error ? (
          <Alert
            type="error"
            showIcon
            title="部门安全员配置加载失败"
            description={(listQuery.error as Error).message}
            action={
              <Button size="small" onClick={() => listQuery.refetch()}>
                重试
              </Button>
            }
            style={{ marginBottom: 12 }}
          />
        ) : null}
        <Table<SafetyDeptOfficer>
          rowKey="department_name"
          size="middle"
          columns={columns}
          dataSource={listQuery.data ?? []}
          loading={listQuery.isPending}
          scroll={{ x: 640 }}
          pagination={false}
          locale={{
            emptyText: queryKeyword
              ? '没有匹配的部门配置：换个关键字试试'
              : '还没有任何部门配置：配置后，部门级培训师按「部门 → 分管安全员」确定',
          }}
        />
        {listQuery.isFetching && !listQuery.isPending ? (
          <div style={{ fontSize: 12, color: 'var(--color-steel)', marginTop: 8 }}>筛选中…</div>
        ) : null}
      </div>

      <Modal
        title={editing ? `覆盖「${editing.department_name}」的配置` : '新增部门配置'}
        open={editorOpen}
        onCancel={() => setEditorOpen(false)}
        onOk={() => form.submit()}
        okText="下一步（确认覆盖）"
        cancelText="取消"
        confirmLoading={saveMutation.isPending}
        width={520}
        style={{ maxWidth: '92vw' }}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={submit} requiredMark="optional">
          <Form.Item
            name="department_name"
            label="部门名称"
            rules={[{ required: true, message: '部门名称不能为空' }]}
            extra={editing ? '部门名是配置的主键，覆盖时不可以改。' : '用人事系统里的部门全名。'}
          >
            <Input maxLength={64} placeholder="如：安环科" disabled={editing !== null} />
          </Form.Item>
          <Form.Item name="leader_name" label="部门负责人" extra="留空提交表示清空该字段。">
            <Input maxLength={64} placeholder="姓名" />
          </Form.Item>
          <Form.Item name="supervising_leader_name" label="分管领导" extra="留空提交表示清空该字段。">
            <Input maxLength={64} placeholder="姓名" />
          </Form.Item>
          <Form.Item name="safety_officer_name" label="分管安全员" extra="部门级培训师按「部门 → 分管安全员」取人。">
            <Input maxLength={64} placeholder="姓名" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
