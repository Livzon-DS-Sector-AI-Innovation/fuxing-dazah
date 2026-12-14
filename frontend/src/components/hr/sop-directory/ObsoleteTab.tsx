'use client'

// 过时文件库：已作废的文件编号。库里的编号在上传目录时自动剔除；
// 重新上传目录后不再出现的文件自动进库，也可以在这里手工登记。移出 = 撤销剔除、原样恢复。

import { useEffect, useState } from 'react'
import { App, Button, Empty, Input, Popconfirm, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { MinusCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { removeSopObsolete } from '@/actions/hr'
import { fetchSopObsolete } from '@/lib/api/hr/sopDirectory'
import type { SopObsoleteDocument } from '@/types/hr/sopDirectory'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import ObsoleteAddModal from './ObsoleteAddModal'
import { DocumentNameCell, ObsoleteSourceTag } from './SopCells'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

const SOURCE_OPTIONS = [
  { value: 'upload', label: '重新上传识别' },
  { value: 'manual', label: '手工登记' },
]

interface Props {
  /** 页签是否在前台：只在被看到时取数 */
  active: boolean
  canManage: boolean
  departments: string[]
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
  /** 本页签里发生了写操作 */
  onChanged: () => void
}

const RESTORE_TEXT = '移出后这份文件回到 SOP 目录，当初因为它过时而被剔除的岗位关联一并恢复。'

export default function ObsoleteTab({ active, canManage, departments, refreshSeq, onChanged }: Props) {
  const { message, modal } = App.useApp()
  const [department, setDepartment] = useState<string | undefined>()
  const [source, setSource] = useState<string | undefined>()
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<SopObsoleteDocument[]>([])
  const [total, setTotal] = useState(0)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [removingIds, setRemovingIds] = useState<string[]>([])
  const [batchRemoving, setBatchRemoving] = useState(false)
  // 「登记过时编号」弹窗每打开一次换一个 key：输入内容和结果从头上
  const [addOpen, setAddOpen] = useState(false)
  const [addKey, setAddKey] = useState(0)

  const queryKey = JSON.stringify([department, source, keyword, page, refreshSeq, refreshTick])
  const loading = active && loadedKey !== queryKey

  useEffect(() => {
    if (!active) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopObsolete({
          department,
          source,
          keyword: keyword || undefined,
          page,
          page_size: PAGE_SIZE,
        })
        if (cancelled) return
        setRows(r.data || [])
        setTotal(r.meta?.total ?? 0)
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [active, department, source, keyword, page, refreshSeq, refreshTick, queryKey])

  const finishRestore = (res: Awaited<ReturnType<typeof removeSopObsolete>>) => {
    if (!res.ok) {
      message.error(res.error)
      return
    }
    message.success(res.message)
    setSelectedKeys([])
    onChanged()
  }

  const handleRestoreRow = async (row: SopObsoleteDocument) => {
    setRemovingIds((ids) => [...ids, row.id])
    try {
      const res = await removeSopObsolete([row.id])
      finishRestore(res)
    } catch (err) {
      // review 7：请求本身没跑成时不卡加载态
      message.error(err instanceof Error ? err.message : '请求失败，请重试')
    } finally {
      setRemovingIds((ids) => ids.filter((id) => id !== row.id))
    }
  }

  const handleRestoreSelected = () => {
    modal.confirm({
      title: `移出选中的 ${selectedKeys.length} 个编号？`,
      content: RESTORE_TEXT,
      okText: '移出并恢复',
      cancelText: '取消',
      onOk: async () => {
        setBatchRemoving(true)
        try {
          const res = await removeSopObsolete(selectedKeys)
          finishRestore(res)
        } catch (err) {
          message.error(err instanceof Error ? err.message : '请求失败，请重试')
        } finally {
          setBatchRemoving(false)
        }
      },
    })
  }

  const actionColumn: ColumnsType<SopObsoleteDocument> = [
    {
      title: '操作',
      key: 'actions',
      width: 130,
      render: (_, r) => (
        <Popconfirm
          title="移出并恢复这份文件？"
          description={RESTORE_TEXT}
          okText="移出并恢复"
          cancelText="取消"
          onConfirm={() => { void handleRestoreRow(r) }}
        >
          <Button
            type="link"
            size="small"
            className={styles.rowAction}
            loading={removingIds.includes(r.id)}
          >
            移出并恢复
          </Button>
        </Popconfirm>
      ),
    },
  ]

  const columns: ColumnsType<SopObsoleteDocument> = [
    {
      title: '文件编号',
      key: 'number',
      width: 180,
      // 编号不显示版本段
      render: (_, r) => <span className={styles.cellMono}>{r.sop_number}</span>,
    },
    {
      title: '文件名称',
      key: 'name',
      render: (_, r) => <DocumentNameCell name={r.file_name} nameEn={r.file_name_en} />,
    },
    {
      title: '部门',
      dataIndex: 'department',
      key: 'department',
      width: 180,
      render: (_, r) => r.department || <span className={styles.cellMuted}>目录里没登记过</span>,
    },
    {
      title: '过时原因',
      dataIndex: 'reason',
      key: 'reason',
      width: 220,
      ellipsis: true,
      render: (_, r) => r.reason || '—',
    },
    {
      title: '来源',
      key: 'source',
      width: 124,
      render: (_, r) => <ObsoleteSourceTag source={r.source} />,
    },
    {
      title: '进库时间',
      key: 'createdAt',
      width: 168,
      render: (_, r) => (
        <span className={styles.cellNum}>
          {r.created_at ? dayjs(r.created_at).format('YYYY-MM-DD HH:mm') : '—'}
        </span>
      ),
    },
    ...(canManage ? actionColumn : []),
  ]

  const emptyDescription = failed
    ? '过时文件库没有加载出来。'
    : keyword || department || source
      ? '没有符合条件的记录。'
      : '过时文件库是空的。重新上传目录后不再出现的文件会自动进库；也可以点「登记过时编号」手工登记。'

  return (
    <div className="flex flex-col gap-4">
      <div className={styles.toolbar}>
        <p className={styles.toolbarNote}>
          库里的编号在上传目录文件时自动剔除，也会从 SOP 目录和所有岗位上移除。移出即恢复。
        </p>
        <div className={styles.toolbarActions}>
          <Select
            style={{ width: 180 }}
            aria-label="部门"
            placeholder="全部部门"
            allowClear
            showSearch
            optionFilterProp="label"
            value={department}
            onChange={(value: string | undefined) => { setDepartment(value || undefined); setPage(1) }}
            options={departments.map((name) => ({ value: name, label: name }))}
          />
          <Select
            style={{ width: 140 }}
            aria-label="来源"
            placeholder="全部来源"
            allowClear
            value={source}
            onChange={(value: string | undefined) => { setSource(value || undefined); setPage(1) }}
            options={SOURCE_OPTIONS}
          />
          <Input.Search
            allowClear
            aria-label="搜索过时文件"
            placeholder="搜索文件编号 / 名称"
            style={{ width: 240 }}
            onSearch={(value) => { setKeyword(value.trim()); setPage(1) }}
          />
          <Tooltip title="刷新">
            <Button
              aria-label="刷新过时文件库"
              icon={<ReloadOutlined />}
              onClick={() => setRefreshTick((n) => n + 1)}
            />
          </Tooltip>
        </div>
      </div>

      {canManage && (
        <div className={styles.cellLine}>
          <Button type="primary" icon={<MinusCircleOutlined />} onClick={() => { setAddKey((k) => k + 1); setAddOpen(true) }}>
            登记过时编号
          </Button>
          <Button
            disabled={selectedKeys.length === 0}
            loading={batchRemoving}
            onClick={handleRestoreSelected}
          >
            移出并恢复{selectedKeys.length > 0 ? `（${selectedKeys.length}）` : ''}
          </Button>
        </div>
      )}

      <div className={styles.table}>
        <Table<SopObsoleteDocument>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          dataSource={failed ? [] : rows}
          scroll={{ x: 1100 }}
          rowSelection={canManage ? {
            selectedRowKeys: selectedKeys,
            // 翻页后前一页勾选的记得住
            preserveSelectedRowKeys: true,
            onChange: (keys) => setSelectedKeys(keys.map(String)),
          } : undefined}
          locale={{
            emptyText: loading ? null : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyDescription}>
                {failed && <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>}
              </Empty>
            ),
          }}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 条`,
            onChange: setPage,
          }}
        />
      </div>

      <ObsoleteAddModal
        key={addKey}
        open={addOpen}
        onClose={() => setAddOpen(false)}
        onAdded={onChanged}
      />
    </div>
  )
}
