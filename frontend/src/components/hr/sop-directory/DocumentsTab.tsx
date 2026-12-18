'use client'

// SOP 目录（主数据）：全公司的文件清单，一个编号一行，只由上传目录文件写入。
// 这里没有新增和删除——要让一份文件从目录里消失，去过时文件库登记它的编号。

import { useEffect, useState } from 'react'
import { Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { fetchSopDocuments } from '@/lib/api/hr/sopDirectory'
import type { SopDocument } from '@/types/hr/sopDirectory'
import { useDebounce } from '@/hooks/hr'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import { DeptChip, DocumentNameCell, FileTypeTag, TabNote } from './SopCells'
import { formatDate } from './helpers'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

const TYPE_OPTIONS = [
  { value: '标准文件', label: '标准文件' },
  { value: '记录', label: '记录' },
]

const LINKED_OPTIONS = [
  { value: 'true', label: '已关联板块' },
  { value: 'false', label: '未关联板块' },
]

const columns: ColumnsType<SopDocument> = [
  {
    title: '文件编号',
    key: 'number',
    width: 150,
    // 编号不显示版本段（SOP.03.1234.001 只显示 SOP.03.1234）
    render: (_, r) => <span className={styles.cellMono}>{r.sop_number}</span>,
  },
  {
    title: '文件名称',
    key: 'name',
    render: (_, r) => <DocumentNameCell name={r.file_name} nameEn={r.file_name_en} />,
  },
  { title: '类型', key: 'type', width: 104, render: (_, r) => <FileTypeTag type={r.file_type} /> },
  {
    title: '部门',
    dataIndex: 'department',
    key: 'department',
    width: 200,
    render: (_, r) => <DeptChip name={r.department} />,
  },
  {
    title: '生效日期',
    key: 'date',
    width: 124,
    render: (_, r) => <span className={styles.cellNum}>{formatDate(r.effective_date)}</span>,
  },
  // 没归到任何板块的文件不会进任何岗位的培训清单
  // 没归到任何板块的文件不会进任何岗位的培训清单；「没有」的状态用灰字，胶囊留给真实状态
  {
    title: '关联板块',
    key: 'linked',
    width: 104,
    align: 'right',
    render: (_, r) => (r.section_count > 0
      ? <span className={styles.cellNum}>{r.section_count}</span>
      : (
        <Tooltip title="还没归到任何文件板块：不会出现在岗位的培训文件清单里">
          <span className={styles.cellMuted}>未关联</span>
        </Tooltip>
      )),
  },
]

interface Props {
  /** 页签是否在前台：只在被看到时取数 */
  active: boolean
  departments: string[]
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
}

export default function DocumentsTab({ active, departments, refreshSeq }: Props) {
  const [department, setDepartment] = useState<string | undefined>()
  const [fileType, setFileType] = useState<string | undefined>()
  const [linked, setLinked] = useState<'true' | 'false' | undefined>()
  const [search, setSearch] = useState('')
  // 输入停一下再去搜：边敲边筛，不每敲一个字发一次请求
  const keyword = useDebounce(search.trim(), 300)
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<SopDocument[]>([])
  const [total, setTotal] = useState(0)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)

  const queryKey = JSON.stringify([department, fileType, linked, keyword, page, refreshSeq, refreshTick])
  const loading = active && loadedKey !== queryKey

  useEffect(() => {
    if (!active) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopDocuments({
          department,
          file_type: fileType,
          linked: linked === undefined ? undefined : linked === 'true',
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
  }, [active, department, fileType, linked, keyword, page, refreshSeq, refreshTick, queryKey])

  const emptyDescription = failed
    ? 'SOP 目录没有加载出来。'
    : '没有符合条件的文件。上传 QA 下发的 GMP 文件目录后，文件会出现在这里。'

  return (
    <div className="flex flex-col gap-3">
      <TabNote>
        全公司的文件清单，只由上传目录文件写入，这里不提供新增和删除。
        要让一份文件从目录里消失，到「过时文件库」登记它的编号。
      </TabNote>

      <div className={styles.toolbar}>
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
          style={{ width: 132 }}
          aria-label="文件类型"
          placeholder="全部类型"
          allowClear
          value={fileType}
          onChange={(value: string | undefined) => { setFileType(value || undefined); setPage(1) }}
          options={TYPE_OPTIONS}
        />
        <Select
          style={{ width: 140 }}
          aria-label="关联情况"
          placeholder="关联情况"
          allowClear
          value={linked}
          onChange={(value: 'true' | 'false' | undefined) => { setLinked(value || undefined); setPage(1) }}
          options={LINKED_OPTIONS}
        />
        <Input
          allowClear
          aria-label="搜索文件"
          placeholder="搜索文件编号 / 名称"
          style={{ width: 240 }}
          prefix={<SearchOutlined className="text-[var(--color-stone)]" />}
          value={search}
          onChange={(e) => { setSearch(e.target.value); setPage(1) }}
        />
        <div className={styles.toolbarActions}>
          <Tooltip title="刷新">
            <Button
              aria-label="刷新 SOP 目录"
              icon={<ReloadOutlined />}
              onClick={() => setRefreshTick((n) => n + 1)}
            />
          </Tooltip>
        </div>
      </div>

      <div className={styles.table}>
        <Table<SopDocument>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          dataSource={failed ? [] : rows}
          // 列宽定死：文件名称列吃掉剩余宽度，中英文名过长时省略，不把后面的列顶出去
          tableLayout="fixed"
          scroll={{ x: 960 }}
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
            showTotal: (t) => `共 ${t} 份`,
            onChange: setPage,
          }}
        />
      </div>
    </div>
  )
}
