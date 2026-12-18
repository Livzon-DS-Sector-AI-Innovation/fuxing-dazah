'use client'

// 给板块添加文件：从 SOP 目录（主数据）里搜、勾选，加到板块下。
// 文件只能引用目录里已有的，不能在这里新建；已经在这个板块下的不能再选。

import { useEffect, useState } from 'react'
import { App, AutoComplete, Button, Empty, Input, Modal, Select, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { addSopSectionItems } from '@/actions/hr'
import { fetchSopDocuments } from '@/lib/api/hr/sopDirectory'
import type { SopDocument, SopSectionDetail } from '@/types/hr/sopDirectory'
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
  /** 正在给它添加文件的板块 */
  section: SopSectionDetail | null
  onClose: () => void
  onAdded: () => void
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
  {
    title: '已关联',
    key: 'linked',
    width: 80,
    align: 'right',
    render: (_, r) => <span className={styles.cellNum}>{r.section_count}</span>,
  },
]

export default function AddItemsModal({ open, section, onClose, onAdded }: Props) {
  const { message } = App.useApp()
  const [keyword, setKeyword] = useState('')
  const [fileType, setFileType] = useState<string | undefined>()
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<SopDocument[]>([])
  const [total, setTotal] = useState(0)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [subject, setSubject] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const queryKey = JSON.stringify([keyword, fileType, page, refreshTick])
  const loading = open && loadedKey !== queryKey

  useEffect(() => {
    if (!open) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopDocuments({
          keyword: keyword || undefined,
          file_type: fileType,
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
  }, [open, keyword, fileType, page, refreshTick, queryKey])

  const existing = new Set(
    (section?.groups ?? []).flatMap((group) => group.items.map((item) => item.sop_document_id)),
  )
  // 选已有的适用对象就并进那一组；填新的就在板块下新开一组
  const subjects = [...new Set(
    (section?.groups ?? []).flatMap((group) => (group.subject ? [group.subject] : [])),
  )]
  const stateColumn: ColumnsType<SopDocument> = [
    {
      title: '状态',
      key: 'state',
      width: 118,
      render: (_, r) => (existing.has(r.id)
        ? <ToneTag tone="neutral">已在板块下</ToneTag>
        : <span className={styles.cellMuted}>—</span>),
    },
  ]
  const tableColumns: ColumnsType<SopDocument> = [...columns, ...stateColumn]

  const handleSubmit = async () => {
    if (!section || selectedIds.length === 0) return
    setSubmitting(true)
    try {
      const res = await addSopSectionItems({
        sectionId: section.section.id,
        sopDocumentIds: selectedIds,
        subject: subject.trim() || undefined,
      })
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(res.message)
      onAdded()
    } catch (err) {
      // review 7：请求本身没跑成（断网/重启/请求被拒）时不卡加载态
      message.error(err instanceof Error ? err.message : '请求失败，请重试')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title={`给「${section?.section.name ?? ''}」添加文件`}
      width={900}
      onCancel={onClose}
      destroyOnHidden
      okText={selectedIds.length > 0 ? `添加（${selectedIds.length}）` : '添加'}
      okButtonProps={{ disabled: selectedIds.length === 0, loading: submitting }}
      onOk={() => { void handleSubmit() }}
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
        </div>

        <Table<SopDocument>
          rowKey="id"
          size="small"
          loading={loading}
          columns={tableColumns}
          dataSource={failed ? [] : rows}
          // 列宽定死：文件名称列吃掉剩余宽度，中英文名过长时省略
          tableLayout="fixed"
          scroll={{ x: 840, y: 360 }}
          rowSelection={{
            selectedRowKeys: selectedIds,
            // 翻页后前一页勾选的记得住
            preserveSelectedRowKeys: true,
            onChange: (keys) => setSelectedIds(keys.map(String)),
            getCheckboxProps: (r) => ({ disabled: existing.has(r.id) }),
          }}
          locale={{
            emptyText: loading ? null : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={failed ? 'SOP 目录没有加载出来。' : '没有符合条件的文件。'}>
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

        <div>
          <div className={styles.cellLine}>
            <span className={styles.cellMain}>放进哪个适用对象</span>
            <AutoComplete<string>
              aria-label="适用对象"
              value={subject}
              onChange={(value) => setSubject(typeof value === 'string' ? value : '')}
              placeholder="留空归入「手工添加」"
              options={subjects.map((name) => ({ value: name }))}
              allowClear
              popupMatchSelectWidth={false}
              style={{ width: 280 }}
            />
          </div>
          <p className={styles.hint}>
            板块下已有的适用对象可以直接选，文件会并入那一组；输入新的名称就在这个板块下新开一组。
            标了「已在板块下」的文件不能再选。
          </p>
        </div>
      </div>
    </Modal>
  )
}
