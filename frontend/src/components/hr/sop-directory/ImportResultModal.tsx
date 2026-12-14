'use client'

// 上传导入的结果明细：读了多少份、新增更新多少、哪些被当成过时剔掉了，逐条列出来让用户核对。
// 自动识别过的东西不能只报一个数字。

import type { ReactNode } from 'react'
import { Collapse, Modal, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type {
  SopImportEntry,
  SopImportFailedFile,
  SopImportResult,
} from '@/types/hr/sopDirectory'
import { ToneTag } from './SopCells'
import styles from './sopDirectory.module.css'

/** 同一条明细可能在两份目录里各出现一次（编号相同），带上行序号做 key */
interface KeyedEntry extends SopImportEntry {
  rowKey: string
}

const entryColumns: ColumnsType<KeyedEntry> = [
  { title: '文件编号', dataIndex: 'sop_number', key: 'number', width: 170 },
  { title: '文件名称', dataIndex: 'file_name', key: 'name', render: (_, r) => r.file_name || '—' },
  { title: '岗位', dataIndex: 'position', key: 'position', width: 180, render: (_, r) => r.position || '—' },
  { title: '适用对象', dataIndex: 'group', key: 'group', width: 150, render: (_, r) => r.group || '—' },
  {
    title: '目录文件',
    dataIndex: 'file',
    key: 'file',
    width: 240,
    ellipsis: true,
    render: (_, r) => r.file || '—',
  },
]

const failedColumns: ColumnsType<SopImportFailedFile> = [
  { title: '文件', dataIndex: 'file', key: 'file' },
  {
    title: '原因',
    dataIndex: 'error',
    key: 'error',
    width: 380,
    render: (_, r) => r.error || '读取失败',
  },
]

function EntryTable({ rows }: { rows: SopImportEntry[] }) {
  const keyed: KeyedEntry[] = rows.map((row, index) => ({ ...row, rowKey: `${index}` }))
  return (
    <Table<KeyedEntry>
      rowKey="rowKey"
      size="small"
      pagination={false}
      columns={entryColumns}
      dataSource={keyed}
      scroll={{ x: 820, y: 260 }}
    />
  )
}

function TextList({ items }: { items: string[] }) {
  return (
    <ul className={`${styles.cellNum} m-0 pl-5`}>
      {items.map((text, index) => <li key={`${index}|${text}`}>{text}</li>)}
    </ul>
  )
}

interface Section {
  key: string
  label: string
  count: number
  body: ReactNode
}

function buildSections(result: SopImportResult): Section[] {
  return [
    {
      key: 'failed',
      label: `读取失败、未导入（${result.failed.length} 份）`,
      count: result.failed.length,
      body: (
        <Table<SopImportFailedFile>
          rowKey="file"
          size="small"
          pagination={false}
          columns={failedColumns}
          dataSource={result.failed}
        />
      ),
    },
    {
      key: 'skipped',
      label: `命中过时文件库、未入库（${result.skipped_obsolete.length} 条）`,
      count: result.skipped_obsolete.length,
      body: <EntryTable rows={result.skipped_obsolete} />,
    },
    {
      key: 'obsoleted',
      label: `重新上传后不再出现、已进过时文件库（${result.obsoleted.length} 条）`,
      count: result.obsoleted.length,
      body: <EntryTable rows={result.obsoleted} />,
    },
    {
      key: 'detached',
      label: `从这个岗位移除、别的岗位还在用（${result.detached.length} 条）`,
      count: result.detached.length,
      body: <EntryTable rows={result.detached} />,
    },
    {
      key: 'warnings',
      label: `需要留意的写法（${result.warnings.length} 条）`,
      count: result.warnings.length,
      body: <TextList items={result.warnings.map((w) => `${w.file}：${w.message}`)} />,
    },
  ]
}

interface Props {
  open: boolean
  /** 最后一次导入的结果；关闭后不清空（关闭动画期间还要显示） */
  result: SopImportResult | null
  department: string
  onClose: () => void
}

export default function ImportResultModal({ open, result, department, onClose }: Props) {
  const sections = result ? buildSections(result) : []
  const created = result?.positions_created ?? []

  return (
    <Modal
      open={open}
      title="导入完成"
      width={940}
      onCancel={onClose}
      onOk={onClose}
      okText="知道了"
      cancelButtonProps={{ style: { display: 'none' } }}
      destroyOnHidden
    >
      {result && (
        <div className="flex flex-col gap-4">
          <p className={styles.summary}>
            部门「{department}」：读取 {result.files - result.failed.length} / {result.files} 份文件，解析出{' '}
            {result.entries} 条文件——SOP 目录新增 {result.documents_created} 份、更新 {result.documents_updated} 份
            {created.length > 0
              ? `；新建岗位 ${created.length} 个（${created.slice(0, 6).join('、')}${created.length > 6 ? ' 等' : ''}）。`
              : '。'}
          </p>

          <div className={styles.cellLine}>
            {created.length > 0 && <ToneTag tone="progress">新建岗位 {created.length}</ToneTag>}
            {result.obsoleted.length > 0 && <ToneTag tone="warning">识别为过时 {result.obsoleted.length}</ToneTag>}
            {result.detached.length > 0 && <ToneTag tone="neutral">仅从岗位移除 {result.detached.length}</ToneTag>}
            {result.skipped_obsolete.length > 0 && (
              <ToneTag tone="neutral">命中过时库未入库 {result.skipped_obsolete.length}</ToneTag>
            )}
          </div>

          <Collapse
            // 有明细的分组默认都展开：这些是用户要逐条核对的
            defaultActiveKey={sections.filter((section) => section.count > 0).map((section) => section.key)}
            items={sections.map((section) => ({
              key: section.key,
              label: (
                <span className={section.count > 0 ? styles.cellMain : styles.cellMuted}>{section.label}</span>
              ),
              children: section.count > 0 ? section.body : <p className={styles.hint}>没有。</p>,
            }))}
          />

          {result.obsoleted.length > 0 && (
            <p className={styles.note}>
              识别错的，到「过时文件库」里找到这个编号点「移出并恢复」，文件会回到 SOP 目录和原来的岗位上。
            </p>
          )}
        </div>
      )}
    </Modal>
  )
}
