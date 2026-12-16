'use client'

// 证件批量导入：逐份上传扫描件（PDF / 图片）→ 服务端逐页识别并对上员工 →
// 一键确认 → 批量归档。对上员工的行默认勾选、折叠起来；没对上的排在前面，选一下员工再导入。
// 关掉弹窗 = 放弃这次导入：没导入的暂存文件从服务端删掉。

import { useCallback, useEffect, useMemo, useRef, useState, type Key } from 'react'
import {
  Alert, App, Button, Checkbox, DatePicker, Input, Modal, Select, Table, Tag, Tooltip, Upload,
} from 'antd'
import { InboxOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import type {
  CertificateCategory,
  CertificateImportCommitResult,
  CertificateImportCommitRow,
  CertificateImportEmployeeOption,
  CertificateImportFile,
  CertificateImportMatchKind,
  CertificateImportRow,
  CertificateImportStatus,
} from '@/types/hr'
import { CERTIFICATE_CATEGORY_LABELS } from '@/types/hr'
import { confirmAsync } from '../labor-contract/confirm'
import { stageCertificateImportFile } from '@/lib/api/hr'
import {
  commitCertificateBatchImport,
  discardCertificateImportFiles,
  fetchBatchImportEmployeeOptions,
  recognizeCertificateImportFile,
} from '@/actions/hr'
import styles from './certificates.module.css'

const CATEGORY_OPTIONS = (Object.entries(CERTIFICATE_CATEGORY_LABELS) as [CertificateCategory, string][])
  .map(([value, label]) => ({ value, label }))

// 与后端 employee_certificate 的单个文件上限、certificate_batch_import 的单批上限一致
const MAX_FILE_SIZE = 20 * 1024 * 1024
const MAX_FILES = 200
// 只收散的扫描件，不收 ZIP（可以直接多选，不用打包）
const ACCEPT = '.pdf,.jpg,.jpeg,.png,.webp'
const ACCEPT_RE = /\.(pdf|jpe?g|png|webp)$/i
// 同时上传的份数：每份只是校验入暂存，几份并行不空等
const UPLOAD_CONCURRENCY = 3
// 同时识别的份数：一份要几秒到十几秒，并行几份；再多对服务端和模型接口压力没必要
const RECOGNIZE_CONCURRENCY = 4

const STATUS_META: Record<CertificateImportStatus, { color: string; text: string }> = {
  ok: { color: 'green', text: '已归属' },
  unmatched: { color: 'red', text: '没对上员工' },
  ambiguous: { color: 'orange', text: '重名待选' },
  conflict: { color: 'volcano', text: '待确认' },
  unreliable: { color: 'default', text: '没识别出' },
}

const MATCH_LABELS: Record<Exclude<CertificateImportMatchKind, 'id_card'>, string> = {
  name: '按姓名匹配',
  filename: '按文件名匹配',
}

type Stage = 'upload' | 'review' | 'result'
type FileState = 'uploading' | 'recognizing' | 'ready' | 'failed' | 'error'

/** 导入里的一个文件：上传前是占位，入暂存后 key / storage_key 换成服务端给的 */
interface FileEntry {
  key: string
  storage_key: string | null
  filename: string
  size: number
  page_count: number
  state: FileState
  /** 没传上 / 没识别成的原因 */
  error: string | null
}

/** 确认页的行：识别行 + 日期编辑态 + 勾选 */
interface EditRow extends CertificateImportRow {
  issue_day: Dayjs | null
  expiry_day: Dayjs | null
  selected: boolean
}

interface Props {
  open: boolean
  onClose: () => void
  /** 导入成功后回调（刷新台账） */
  onImported: () => void
}

/** 简单的并发队列：空出一个位置就补下一项 */
function useQueue(concurrency: number) {
  const queueRef = useRef<(() => Promise<void>)[]>([])
  const activeRef = useRef(0)
  // 具名函数表达式：一轮任务结束后要接着排空队列，用函数名引用自己，不用外层变量
  const pump = useCallback(function pump() {
    while (activeRef.current < concurrency && queueRef.current.length > 0) {
      const task = queueRef.current.shift()
      if (!task) break
      activeRef.current += 1
      void task().finally(() => {
        activeRef.current -= 1
        pump()
      })
    }
  }, [concurrency])
  return useCallback((task: () => Promise<void>) => {
    queueRef.current.push(task)
    pump()
  }, [pump])
}

function formatSize(size: number) {
  return size >= 1024 * 1024 ? `${(size / 1024 / 1024).toFixed(1)}MB` : `${Math.max(1, Math.round(size / 1024))}KB`
}

/** 这一行存哪几页的人话写法，连续的页并成一段：[2, 3, 5] → 「存第 2–3、5 页」 */
function storedPages(pages: number[]): string {
  const sorted = [...pages].sort((a, b) => a - b)
  const parts: string[] = []
  let start = sorted[0]
  let end = sorted[0]
  for (const page of sorted.slice(1)) {
    if (page === end + 1) {
      end = page
    } else {
      parts.push(start === end ? `${start}` : `${start}–${end}`)
      start = end = page
    }
  }
  parts.push(start === end ? `${start}` : `${start}–${end}`)
  return `存第 ${parts.join('、')} 页`
}

/** 服务端的识别行 → 确认页的行：对上员工的默认勾选，没对上的选人后再勾 */
function toEditRow(row: CertificateImportRow): EditRow {
  return {
    ...row,
    issue_day: row.issue_date ? dayjs(row.issue_date) : null,
    expiry_day: row.expiry_date ? dayjs(row.expiry_date) : null,
    selected: row.status === 'ok',
  }
}

/** 证件批量导入：上传 → 自动识别归属 → 一键确认 → 归档 */
export default function CertificateBatchImportModal({ open, onClose, onImported }: Props) {
  const { message: msg, modal } = App.useApp()
  const [stage, setStage] = useState<Stage>('upload')
  const [entries, setEntries] = useState<FileEntry[]>([])
  const [rows, setRows] = useState<EditRow[]>([])
  const [result, setResult] = useState<CertificateImportCommitResult | null>(null)
  const [committing, setCommitting] = useState(false)

  // 补选员工：搜索结果累积进池子，供各行 Select 复用
  const [employeePool, setEmployeePool] = useState<Record<string, CertificateImportEmployeeOption>>({})
  const searchTimer = useRef<ReturnType<typeof setTimeout>>(undefined)

  // 每次打开弹窗是全新的一次导入：关掉后还在途的请求回来时，按会话号认出「已经不是这一次了」
  const sessionRef = useRef(0)
  const counterRef = useRef(0)
  // 确认框「结束导入」是稍后才点的：那时闭包里的 entries 可能已经旧了，删暂存文件按最新的算
  const entriesRef = useRef<FileEntry[]>([])
  useEffect(() => { entriesRef.current = entries }, [entries])

  const enqueueUpload = useQueue(UPLOAD_CONCURRENCY)
  const enqueueRecognize = useQueue(RECOGNIZE_CONCURRENCY)

  const patchEntry = useCallback((key: string, patch: Partial<FileEntry>) => {
    setEntries(prev => prev.map(entry => (entry.key === key ? { ...entry, ...patch } : entry)))
  }, [])

  /** 没导入的暂存文件从服务端删掉；没删掉也不影响使用 */
  const discard = (keys: (string | null)[]) => {
    const list = keys.filter((key): key is string => Boolean(key))
    if (list.length === 0) return
    void discardCertificateImportFiles(list).catch(() => undefined)
  }

  // ── 上传 + 识别 ──

  const recognize = (file: Pick<CertificateImportFile, 'key' | 'storage_key' | 'filename'>) => {
    const session = sessionRef.current
    enqueueRecognize(async () => {
      const r = await recognizeCertificateImportFile(file)
      if (session !== sessionRef.current) {
        discard([file.storage_key])  // 弹窗关了才识别完：这份没人核对，当场从暂存区删掉
        return
      }
      // 识别途中点了「移除」：文件已从暂存区删掉，这一份的行不再回填确认页
      if (!entriesRef.current.some(entry => entry.key === file.key)) return
      if (!r.ok) {
        patchEntry(file.key, { state: 'failed', error: r.error })
        return
      }
      if (r.data.status === 'failed') {
        patchEntry(file.key, { state: 'failed', error: r.data.error || '识别没做成' })
        return
      }
      // 重试成功：先去掉这一份上一次识别出的行
      setRows(prev => [...prev.filter(row => row.key !== file.key), ...r.data.rows.map(toEditRow)])
      patchEntry(file.key, { state: 'ready', error: null })
    })
  }

  const uploadOne = async (placeholderKey: string, file: File) => {
    const session = sessionRef.current
    const r = await stageCertificateImportFile(file)
    if (session !== sessionRef.current) {
      if (r.ok) discard(r.data.staged.map(staged => staged.storage_key))  // 弹窗关了才传完
      return
    }
    if (!r.ok) {
      patchEntry(placeholderKey, { state: 'error', error: r.error })
      return
    }
    const invalid: FileEntry[] = r.data.invalid.map(item => ({
      key: `x${++counterRef.current}`, storage_key: null, filename: item.filename,
      size: 0, page_count: 0, state: 'error', error: item.error,
    }))
    const staged: FileEntry[] = r.data.staged.map(item => ({
      key: item.key, storage_key: item.storage_key, filename: item.filename,
      size: item.size, page_count: item.page_count, state: 'recognizing', error: null,
    }))
    setEntries(prev => prev.flatMap(entry => (
      entry.key === placeholderKey ? [...staged, ...invalid] : [entry]
    )))
    r.data.staged.forEach(recognize)
  }

  const enqueue = (files: File[]) => {
    const accepted = entries.filter(entry => entry.state !== 'error').length
    let room = MAX_FILES - accepted
    const added: FileEntry[] = []
    for (const file of files) {
      const key = `u${++counterRef.current}`
      const name = file.name
      // 拖进来的不一定是支持的类型（选择框按 accept 过滤了，拖拽没有）：在浏览器里先挡一道
      if (!ACCEPT_RE.test(name)) {
        added.push({ key, storage_key: null, filename: name, size: file.size, page_count: 0, state: 'error', error: '只支持 PDF 或图片；ZIP 包请先解压，再选里面的扫描件' })
      } else if (file.size > MAX_FILE_SIZE) {
        // 超限不要发出去：请求体会被 Next 按上限截断，用户看到的只会是英文「Unexpected end of form」
        added.push({ key, storage_key: null, filename: name, size: file.size, page_count: 0, state: 'error', error: '单个文件不能超过 20MB' })
      } else if (room <= 0) {
        added.push({ key, storage_key: null, filename: name, size: file.size, page_count: 0, state: 'error', error: `一次最多导入 ${MAX_FILES} 个文件，请分批导入` })
      } else {
        room -= 1
        added.push({ key, storage_key: null, filename: name, size: file.size, page_count: 0, state: 'uploading', error: null })
        enqueueUpload(() => uploadOne(key, file))
      }
    }
    setEntries(prev => [...prev, ...added])
  }

  /** 识别没做成（AI 超时等）的文件重试一次 */
  const retry = (entry: FileEntry) => {
    if (!entry.storage_key) return
    patchEntry(entry.key, { state: 'recognizing', error: null })
    recognize({ key: entry.key, storage_key: entry.storage_key, filename: entry.filename })
  }

  const removeEntry = (entry: FileEntry) => {
    setEntries(prev => prev.filter(item => item.key !== entry.key))
    setRows(prev => prev.filter(row => row.key !== entry.key))
    discard([entry.storage_key])
  }

  // ── 确认页 ──

  // 同一员工同类别出现多行（两份文件里都有同一个人的身份证）：只允许勾选第一行
  const dupRows = useMemo(() => {
    const seen = new Set<string>()
    const dup = new Set<string>()
    for (const r of rows) {
      const empId = r.employee?.id
      if (!empId) continue
      const pair = `${empId}|${r.category}`
      if (seen.has(pair)) dup.add(r.row_id)
      seen.add(pair)
    }
    return dup
  }, [rows])

  // 一份文件里有多类证件、被拆成多行：标出来，解释同一个文件名为什么重复出现
  const splitFileKeys = useMemo(() => {
    const count = new Map<string, number>()
    for (const r of rows) count.set(r.key, (count.get(r.key) ?? 0) + 1)
    return new Set([...count].filter(([, n]) => n > 1).map(([key]) => key))
  }, [rows])

  const isSelectable = (r: EditRow) =>
    Boolean(r.storage_key) && Boolean(r.employee?.id) && !dupRows.has(r.row_id)

  const autoRows = useMemo(() => rows.filter(r => r.status === 'ok'), [rows])
  const attentionRows = useMemo(() => rows.filter(r => r.status !== 'ok'), [rows])
  const selectedRows = rows.filter(r => r.selected && isSelectable(r))

  const patchRow = (rowId: string, patch: Partial<EditRow>) =>
    setRows(prev => prev.map(r => (r.row_id === rowId ? { ...r, ...patch } : r)))

  /** 改一个表的勾选：只动这个表里的行，另一个表的勾选不变 */
  const selectRows = (subset: EditRow[], keys: Key[]) => {
    const picked = new Set(keys)
    const ids = new Set(subset.map(r => r.row_id))
    setRows(prev => prev.map(r => (ids.has(r.row_id) ? { ...r, selected: picked.has(r.row_id) } : r)))
  }

  const searchEmployees = (kw: string) => {
    clearTimeout(searchTimer.current)
    searchTimer.current = setTimeout(async () => {
      try {
        const r = await fetchBatchImportEmployeeOptions(kw.trim() || undefined)
        setEmployeePool(prev => {
          const next = { ...prev }
          for (const o of r.data || []) next[o.id] = o
          return next
        })
      } catch { /* 搜索失败不打断编辑 */ }
    }, 300)
  }

  const optionsFor = (r: EditRow): { value: string; label: string; option: CertificateImportEmployeeOption }[] => {
    const pool: CertificateImportEmployeeOption[] = [...r.candidates]
    if (r.employee) pool.push(r.employee)
    if (r.employee?.id && employeePool[r.employee.id]) pool.push(employeePool[r.employee.id])
    const seen = new Set<string>()
    return pool
      .filter(o => (seen.has(o.id) ? false : (seen.add(o.id), true)))
      .map(o => ({
        value: o.id,
        label: `${o.name}（${o.employee_number || '-'} / ${o.department || '-'}）`,
        option: o,
      }))
  }

  const handleCommit = async () => {
    const payload: CertificateImportCommitRow[] = selectedRows.map(r => ({
      storage_key: r.storage_key,
      filename: r.filename,
      employee_id: r.employee!.id,
      category: r.category,
      certificate_name: r.certificate_name,
      certificate_no: r.certificate_no?.trim() || null,
      issue_date: r.issue_day?.format('YYYY-MM-DD') ?? null,
      expiry_date: r.is_permanent ? null : (r.expiry_day?.format('YYYY-MM-DD') ?? null),
      is_permanent: r.is_permanent,
      remark: r.remark,
      pages: r.pages,
    }))
    if (payload.length === 0) return
    setCommitting(true)
    try {
      const r = await commitCertificateBatchImport(payload)
      if (!r.ok) {
        msg.error(r.error)
        return
      }
      setResult(r.data)
      setStage('result')
      onImported()
      // 没勾选、没导入成功的行的暂存件此刻就清掉，不等关弹窗
      discard(entriesRef.current.map(entry => entry.storage_key))
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '导入失败')
    } finally {
      setCommitting(false)
    }
  }

  // ── 关闭 ──

  const close = () => {
    sessionRef.current += 1
    // 导入成功的暂存件服务端已经清了，这里删的是没导入的
    discard(entriesRef.current.map(entry => entry.storage_key))
    setStage('upload')
    setEntries([])
    setRows([])
    setEmployeePool({})
    setResult(null)
    onClose()
  }

  /** 有没导入的文件时先确认再关，免得识别了好一会儿被误点关掉 */
  const requestClose = () => {
    if (committing) {
      msg.info('正在导入，请稍候')
      return
    }
    const hasWork = entriesRef.current.some(entry => entry.state !== 'error')
    if (!hasWork || stage === 'result') {
      close()
      return
    }
    confirmAsync(modal, {
      title: '结束这次导入？',
      content: '还没导入的文件需要重新上传；识别过的内容不会保留。',
      okText: '结束导入',
      okButtonProps: { danger: true },
      onOk: () => { close() },
    })
  }

  // ── 上传阶段的进度与文件表 ──

  const busy = entries.filter(entry => entry.state === 'uploading' || entry.state === 'recognizing').length
  const done = entries.length - busy
  const notRecognized = entries.filter(entry => entry.state === 'failed' || entry.state === 'error').length
  const roomLeft = MAX_FILES - entries.filter(entry => entry.state !== 'error').length

  const fileColumns = [
    {
      title: '文件', key: 'file', ellipsis: true, render: (_: unknown, entry: FileEntry) => (
        <div className={styles.cellStack}>
          <span className={styles.cellName}>{entry.filename}</span>
          {entry.page_count > 0 && (
            <span className={styles.cellSub}>{formatSize(entry.size)} · {entry.page_count} 页</span>
          )}
        </div>
      ),
    },
    {
      title: '状态', key: 'state', width: 420, render: (_: unknown, entry: FileEntry) => {
        if (entry.state === 'uploading') return <span className={styles.cellMuted}>上传中…</span>
        if (entry.state === 'recognizing') return <span className={styles.cellMuted}>识别中…</span>
        if (entry.state === 'failed' || entry.state === 'error') {
          return (
            <div className={styles.cellLine}>
              <span className={styles.cellSub} title={entry.error ?? undefined}>{entry.error}</span>
              {entry.state === 'failed' && (
                <Button size="small" type="link" className={styles.rowAction} onClick={() => retry(entry)}>
                  重新识别
                </Button>
              )}
            </div>
          )
        }
        const mine = rows.filter(row => row.key === entry.key)
        const okCount = mine.filter(row => row.status === 'ok').length
        return (
          <span>
            {okCount > 0 && <Tag color="green">已归属 {okCount} 项</Tag>}
            {mine.length - okCount > 0 && <Tag color="orange">需处理 {mine.length - okCount} 项</Tag>}
          </span>
        )
      },
    },
    {
      title: '操作', key: 'actions', width: 88, render: (_: unknown, entry: FileEntry) => (
        <Button size="small" type="link" className={styles.rowAction} danger
          disabled={entry.state === 'uploading'}
          onClick={() => removeEntry(entry)}>
          移除
        </Button>
      ),
    },
  ]

  // ── 确认页的表 ──

  const columns = [
    {
      title: '文件名', dataIndex: 'filename', width: 200, ellipsis: true,
      render: (v: string, r: EditRow) => {
        // 一份文件拆成多行时，写明这一行存的是第几页，免得看着像同一个文件存了两遍
        const split = splitFileKeys.has(r.key)
        return (
          <Tooltip title={split ? `${v}（一份文件里有多类证件，已按类别拆成多行，入库时各存各的页）` : v}>
            <div className={styles.cellStack}>
              <span className={styles.cellName}>
                {v}
                {split && <Tag style={{ marginInlineStart: 4, marginInlineEnd: 0 }}>多类</Tag>}
              </span>
              {split && r.pages.length > 0 && <span className={styles.cellSub}>{storedPages(r.pages)}</span>}
            </div>
          </Tooltip>
        )
      },
    },
    {
      title: '状态', dataIndex: 'status', width: 210,
      render: (status: CertificateImportStatus, r: EditRow) => (
        <div className={styles.cellStack}>
          <span className={styles.cellLine}>
            <Tooltip title={r.error || undefined}>
              <Tag color={STATUS_META[status].color}>{STATUS_META[status].text}</Tag>
            </Tooltip>
            {status === 'ok' && r.match_kind && r.match_kind !== 'id_card' && (
              <Tooltip title="证件上没有可用的身份证号，是按姓名或文件名对上员工的，请留意是不是本人">
                <Tag color="gold">{MATCH_LABELS[r.match_kind]}</Tag>
              </Tooltip>
            )}
          </span>
          {r.notes.map(note => (
            <span key={note} className={styles.cellSub} title={note}>{note}</span>
          ))}
          {r.pending.length > 0 && (
            <span className={styles.cellSub}>待补：{r.pending.join('、')}</span>
          )}
        </div>
      ),
    },
    {
      title: '员工', key: 'employee', width: 230,
      render: (_: unknown, r: EditRow) => {
        if (r.status === 'ok' && r.employee) {
          return (
            <div className={styles.cellStack}>
              <span className={styles.cellMain}>{r.employee.name}</span>
              <span className={styles.cellSub}>
                {r.employee.employee_number || '-'} / {r.employee.department || '-'}
              </span>
            </div>
          )
        }
        const options = optionsFor(r)
        return (
          <Select showSearch allowClear filterOption={false}
            placeholder="搜索姓名/工号选员工" style={{ width: '100%' }}
            value={r.employee?.id ?? undefined}
            onSearch={searchEmployees}
            onChange={v => patchRow(r.row_id, {
              employee: options.find(o => o.value === v)?.option ?? null,
              // 选好人就默认勾上：这一行正是用户特意补的，不勾等于白选
              selected: Boolean(v),
              replaces: null,
            })}
            options={options} />
        )
      },
    },
    {
      title: '类别', dataIndex: 'category', width: 140,
      render: (v: CertificateCategory, r: EditRow) => (
        <Select style={{ width: '100%' }} status={r.category_matched ? undefined : 'warning'}
          value={v} options={CATEGORY_OPTIONS}
          onChange={val => patchRow(r.row_id, { category: val, replaces: null })} />
      ),
    },
    {
      title: '证号', key: 'certificate_no', width: 180,
      render: (_: unknown, r: EditRow) => (
        <Input maxLength={64} allowClear placeholder={r.pending.length > 0 && !r.certificate_no ? '待补' : '可空'}
          value={r.certificate_no ?? ''}
          onChange={e => patchRow(r.row_id, { certificate_no: e.target.value })} />
      ),
    },
    {
      title: '发证日期', key: 'issue_date', width: 130,
      render: (_: unknown, r: EditRow) => (
        <DatePicker style={{ width: '100%' }} value={r.issue_day}
          onChange={d => patchRow(r.row_id, { issue_day: d })} />
      ),
    },
    {
      title: '有效期', key: 'expiry_date', width: 130,
      render: (_: unknown, r: EditRow) => (
        <DatePicker style={{ width: '100%' }} value={r.expiry_day}
          disabled={r.is_permanent}
          onChange={d => patchRow(r.row_id, { expiry_day: d })} />
      ),
    },
    {
      title: '长期', key: 'is_permanent', width: 55, align: 'center' as const,
      render: (_: unknown, r: EditRow) => (
        <Checkbox checked={r.is_permanent}
          onChange={e => patchRow(r.row_id, { is_permanent: e.target.checked, expiry_day: null })} />
      ),
    },
    {
      title: '换证', key: 'replaces', width: 90,
      render: (_: unknown, r: EditRow) => {
        if (r.replaces) {
          return (
            <Tooltip title={`该员工该类别已有 v${r.replaces.version_no}（有效期 ${r.replaces.is_permanent ? '长期' : r.replaces.expiry_date || '-'}），导入后旧版本转历史`}>
              <Tag color="orange">替换 v{r.replaces.version_no}</Tag>
            </Tooltip>
          )
        }
        return dupRows.has(r.row_id) ? (
          <Tooltip title="同一员工同一类别只能导入一个文件，这一行不能导入">
            <Tag color="red">同批重复</Tag>
          </Tooltip>
        ) : '-'
      },
    },
  ]

  // ── 确认页的汇总 ──

  const fileCount = new Set(rows.map(r => r.key)).size
  const attentionParts: string[] = []
  for (const [status, label] of [
    ['unmatched', '没对上员工'], ['ambiguous', '重名待选'], ['conflict', '需要确认'], ['unreliable', '没识别出'],
  ] as [CertificateImportStatus, string][]) {
    const count = rows.filter(r => r.status === status).length
    if (count > 0) attentionParts.push(`${label} ${count} 行`)
  }
  const byOtherClue = autoRows.filter(r => r.match_kind !== 'id_card').length
  const replacesCount = rows.filter(r => r.replaces).length
  const pendingCount = rows.filter(r => r.pending.length > 0).length
  const importableKeys = new Set(selectedRows.map(r => r.row_id))

  const employeeName = (r: CertificateImportCommitResult['results'][number]) => r.employee_name || '-'

  const footer = stage === 'upload' ? [
    <Button key="cancel" onClick={requestClose}>取消</Button>,
    <Button key="next" type="primary" disabled={busy > 0 || rows.length === 0}
      onClick={() => setStage('review')}>
      下一步：确认导入（已勾选 {selectedRows.length} 件）
    </Button>,
  ] : stage === 'review' ? [
    <Button key="cancel" onClick={requestClose}>取消</Button>,
    <Button key="more" onClick={() => setStage('upload')}>继续添加文件</Button>,
    <Button key="ok" type="primary" loading={committing}
      disabled={selectedRows.length === 0} onClick={() => void handleCommit()}>
      确认导入（{selectedRows.length} 件）
    </Button>,
  ] : [
    <Button key="close" type="primary" onClick={close}>完成</Button>,
  ]

  return (
    <Modal
      title="证件批量导入"
      open={open}
      width={1280}
      destroyOnHidden
      onCancel={requestClose}
      mask={{ closable: false }}
      footer={footer}
    >
      {stage === 'upload' && (
        <div>
          {/* 怎么做是先后顺序，写成三步；每步一句话 */}
          <ol className={styles.importSteps}>
            <li>选扫描件：PDF 或图片，可以一次选多个。文件名不用改。</li>
            <li>上传后系统逐页识别证件内容：有身份证的按身份证号对员工，没有身份证的按证件上的姓名对。每份大约 10 秒。</li>
            <li>对上员工的已经默认勾选。没对上的选一下员工，核对后点「确认导入」。</li>
          </ol>
          <Upload.Dragger accept={ACCEPT} multiple showUploadList={false}
            disabled={roomLeft <= 0}
            beforeUpload={(file, fileList) => {
              // 多选时每个文件都会各回调一次，带的是同一份整批列表：只在第一个文件那一次入队
              if (fileList[0] === file) enqueue(fileList as unknown as File[])
              return Upload.LIST_IGNORE
            }}>
            <p className="py-2"><InboxOutlined style={{ fontSize: 40 }} /></p>
            <p className="text-sm">
              {roomLeft <= 0 ? `已达单次上限 ${MAX_FILES} 个文件，请先导入这一批` : '把扫描件拖到这里，或点击选择，可以一次选多个'}
            </p>
            <p className="text-xs text-[var(--color-steel)]">单个文件不超过 20MB（图片 / PDF）；ZIP 包请先解压</p>
          </Upload.Dragger>

          {entries.length > 0 && (
            <>
              {/* 进度用 role=status 播报：识别全部完成时读屏也能听到，不抢焦点 */}
              <div className={styles.importProgress} role="status" aria-live="polite">
                <progress value={done} max={entries.length} aria-label="上传并识别进度" />
                <span>
                  {busy > 0
                    ? `正在上传并识别：已完成 ${done} / ${entries.length} 份`
                    : `已处理 ${entries.length} 份`}
                  {notRecognized > 0 && `，${notRecognized} 份没能识别`}
                </span>
              </div>
              <Table<FileEntry> size="small" rowKey="key" columns={fileColumns} dataSource={entries}
                pagination={entries.length > 10 ? { pageSize: 10, size: 'small' } : false}
                scroll={{ y: 320 }} />
            </>
          )}
        </div>
      )}

      {stage === 'review' && (
        <div className="space-y-3">
          {/* antd v6 标题属性是 title；message 已弃用，dev 下每次渲染都会 console.error，
              这条告警会带着这条 <Alert> 的位置进 Next 的报错代码框，直接打崩 dev 服务 */}
          <Alert
            type={attentionRows.length > 0 ? 'warning' : 'info'}
            showIcon
            title={
              <span>
                共 {fileCount} 个文件、{rows.length} 行。已自动归属 {autoRows.length} 行并默认勾选
                {byOtherClue > 0 && `（其中 ${byOtherClue} 行是按姓名或文件名对的，标着「按姓名匹配」）`}。
                {attentionParts.length > 0 && ` 有 ${attentionRows.length} 行需要处理：${attentionParts.join('、')}。`}
                {replacesCount > 0 && ` 其中 ${replacesCount} 行会替换员工已有的同类证件，旧版本保留为历史版本。`}
                {pendingCount > 0 && ` 有 ${pendingCount} 行的字段没读准（标着「待补」），可以补填，也可以导入后再更正。`}
              </span>
            }
          />
          {attentionRows.length > 0 && (
            <Table<EditRow> size="small" rowKey="row_id" columns={columns} dataSource={attentionRows}
              scroll={{ x: 1310 }} pagination={attentionRows.length > 20 ? { pageSize: 20, size: 'small' } : false}
              rowSelection={{
                selectedRowKeys: attentionRows.filter(r => importableKeys.has(r.row_id)).map(r => r.row_id),
                getCheckboxProps: r => ({ disabled: !isSelectable(r) }),
                onChange: keys => selectRows(attentionRows, keys),
              }} />
          )}
          {autoRows.length > 0 && (
            <details className={styles.importAutoGroup}>
              <summary>已自动归属的 {autoRows.length} 行（已默认勾选，可展开核对）</summary>
              <Table<EditRow> size="small" rowKey="row_id" columns={columns} dataSource={autoRows}
                scroll={{ x: 1310 }} pagination={autoRows.length > 20 ? { pageSize: 20, size: 'small' } : false}
                rowSelection={{
                  selectedRowKeys: autoRows.filter(r => importableKeys.has(r.row_id)).map(r => r.row_id),
                  getCheckboxProps: r => ({ disabled: !isSelectable(r) }),
                  onChange: keys => selectRows(autoRows, keys),
                }} />
            </details>
          )}
        </div>
      )}

      {stage === 'result' && result && (
        <div className="space-y-3">
          <Alert showIcon
            type={result.summary.failed === 0 ? 'success' : 'warning'}
            title={`已导入 ${result.summary.imported} 件${result.summary.failed > 0 ? `，失败 ${result.summary.failed} 件` : ''}`}
            description={result.summary.failed === 0
              ? '证件已按员工和类别归档。员工已有同类证件的，这次导入的成为新版本，旧版本在证件详情里可以查看。'
              : '失败的按下面的原因处理后，到员工档案的「证件档案」里单独上传。'} />
          {result.summary.failed > 0 && (
            <Table size="small" rowKey={r => `${r.filename}|${r.category_label}`} pagination={false}
              dataSource={result.results.filter(r => !r.ok)}
              columns={[
                { title: '文件名', dataIndex: 'filename', ellipsis: true },
                { title: '员工', dataIndex: 'employee_name', width: 110, render: employeeName },
                { title: '类别', dataIndex: 'category_label', width: 130 },
                { title: '失败原因', dataIndex: 'error', ellipsis: true },
              ]} />
          )}
        </div>
      )}
    </Modal>
  )
}
