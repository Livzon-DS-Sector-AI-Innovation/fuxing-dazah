'use client'

// 存量劳动合同批量导入：逐份上传扫描件（PDF）→ 服务端当场识别封面姓名 / 身份证号与合同期限并对人 →
// 对照扫描件逐份确认 → 推算签订次数 → 导入。一次导入从头到尾在一个弹窗里，分四步走。
// 关掉弹窗 = 放弃这次导入：没导入的暂存文件从服务端删掉（不删的话 7 天后也会自动清理）。

import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, App, Button, Modal, Progress, Steps, Table, Upload } from 'antd'
import { InboxOutlined } from '@ant-design/icons'
import { uploadContractScan } from '@/lib/api/hr'
import {
  commitContractImport,
  discardContractScans,
  recognizeContractScans,
} from '@/actions/hr'
import {
  draftProblems, dropStaleFlags, formatSize, reviewState, SEQUENCE_FAILED_FLAG, seqBlocked,
} from '@/lib/hr'
import type { ContractImportCommitResult, ContractImportFile, ContractImportSequenceResult } from '@/types/hr'
import ContractImportReviewList, { type ReviewFilter } from './ContractImportReviewList'
import ContractImportReviewPanel, { type ReviewPatch } from './ContractImportReviewPanel'
import ContractImportSequence from './ContractImportSequence'
import type { ImportRow } from './contractImportTypes'
import { confirmAsync } from './confirm'
import styles from './laborContract.module.css'

interface Props {
  open: boolean
  onClose: () => void
  /** 导入成功后回调（刷新档案列表） */
  onImported: () => void
}

type Stage = 'upload' | 'review' | 'sequence' | 'result'

const STAGE_INDEX: Record<Stage, number> = { upload: 0, review: 1, sequence: 2, result: 3 }
const MAX_SIZE = 20 * 1024 * 1024
const MAX_FILES = 200
// 同时上传的份数：每份上传后服务端要识别几秒，几份并行既不空等也不把浏览器卡住
const MAX_CONCURRENT = 3

export default function ContractImportModal({ open, onClose, onImported }: Props) {
  // 只在打开时挂载：关掉即丢弃这一次的全部状态，下次打开是全新的一次导入
  return open ? <ImportDialog onClose={onClose} onImported={onImported} /> : null
}

/** 选了文件、还没上传完的行 */
function pendingRow(base: { id: string; filename: string; size: number }): ImportRow {
  return {
    ...base,
    storage_key: null,
    page_count: 0,
    state: 'uploading',
    error: null,
    recognized: null,
    candidates: [],
    flags: [],
    draft: { employee_number: null, term_kind: 'fixed', start_date: null, end_date: null },
    employee: null,
    id_card: '',
    confirmed: false,
    seq_manual: null,
    seq_no: null,
    seq_flags: [],
    existing_contract: null,
  }
}

/** 服务端对一份文件的结论 → 核对行：字段初值取识别结果，等人对照扫描件确认 */
function recognizedRow(data: ContractImportFile, base: { id: string; filename: string; size: number }): ImportRow {
  const failed = data.status === 'failed'
  const recognized = failed ? null : (data.recognized ?? null)
  return {
    ...pendingRow(base),
    state: 'ready',
    storage_key: data.storage_key,
    page_count: data.page_count,
    error: failed ? (data.error || '识别没做成') : null,
    recognized,
    candidates: data.candidates ?? [],
    flags: data.flags ?? [],
    draft: {
      employee_number: data.employee?.employee_number ?? null,
      term_kind: recognized?.term_kind === 'open' ? 'open' : 'fixed',
      start_date: recognized?.start_date ?? null,
      end_date: recognized?.end_date ?? null,
    },
    employee: data.employee ?? null,
    id_card: recognized?.id_card ?? '',
  }
}

