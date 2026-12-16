'use client'

import { Button, Card, Descriptions, Empty, Popconfirm, Select, Space, Table, Tag } from 'antd'
import type { TableColumnsType } from 'antd'
import { DeleteOutlined, EditOutlined, LinkOutlined, PlusOutlined } from '@ant-design/icons'
import type { StandardDocument, StandardItem } from '@/types/quality'

interface StandardsDocPanelProps {
  /** 当前产品代码下的全部文件 */
  docs: StandardDocument[]
  activeDocId?: string
  onSelectDoc: (id: string) => void
  doc?: StandardDocument
  items: StandardItem[]
  itemsLoading: boolean
  canManage: boolean
  canBindTemplate: boolean
  onEditDoc: (doc: StandardDocument) => void
  onDeleteDoc: (id: string) => void
  onBindTemplate: (doc: StandardDocument) => void
  onAddItem: () => void
  onEditItem: (item: StandardItem) => void
  onDeleteItem: (id: string) => void
}

/** 产品标准第三栏：选中的文件信息 + SOP 项目行表格。 */
export function StandardsDocPanel({
  docs, activeDocId, onSelectDoc, doc, items, itemsLoading, canManage, canBindTemplate,
  onEditDoc, onDeleteDoc, onBindTemplate, onAddItem, onEditItem, onDeleteItem,
}: StandardsDocPanelProps) {
  const itemColumns: TableColumnsType<StandardItem> = [
    { title: '序号', dataIndex: 'seq', key: 'seq', width: 60, render: (v: number | null) => v ?? '-' },
    { title: '子项目', dataIndex: 'item_name', key: 'item_name', width: 190, ellipsis: true },
    { title: 'SOP号', dataIndex: 'sop_no', key: 'sop_no', width: 130, render: (v: string | null) => v || '-' },
    { title: '合格标准', dataIndex: 'standard_text', key: 'standard_text', ellipsis: true },
    {
      title: '限度', key: 'limit', width: 110,
      render: (_: unknown, it: StandardItem) => {
        if (!it.operator) return '-'
        if (it.operator === '范围') return `${it.limit_min ?? ''}～${it.limit_max ?? ''}`
        if (it.operator === '≥' || it.operator === '>') return `${it.operator}${it.limit_min ?? ''}`
        return `${it.operator}${it.limit_max ?? ''}`
      },
    },
    { title: '来源', dataIndex: 'method_source', key: 'method_source', width: 130, ellipsis: true, render: (v: string | null) => v || '-' },
    { title: '备注', dataIndex: 'remark', key: 'remark', width: 150, ellipsis: true, render: (v: string | null) => v || '-' },
    { title: '操作', key: 'actions', width: 110,
      render: (_: unknown, it: StandardItem) => (
        <Space>
          {canManage && (
            <>
              <Button size="small" icon={<EditOutlined />} onClick={() => onEditItem(it)} />
              <Popconfirm title="确认删除?" onConfirm={() => onDeleteItem(it.id)}>
                <Button size="small" danger icon={<DeleteOutlined />} />
              </Popconfirm>
            </>
          )}
        </Space>
      ),
    },
  ]

  return (
    <Card
      size="small"
      title="SOP 项目行"
      extra={
        <Select
          size="small"
          style={{ width: 220 }}
          placeholder="选择文件"
          value={activeDocId}
          onChange={onSelectDoc}
          options={docs.map((d) => ({ label: `${d.file_no}（${d.version || '-'}）`, value: d.id }))}
        />
      }
    >
      {!doc ? (
        <Empty description="选择产品名称与产品代码查看 SOP 项目行" />
      ) : (
        <div className="space-y-3">
          <Descriptions
            size="small"
            column={3}
            items={[
              { key: 'file_no', label: '文件编号', children: doc.file_no },
              { key: 'product_code', label: '产品代码', children: doc.product_code || '-' },
              { key: 'version', label: '版本', children: doc.version || '-' },
              { key: 'specification', label: '规格', children: doc.specification || '-' },
              { key: 'valid_years', label: '有效期', children: doc.valid_years || '-' },
              {
                key: 'binding',
                label: '绑定模板',
                children: doc.coa_binding?.template_path ? <Tag color="green">{doc.coa_binding.template_path}</Tag> : <Tag color="orange">未绑定</Tag>,
              },
            ]}
          />
          <Space>
            {canBindTemplate && (
              <Button size="small" icon={<LinkOutlined />} onClick={() => onBindTemplate(doc)}>
                {doc.template_path ? '更换模板' : '绑定模板'}
              </Button>
            )}
            {canManage && (
              <>
                <Button size="small" icon={<EditOutlined />} onClick={() => onEditDoc(doc)}>编辑文档</Button>
                <Button size="small" type="primary" icon={<PlusOutlined />} onClick={onAddItem}>添加标准行</Button>
                <Popconfirm title="确认删除该标准文档及其全部标准行?" onConfirm={() => onDeleteDoc(doc.id)}>
                  <Button size="small" danger icon={<DeleteOutlined />}>删除文档</Button>
                </Popconfirm>
              </>
            )}
          </Space>
          <Table
            rowKey="id"
            size="small"
            loading={itemsLoading}
            columns={itemColumns}
            dataSource={items}
            pagination={false}
          />
        </div>
      )}
    </Card>
  )
}
