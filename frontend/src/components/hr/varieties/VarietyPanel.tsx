'use client'

// 培训品种字典面板：名单「品种 / 兼任品种」下拉与授权「品种限定」的选项来源。
// 新品种在这里增删改、改名停用；改名会连带更新名单与授权里的旧名。
// 挂在培训人员名单页的「品种管理」抽屉里（无页面外框，由宿主提供容器）；
// 抽屉 destroyOnHidden，每次打开重建并拉最新字典。

import { useEffect, useState } from 'react'
import {
  Alert, App, Button, Input, Modal, Popconfirm, Space, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { usePermission } from '@/hooks/usePermission'
import {
  createTrainingVariety,
  deleteTrainingVariety,
  fetchTrainingVarieties,
  updateTrainingVariety,
} from '@/lib/api/hr'
import type { TrainingVarietyItem } from '@/types/hr'

export default function VarietyPanel({
  initialItems,
  onChanged,
}: {
  initialItems?: TrainingVarietyItem[]
  /** 每次增删改成功后回调（宿主借此刷新名单编辑弹窗的品种下拉） */
  onChanged?: () => void
}) {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:training:manage', 'hr:training:variety:manage')

  const [items, setItems] = useState<TrainingVarietyItem[]>(initialItems ?? [])
  // 首屏即处于加载态：挂载拉取完成前表格一直转圈
  const [loading, setLoading] = useState(true)
  const [newName, setNewName] = useState('')
  const [saving, setSaving] = useState(false)
  const [renaming, setRenaming] = useState<TrainingVarietyItem | null>(null)
  const [renameValue, setRenameValue] = useState('')

  const load = async () => {
    try {
      setItems(await fetchTrainingVarieties())
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载品种列表失败')
    } finally {
      setLoading(false)
    }
  }

  // 挂载拉取：setState 全在 await 之后（异步续延），规则对局部函数调用误报
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleRefresh = () => {
    setLoading(true)
    void load()
  }

  const handleAdd = async () => {
    const name = newName.trim()
    if (!name) return message.warning('请输入品种名')
    setSaving(true)
    try {
      await createTrainingVariety(name)
      message.success(`品种「${name}」已新增`)
      setNewName('')
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '新增失败')
    } finally {
      setSaving(false)
    }
  }

  const handleToggle = async (item: TrainingVarietyItem) => {
    try {
      const res = await updateTrainingVariety(item.id, { is_active: !item.is_active })
      message.success(res.message)
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存失败')
    }
  }

  const handleRename = async () => {
    if (!renaming) return
    const name = renameValue.trim()
    if (!name) return message.warning('请输入品种名')
    if (name === renaming.name) return setRenaming(null)
    setSaving(true)
    try {
      const res = await updateTrainingVariety(renaming.id, { name })
      message.success(res.message)
      setRenaming(null)
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '改名失败')
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async (item: TrainingVarietyItem) => {
    try {
      await deleteTrainingVariety(item.id)
      message.success(`品种「${item.name}」已删除`)
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  const columns = [
    {
      title: '品种名',
      dataIndex: 'name',
      key: 'name',
      render: (name: string) => <span className="font-medium">{name}</span>,
    },
    {
      title: '状态',
      dataIndex: 'is_active',
      key: 'is_active',
      width: 90,
      render: (active: boolean) => (
        active
          ? <Tag color="green">启用中</Tag>
          : <Tag>已停用</Tag>
      ),
    },
    ...(canManage ? [{
      title: '操作',
      key: 'actions',
      width: 190,
      render: (_: unknown, item: TrainingVarietyItem) => (
        <Space size={4}>
          <Button
            type="link" size="small"
            onClick={() => { setRenaming(item); setRenameValue(item.name) }}
          >
            改名
          </Button>
          <Button type="link" size="small" onClick={() => void handleToggle(item)}>
            {item.is_active ? '停用' : '启用'}
          </Button>
          <Popconfirm
            title={`删除品种「${item.name}」？`}
            description="仍在使用的品种不能删除（可先改名或停用）"
            okText="删除" okButtonProps={{ danger: true }}
            cancelText="取消"
            onConfirm={() => void handleDelete(item)}
          >
            <Button type="link" size="small" danger>删除</Button>
          </Popconfirm>
        </Space>
      ),
    }] : []),
  ]

  return (
    <div>
      <Alert
        type="info"
        showIcon
        className="mb-4"
        message="品种选项的维护入口"
        description="名单上已有的品种已自动收纳进字典。在此新增的品种会立刻出现在名单编辑弹窗「品种 / 兼任品种」和部门授权「品种限定」的下拉里；停用后从下拉里消失，名单上已填的品种原样保留；改名会连带更新名单与授权里写着的旧名。"
      />
      {canManage && (
        <div className="flex items-center gap-2 mb-4">
          <Input
            className="max-w-[220px]"
            placeholder="输入新品种名，如 阿卡波糖"
            value={newName}
            maxLength={64}
            onChange={(e) => setNewName(e.target.value)}
            onPressEnter={() => void handleAdd()}
          />
          <Button type="primary" icon={<PlusOutlined />} loading={saving} onClick={() => void handleAdd()}>
            新增品种
          </Button>
          <Button icon={<ReloadOutlined />} onClick={handleRefresh}>刷新</Button>
        </div>
      )}
      <Table
        rowKey="id"
        columns={columns}
        dataSource={items}
        loading={loading}
        size="middle"
        pagination={false}
        locale={{ emptyText: canManage ? '还没有品种，点上方「新增品种」添加' : '还没有品种' }}
      />

      <Modal
        title={`改名「${renaming?.name ?? ''}」`}
        open={renaming !== null}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        onOk={() => void handleRename()}
        onCancel={() => setRenaming(null)}
        destroyOnHidden
      >
        <Input
          placeholder="输入新品种名"
          value={renameValue}
          maxLength={64}
          onChange={(e) => setRenameValue(e.target.value)}
          onPressEnter={() => void handleRename()}
        />
        <p className="text-xs text-[var(--color-steel)] mt-2">
          改名会连带更新名单「品种 / 兼任品种」与授权「品种限定」里写着的旧名。
        </p>
      </Modal>
    </div>
  )
}
