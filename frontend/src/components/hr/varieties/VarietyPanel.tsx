'use client'

// 培训品种字典面板：名单「品种 / 兼任品种」下拉与授权「品种限定」的选项来源。
// 新品种在这里增删改、改名停用；改名会连带更新名单与授权里的旧名。
// 挂在培训人员名单页的「品种管理」抽屉里（无页面外框，由宿主提供容器）；
// 抽屉 destroyOnHidden，每次打开重建并拉最新字典。

import { useEffect, useState } from 'react'
import {
  Alert, App, Button, Input, Modal, Popconfirm, Space, Table, Tag, Upload,
} from 'antd'
import { PlusOutlined, ReloadOutlined, ImportOutlined } from '@ant-design/icons'
import { usePermission } from '@/hooks/usePermission'
import { usePermissionStore } from '@/stores/permission'
import {
  collectLegacyVarieties,
  createTrainingVariety,
  deleteTrainingVariety,
  fetchTrainingVarieties,
  importVarieties,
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
  const hrDataScope = usePermissionStore((s) => s.dataScopes['hr'])
  // 品种字典是全局数据：改名/停用/删除影响所有部门，仅数据范围为全部的管理员可写（2026-12-21 评审口径）
  const canManage = hrDataScope === 'all'
    && hasPermission('hr:training:manage', 'hr:training:variety:manage')

  const [items, setItems] = useState<TrainingVarietyItem[]>(initialItems ?? [])
  // 还没进字典的存量品种名（名单/授权里出现的旧值）：可逐个「收录」进字典后再管理
  const [legacy, setLegacy] = useState<string[]>([])
  // 首屏即处于加载态：挂载拉取完成前表格一直转圈
  const [loading, setLoading] = useState(true)
  const [newName, setNewName] = useState('')
  const [saving, setSaving] = useState(false)
  const [renaming, setRenaming] = useState<TrainingVarietyItem | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [importOpen, setImportOpen] = useState(false)
  const [importText, setImportText] = useState('')
  const [importFile, setImportFile] = useState<File | null>(null)
  const [importResult, setImportResult] = useState<{
    imported: string[]; skipped: string[]; invalid: string[]
  } | null>(null)

  const load = async () => {
    try {
      const res = await fetchTrainingVarieties()
      setItems(res.items)
      setLegacy(res.legacy)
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

  const handleImport = async () => {
    if (!importFile && !importText.trim()) return message.warning('请上传 Excel 或粘贴品种名')
    setSaving(true)
    try {
      const result = await importVarieties({
        file: importFile ?? undefined,
        text: importText.trim() || undefined,
      })
      setImportResult(result)
      message.success(`已导入 ${result.imported.length} 个品种`)
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入失败')
    } finally {
      setSaving(false)
    }
  }

  const closeImport = () => {
    setImportOpen(false)
    setImportText('')
    setImportFile(null)
    setImportResult(null)
  }

  const handleCollectAll = async () => {
    setSaving(true)
    try {
      const collected = await collectLegacyVarieties()
      message.success(
        collected
          ? `已收录 ${collected} 个存量品种，现在可以改名/停用/删除`
          : '没有待收录的存量品种',
      )
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '收录失败')
    } finally {
      setSaving(false)
    }
  }

  const handleCollect = async (name: string) => {
    setSaving(true)
    try {
      await createTrainingVariety(name)
      message.success(`存量品种「${name}」已收录进字典`)
      onChanged?.()
      await load()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '收录失败')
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
        description="在此新增的品种立刻出现在名单编辑与授权「品种限定」下拉；停用后从下拉消失、名单上已填的原样保留；改名连带更新名单与授权的旧名。"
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
          <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>
            批量导入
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

      {canManage && (
        <div className="mt-4">
          <div className="flex items-center justify-between mb-2">
            <p className="text-[13px] text-[var(--color-steel)]">
              存量品种（名单 / 授权里已经在用、还没进字典的旧值）：收录后即可改名 / 停用 / 删除。
            </p>
            <Button size="small" type="primary" ghost loading={saving} onClick={() => void handleCollectAll()}>
              全部收录
            </Button>
          </div>
          {legacy.length > 0 ? (
            <Space size={[8, 8]} wrap>
              {legacy.map((name) => (
                <Tag key={name} className="!py-1 !px-2">
                  <span className="font-medium">{name}</span>
                  <Button
                    type="link" size="small"
                    loading={saving}
                    onClick={() => void handleCollect(name)}
                  >
                    收录
                  </Button>
                </Tag>
              ))}
            </Space>
          ) : (
            <p className="text-xs text-[var(--color-steel)]">暂无待收录的存量品种。</p>
          )}
        </div>
      )}

      {!canManage && (
        <p className="text-xs text-[var(--color-steel)] mt-4">
          品种字典是全局数据：新增 / 改名 / 停用 / 删除仅数据范围为全部的管理员可操作。
        </p>
      )}

      <Modal
        title="批量导入品种"
        open={importOpen}
        okText="导入"
        cancelText="关闭"
        confirmLoading={saving}
        okButtonProps={{ disabled: !!importResult }}
        onOk={() => void handleImport()}
        onCancel={closeImport}
        destroyOnHidden
      >
        <Upload
          accept=".xlsx"
          maxCount={1}
          beforeUpload={(file) => { setImportFile(file); setImportResult(null); return false }}
          onRemove={() => setImportFile(null)}
          fileList={importFile ? [{ uid: 'import', name: importFile.name }] : []}
        >
          <Button icon={<ImportOutlined />}>选择 Excel（.xlsx）</Button>
        </Upload>
        <p className="text-xs text-[var(--color-steel)] mt-1 mb-3">
          Excel 第一列一列一个品种名（表头行可留「品种」）。
        </p>
        <Input.TextArea
          rows={6}
          placeholder={'也可以直接粘贴品种名：\n一行一个，或用逗号、顿号分隔'}
          value={importText}
          disabled={!!importFile}
          onChange={(e) => setImportText(e.target.value)}
        />
        {importResult && (
          <Alert
            className="mt-3"
            type="success"
            showIcon
            message={`已导入 ${importResult.imported.length} 个`}
            description={
              (importResult.skipped.length ? `已存在跳过：${importResult.skipped.join('、')}` : '') +
              (importResult.invalid.length ? `；非法值（空/超长/「——」）：${importResult.invalid.join('、')}` : '')
            }
          />
        )}
      </Modal>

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