function ImportDialog({ onClose, onImported }: { onClose: () => void; onImported: () => void }) {
  const { message, modal } = App.useApp()
  const [stage, setStage] = useState<Stage>('upload')
  const [rows, setRows] = useState<ImportRow[]>([])
  const [filter, setFilter] = useState<ReviewFilter>('all')
  // 正在核对的那一份（空 = 停在核对列表上）
  const [reviewId, setReviewId] = useState<string | null>(null)
  const [importing, setImporting] = useState(false)
  const [result, setResult] = useState<ContractImportCommitResult | null>(null)
  // 正在重新识别的那一行
  const [retryingId, setRetryingId] = useState<string | null>(null)

  const queueRef = useRef<{ id: string; file: File }[]>([])
  const activeRef = useRef(0)
  const counterRef = useRef(0)
  const mountedRef = useRef(true)
  // 确认框「结束导入」是稍后才点的：那时闭包里的 rows 可能已经旧了，删暂存文件按最新的行算
  const rowsRef = useRef<ImportRow[]>([])
  useEffect(() => {
    rowsRef.current = rows
  }, [rows])
  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  const uploadOne = useCallback(async (item: { id: string; file: File }) => {
    try {
      const r = await uploadContractScan(item.file)
      if (!mountedRef.current) {
        // 弹窗已经关了才传完：这份没人核对，当场从暂存区删掉
        discardContractScans([r.data.storage_key]).catch(() => undefined)
        return
      }
      setRows((prev) => prev.map((row) => (row.id === item.id ? recognizedRow(r.data, row) : row)))
    } catch (e) {
      setRows((prev) => prev.map((row) => (row.id === item.id
        ? { ...row, state: 'error', error: e instanceof Error ? e.message : '上传失败' }
        : row)))
    }
  }, [])

  /** 上传队列：空出一个位置就补上一份 */
  const pump = useCallback(() => {
    while (activeRef.current < MAX_CONCURRENT && queueRef.current.length > 0) {
      const item = queueRef.current.shift()!
      activeRef.current += 1
      void uploadOne(item).finally(() => {
        activeRef.current -= 1
        if (mountedRef.current) pump()
      })
    }
  }, [uploadOne])

  const enqueue = (files: File[]) => {
    const accepted = rows.filter((row) => row.state !== 'error').length
    let room = MAX_FILES - accepted
    const added: ImportRow[] = []
    const queue: { id: string; file: File }[] = []
    for (const file of files) {
      const base = { id: `f${++counterRef.current}`, filename: file.name, size: file.size }
      // 拖进来的不一定是 PDF（选择框按 accept 过滤了，拖拽没有）：在浏览器里先挡一道，不用等上传后被拒
      if (!/\.pdf$/i.test(file.name)) {
        added.push({ ...pendingRow(base), state: 'error', error: '只支持 PDF：图片请先合并成一个 PDF 再上传' })
      } else if (file.size > MAX_SIZE) {
        added.push({ ...pendingRow(base), state: 'error', error: '超过 20MB，请压缩后再上传' })
      } else if (room <= 0) {
        added.push({ ...pendingRow(base), state: 'error', error: `一次最多导入 ${MAX_FILES} 份，请分批导入` })
      } else {
        room -= 1
        added.push(pendingRow(base))
        queue.push({ id: base.id, file })
      }
    }
    setRows((prev) => [...prev, ...added])
    queueRef.current.push(...queue)
    pump()
  }

  /** 没导入成功的暂存文件从服务端删掉（导入成功的已经搬进正式归档） */
  const discardLeftovers = async (commit?: ContractImportCommitResult) => {
    const importedKeys = new Set((commit?.results ?? []).filter((r) => r.ok).map((r) => r.key))
    const keys = rowsRef.current
      .filter((row) => row.storage_key && !importedKeys.has(row.id))
      .map((row) => row.storage_key as string)
    if (keys.length === 0) return
    try {
      await discardContractScans(keys)
    } catch {
      // 没删掉也不影响使用：暂存文件超期后由服务端自动清理
    }
  }

  const close = () => {
    void discardLeftovers(result ?? undefined)
    onClose()
  }

  /** 有没导入的文件时先确认再关，免得核对了一半误点关掉 */
  const requestClose = () => {
    if (importing) {
      message.info('正在导入，请稍候')
      return
    }
    const hasWork = rowsRef.current.some((row) => row.state !== 'error')
    if (!hasWork || stage === 'result') {
      close()
      return
    }
    confirmAsync(modal, {
      title: '结束这次导入？',
      content: '还没导入的文件需要重新上传；核对过的内容不会保留。',
      okText: '结束导入',
      okButtonProps: { danger: true },
      onOk: () => { close() },
    })
  }

  const removeRow = async (id: string) => {
    const row = rows.find((r) => r.id === id)
    setRows((prev) => prev.filter((r) => r.id !== id))
    if (reviewId === id) setReviewId(null)
    if (row?.storage_key) {
      try {
        await discardContractScans([row.storage_key])
      } catch {
        message.warning('暂存的文件没能删掉，超期后系统会自动清理')
      }
    }
  }

  /** 识别没做成（AI 超时等）的文件重试一次：服务端这次给的结论整体替换这一行 */
  const retryRecognize = async (id: string) => {
    const row = rows.find((r) => r.id === id)
    if (!row?.storage_key) return
    setRetryingId(id)
    try {
      const r = await recognizeContractScans([{ key: id, storage_key: row.storage_key, filename: row.filename }])
      const data = r.data?.[0]
      if (data) setRows((prev) => prev.map((item) => (item.id === id ? recognizedRow(data, item) : item)))
    } catch (e) {
      message.error(e instanceof Error ? e.message : '重新识别失败')
    } finally {
      setRetryingId(null)
    }
  }

  /** 改哪一项就撤掉与它相关的旧提示；改过的行要重新确认 */
  const patchRow = useCallback((id: string, patch: ReviewPatch) => {
    setRows((prev) => prev.map((row) => {
      if (row.id !== id) return row
      return {
        ...row,
        flags: patch.dropFlags ? dropStaleFlags(row.flags, patch.dropFlags) : row.flags,
        draft: patch.draft ? { ...row.draft, ...patch.draft } : row.draft,
        employee: 'employee' in patch ? (patch.employee ?? null) : row.employee,
        confirmed: false,
      }
    }))
  }, [])

  const confirmRow = useCallback((id: string) => {
    setRows((prev) => prev.map((row) => (row.id === id ? { ...row, confirmed: true } : row)))
  }, [])

  /** 没有任何提示、字段也齐全的行一键全部确认 */
  const bulkConfirm = () => {
    setRows((prev) => prev.map((row) => (
      row.state === 'ready' && !row.confirmed
      && reviewState({ confirmed: false, problems: draftProblems(row.draft), flags: row.flags }) === 'ready'
        ? { ...row, confirmed: true }
        : row
    )))
  }

  // ── 核对阶段 ──
  const readyRows = rows.filter((row) => row.state === 'ready')
  const reviewIndex = reviewId ? readyRows.findIndex((row) => row.id === reviewId) : -1
  const reviewRow = reviewIndex >= 0 ? readyRows[reviewIndex] : null
  const unconfirmed = readyRows.filter((row) => !row.confirmed).length

  /** 确认这一份并跳到下一份还没确认的；都确认完了回到列表 */
  const confirmAndNext = (id: string) => {
    confirmRow(id)
    const index = readyRows.findIndex((row) => row.id === id)
    for (let step = 1; step <= readyRows.length; step += 1) {
      const next = readyRows[(index + step) % readyRows.length]
      if (next && !next.confirmed && next.id !== id) {
        setReviewId(next.id)
        return
      }
    }
    setReviewId(null)
    message.success('全部核对完了，下一步核对签订次数')
  }

  // ── 签订次数阶段 ──
  const confirmedRows = [...readyRows]
    .filter((row) => row.confirmed)
    .sort((a, b) => (
      (a.draft.employee_number ?? '').localeCompare(b.draft.employee_number ?? '')
      || (a.draft.start_date ?? '').localeCompare(b.draft.start_date ?? '')
    ))

  const onSequenced = useCallback((results: ContractImportSequenceResult[] | null) => {
    if (!results) {
      // 请求没成功：已确认的行一律不能导入，免得拿上一次的旧次数导进去
      setRows((prev) => prev.map((row) => (
        row.confirmed
          ? { ...row, seq_no: null, seq_flags: [SEQUENCE_FAILED_FLAG], existing_contract: null }
          : row
      )))
      return
    }
    const byKey = new Map(results.map((r) => [r.key, r]))
    setRows((prev) => prev.map((row) => {
      const item = byKey.get(row.id)
      return item
        ? { ...row, seq_no: item.seq_no, seq_flags: item.flags, existing_contract: item.existing_contract }
        : row
    }))
  }, [])

  const onManualSeq = useCallback((id: string, seqNo: number | null) => {
    setRows((prev) => prev.map((row) => (row.id === id ? { ...row, seq_manual: seqNo } : row)))
  }, [])

  const handleImport = async () => {
    const payload = confirmedRows
      .filter((row) => !seqBlocked(row))
      .map((row) => ({
        key: row.id,
        storage_key: row.storage_key!,
        filename: row.filename,
        employee_number: row.draft.employee_number!,
        start_date: row.draft.start_date!,
        end_date: row.draft.term_kind === 'open' ? null : row.draft.end_date,
        seq_no: row.seq_no!,
        existing_contract_id: row.existing_contract?.id ?? null,
      }))
    if (payload.length === 0) return
    setImporting(true)
    try {
      const r = await commitContractImport(payload)
      if (!r.ok) {
        message.error(r.error)
        return
      }
      setResult(r.data.data)
      setStage('result')
      onImported()
      void discardLeftovers(r.data.data)
    } finally {
      setImporting(false)
    }
  }

  // ── 上传阶段的进度 ──
  const uploading = rows.filter((row) => row.state === 'uploading').length
  const accepted = rows.filter((row) => row.state !== 'error').length
  const finished = accepted - uploading
  const percent = accepted === 0 ? 0 : Math.round((finished / accepted) * 100)
  const roomLeft = MAX_FILES - accepted

  const uploadColumns = [
    {
      title: '文件', key: 'file', render: (_: unknown, row: ImportRow) => (
        <div className={styles.cellStack}>
          <span className={`${styles.cellMain} ${styles.fileName}`} title={row.filename}>{row.filename}</span>
          <span className={styles.cellSub}>{formatSize(row.size)}{row.page_count ? ` · ${row.page_count} 页` : ''}</span>
        </div>
      ),
    },
    {
      title: '状态', key: 'state', width: 380, render: (_: unknown, row: ImportRow) => {
        if (row.state === 'uploading') return <span className={styles.cellMuted}>上传并识别中…</span>
        if (row.state === 'error') return <span className={styles.flagErrorText}>{row.error}</span>
        return (
          <span className={styles.cellLine}>
            <span className={styles.cellMain}>
              {row.employee ? `${row.employee.name}（${row.employee.employee_number}）` : '没有对上员工'}
            </span>
            <span className={styles.cellSub}>
              {row.recognized
                ? `${row.recognized.start_date || '起始日未识别'} 起${row.flags.length ? ` · ${row.flags.length} 条提示` : ''}`
                : row.error}
            </span>
          </span>
        )
      },
    },
    {
      title: '操作', key: 'actions', width: 88, render: (_: unknown, row: ImportRow) => (
        <Button size="small" type="link" className={styles.rowAction} danger disabled={row.state === 'uploading'}
          onClick={() => void removeRow(row.id)}>
          移除
        </Button>
      ),
    },
  ]

  const footer = stage === 'upload' ? [
    <Button key="cancel" onClick={requestClose}>取消</Button>,
    <Button key="next" type="primary" disabled={uploading > 0 || readyRows.length === 0}
      onClick={() => { setStage('review'); setReviewId(null) }}>
      下一步：核对识别结果（{readyRows.length} 份）
    </Button>,
  ] : stage === 'review' ? [
    <Button key="back" onClick={requestClose}>取消</Button>,
    <Button key="more" onClick={() => setStage('upload')}>继续添加文件</Button>,
    <Button key="next" type="primary" disabled={confirmedRows.length === 0} onClick={() => setStage('sequence')}>
      下一步：核对签订次数（已确认 {confirmedRows.length} 份）
    </Button>,
  ] : [
    <Button key="done" type="primary" onClick={close}>完成</Button>,
  ]

  const failedResults = (result?.results ?? []).filter((r) => !r.ok)

  return (
    <Modal
      open
      title="导入存量劳动合同"
      width={1180}
      // 顶上少留白：核对面按视口高度定高（见样式 .reviewLayout），留够扫描件的高度
      style={{ top: 32 }}
      onCancel={requestClose}
      // 单份核对面自带底部操作（确认 / 上一份 / 下一份），那时不再放弹窗的按钮
      footer={stage === 'sequence' || (stage === 'review' && reviewRow) ? null : footer}
      mask={{ closable: false }}
    >
      <Steps
        className={styles.importSteps}
        size="small"
        current={STAGE_INDEX[stage]}
        items={[
          { title: '上传扫描件' },
          { title: '核对识别结果' },
          { title: '核对签订次数' },
          { title: '完成' },
        ]}
      />

      {stage === 'upload' && (
        <div className="flex flex-col gap-3">
          <div className={styles.importGuide}>
            <span>一份合同一个 PDF（多页合成一个），可以一次选多个。文件名里写上姓名（如「张三劳动合同.pdf」）有助于对上员工。</span>
            <span>上传后系统自动识别封面上的姓名、身份证号和合同期限，下一步对照扫描件逐份确认。</span>
          </div>
          <Upload.Dragger
            accept=".pdf"
            multiple
            showUploadList={false}
            disabled={roomLeft <= 0}
            beforeUpload={(file, fileList) => {
              // 多选时每个文件都会各回调一次，带的是同一份整批列表：只在第一个文件那一次入队，免得同一批进两遍
              if (fileList[0] === file) enqueue(fileList)
              return Upload.LIST_IGNORE
            }}
          >
            <p className="py-2"><InboxOutlined style={{ fontSize: 40 }} /></p>
            <p className="text-sm">
              {roomLeft <= 0 ? `已达单次上限 ${MAX_FILES} 份，请先导入这一批` : '点击或拖拽劳动合同扫描件（PDF）到此处，可以一次选多个'}
            </p>
            <p className="ant-upload-hint">单个不超过 20MB，一次最多 {MAX_FILES} 份</p>
          </Upload.Dragger>

          {rows.length > 0 && (
            <>
              {/* 进度用 role=status 播报：识别全部完成时读屏也能听到，不抢焦点 */}
              <div className={styles.importProgress} role="status" aria-live="polite">
                <Progress
                  percent={percent}
                  status={uploading > 0 ? 'active' : undefined}
                  showInfo={false}
                  size="small"
                  aria-label="上传并识别进度"
                />
                <span>
                  {uploading > 0
                    ? `正在上传并识别：已完成 ${finished} / ${accepted} 份`
                    : `已识别 ${finished} 份`}
                  {rows.some((row) => row.state === 'error') && `，${rows.filter((row) => row.state === 'error').length} 份没能上传`}
                </span>
              </div>
              <Table<ImportRow>
                rowKey="id"
                size="small"
                pagination={rows.length > 20 ? { pageSize: 20, size: 'small' } : false}
                columns={uploadColumns}
                dataSource={rows}
                scroll={{ y: 320 }}
              />
            </>
          )}
        </div>
      )}

      {stage === 'review' && (
        reviewRow ? (
          <ContractImportReviewPanel
            key={reviewRow.id}
            row={reviewRow}
            position={{ index: reviewIndex + 1, total: readyRows.length }}
            hasPrev={reviewIndex > 0}
            hasNext={reviewIndex < readyRows.length - 1}
            remaining={Math.max(0, unconfirmed - (reviewRow.confirmed ? 0 : 1))}
            onBack={() => setReviewId(null)}
            onPrev={() => setReviewId(readyRows[reviewIndex - 1].id)}
            onNext={() => setReviewId(readyRows[reviewIndex + 1].id)}
            onPatch={(patch) => patchRow(reviewRow.id, patch)}
            onConfirm={() => confirmAndNext(reviewRow.id)}
            onRemove={() => void removeRow(reviewRow.id)}
            onRetry={reviewRow.error ? () => void retryRecognize(reviewRow.id) : undefined}
            retrying={retryingId === reviewRow.id}
          />
        ) : (
          <ContractImportReviewList
            rows={readyRows}
            filter={filter}
            onFilter={setFilter}
            onReview={setReviewId}
            onRemove={(id) => void removeRow(id)}
            onBulkConfirm={bulkConfirm}
          />
        )
      )}

      {stage === 'sequence' && (
        <ContractImportSequence
          rows={confirmedRows}
          onSequenced={onSequenced}
          onManualSeq={onManualSeq}
          importing={importing}
          onBack={() => { setStage('review'); setReviewId(null) }}
          onImport={() => void handleImport()}
        />
      )}

      {stage === 'result' && result && (
        <div className="flex flex-col gap-3">
          <Alert
            showIcon
            type={result.summary.failed === 0 ? 'success' : 'warning'}
            title={`已导入 ${result.summary.imported} 份${result.summary.failed > 0 ? `，失败 ${result.summary.failed} 份` : ''}`}
            description={result.summary.failed === 0
              ? '合同已建好档案并挂上扫描件，可以在劳动合同档案里查看。'
              : '失败的文件没有导入：按下面的原因处理后，可以在劳动合同档案里「录入合同」再上传扫描件。'}
          />
          {failedResults.length > 0 && (
            <Table
              rowKey="key"
              size="small"
              pagination={false}
              dataSource={failedResults}
              columns={[
                { title: '文件', dataIndex: 'filename', ellipsis: true },
                { title: '员工', dataIndex: 'employee_name', width: 120, render: (v: string | null) => v || '—' },
                { title: '失败原因', dataIndex: 'error', render: (v: string | null) => v || '—' },
              ]}
            />
          )}
        </div>
      )}
    </Modal>
  )
}
