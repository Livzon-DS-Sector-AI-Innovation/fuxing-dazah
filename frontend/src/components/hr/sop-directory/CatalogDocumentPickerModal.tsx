'use client'

// 给岗位目录清单从 SOP 目录里挑文件：搜、勾选，确认后回填成清单明细行（来源记「SOP 目录」）。
// 只负责挑、不落库——清单是整体保存的；已经在清单里的文件不能再挑。

import { useEffect, useMemo, useState } from 'react'
import { Button, Empty, Input, Modal, Select, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { fetchSopDirectoryDepartmentOptions, fetchSopDocuments, fetchSopSections } from '@/lib/api/hr/sopDirectory'
import type { SopDocument } from '@/types/hr/sopDirectory'
import { DocumentNameCell, FileTypeTag, ToneTag } from './SopCells'
import { formatDate } from './helpers'
import styles from './sopDirectory.module.css'

const PAGE_SIZE = 20

const TYPE_OPTIONS = [
  { value: '标准文件', label: '标准文件' },
  { value: '记录', label: '记录' },
]

interface Props {
  open: boolean
  /** 清单里已经有这些文件的行（按 SOP 主数据 id），不能再挑 */
  existingDocumentIds: string[]
  onClose: () => void
  onConfirm: (documents: SopDocument[]) => void
}

// 列宽给紧一点，把宽度让给文件名称列（中英文两行）；名称过长时省略，悬停看全名
const columns: ColumnsType<SopDocument> = [
  {
    title: '文件编号',
    key: 'number',
    width: 130,
    // 编号不显示版本段
    render: (_, r) => <span className={styles.cellMono}>{r.sop_number}</span>,
  },
  {
    title: '文件名称',
    key: 'name',
    render: (_, r) => <DocumentNameCell name={r.file_name} nameEn={r.file_name_en} />,
  },
  { title: '类型', key: 'type', width: 96, render: (_, r) => <FileTypeTag type={r.file_type} /> },
  {
    title: '生效日期',
    key: 'date',
    width: 108,
    render: (_, r) => <span className={styles.cellNum}>{formatDate(r.effective_date)}</span>,
  },
]

export default function CatalogDocumentPickerModal({
  open, existingDocumentIds, onClose, onConfirm,
}: Props) {
  const [keyword, setKeyword] = useState('')
  const [fileType, setFileType] = useState<string | undefined>()
  // 多重筛选：部门 → 板块（随部门联动）→ SOP 号/关键词
  const [department, setDepartment] = useState<string | undefined>()
  const [sectionId, setSectionId] = useState<string | undefined>()
  const [departments, setDepartments] = useState<string[]>([])
  const [sections, setSections] = useState<{ id: string; name: string }[]>([])
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<SopDocument[]>([])
  const [total, setTotal] = useState(0)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  // 勾选的文件按 id 记着：翻页后前一页勾选的还在，提交时按勾选先后给
  const [picked, setPicked] = useState<SopDocument[]>([])

  const queryKey = JSON.stringify([keyword, fileType, department, sectionId, page, refreshTick])
  const loading = open && loadedKey !== queryKey

  // 打开时拉部门选项；部门变化时拉它下面的板块选项（部门-板块两级联动）
  useEffect(() => {
    if (!open) return
    let cancelled = false
    fetchSopDirectoryDepartmentOptions()
      .then((r) => { if (!cancelled) setDepartments(r.data || []) })
      .catch(() => { /* 部门选项拉不到不阻断，关键词仍可用 */ })
    return () => { cancelled = true }
  }, [open])

  useEffect(() => {
    if (!open || !department) { setSections([]); return }
    let cancelled = false
    setSectionId(undefined)
    fetchSopSections({ department })
      .then((r) => { if (!cancelled) setSections((r.data || []).map((x: { id: string; name: string }) => ({ id: x.id, name: x.name }))) })
      .catch(() => { if (!cancelled) setSections([]) })
    return () => { cancelled = true }
  }, [open, department])

  const sectionOptions = useMemo(
    () => sections.map((x) => ({ value: x.id, label: x.name })),
    [sections],
  )

  useEffect(() => {
    if (!open) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopDocuments({
          keyword: keyword || undefined,
          file_type: fileType,
          department: department || undefined,
          section_id: sectionId || undefined,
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
  }, [open, keyword, fileType, department, sectionId, page, refreshTick, queryKey])

  const existing = new Set(existingDocumentIds)
  const toggle = (documents: SopDocument[], selected: boolean) => {
    const ids = new Set(documents.map((doc) => doc.id))
    setPicked((prev) => selected
      ? [...prev, ...documents.filter((doc) => !prev.some((row) => row.id === doc.id))]
      : prev.filter((row) => !ids.has(row.id)))
  }

  const stateColumn: ColumnsType<SopDocument> = [
    {
      title: '状态',
      key: 'state',
      width: 118,
      render: (_, r) => (existing.has(r.id)
        ? <ToneTag tone="neutral">已在清单里</ToneTag>
        : <span className={styles.cellMuted}>—</span>),
    },
  ]

  return (
    <Modal
      open={open}
      title="从 SOP 目录添加文件"
      width={900}
      onCancel={onClose}
      destroyOnHidden
      okText={picked.length > 0 ? `添加（${picked.length}）` : '添加'}
      okButtonProps={{ disabled: picked.length === 0 }}
      onOk={() => { onConfirm(picked); onClose() }}
    >
      <div className="flex flex-col gap-3">
        <div className={styles.toolbar}>
          <Input.Search
            allowClear
            aria-label="搜索文件"
            placeholder="搜索文件编号 / 名称"
            style={{ width: 280 }}
            onSearch={(value) => { setKeyword(value.trim()); setPage(1) }}
          />
          <Select
            style={{ width: 140 }}
            aria-label="文件类型"
            placeholder="全部类型"
            allowClear
            value={fileType}
            onChange={(value: string | undefined) => { setFileType(value || undefined); setPage(1) }}
            options={TYPE_OPTIONS}
          />
          <Select
            style={{ width: 180 }}
            aria-label="归属部门"
            placeholder="全部部门"
            allowClear
            showSearch
            optionFilterProp="label"
            value={department}
            onChange={(value: string | undefined) => { setDepartment(value || undefined); setPage(1) }}
            options={departments.map((d) => ({ value: d, label: d }))}
          />
          <Select
            style={{ width: 180 }}
            aria-label="文件板块"
            placeholder={department ? '全部板块' : '先选部门'}
            allowClear
            showSearch
            optionFilterProp="label"
            value={sectionId}
            disabled={!department}
            onChange={(value: string | undefined) => { setSectionId(value || undefined); setPage(1) }}
            options={sectionOptions}
          />
        </div>

        <Table<SopDocument>
          rowKey="id"
          size="small"
          loading={loading}
          columns={[...columns, ...stateColumn]}
          dataSource={failed ? [] : rows}
          // 列宽定死：文件名称列吃掉剩余宽度，中英文名过长时省略
          tableLayout="fixed"
          scroll={{ x: 840, y: 360 }}
          rowSelection={{
            selectedRowKeys: picked.map((doc) => doc.id),
            // 翻页后前一页勾选的记得住
            preserveSelectedRowKeys: true,
            onSelect: (record, selected) => toggle([record], selected),
            onSelectAll: (selected, _selectedRows, changeRows) => toggle(changeRows, selected),
            getCheckboxProps: (r) => ({ disabled: existing.has(r.id) }),
          }}
          locale={{
            emptyText: loading ? null : (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={failed ? 'SOP 目录没有加载出来。' : '没有符合条件的文件。'}
              >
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

        <p className={styles.hint}>
          挑中的文件追加在清单末尾，文件的编号和名称带过来后可以再改；标了「已在清单里」的文件不能再选。
        </p>
      </div>
    </Modal>
  )
}
