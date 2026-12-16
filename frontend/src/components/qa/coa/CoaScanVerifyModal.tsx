'use client'

import { useEffect, useRef, useState } from 'react'
import { App, Button, Modal, Select, Spin, Table, Tag, Upload } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  CheckCircleFilled,
  CloseCircleFilled,
  ExclamationCircleFilled,
  FilePdfOutlined,
  InboxOutlined,
  LoadingOutlined,
  MinusCircleFilled,
  ReloadOutlined,
} from '@ant-design/icons'
import { verifyCoaScans } from '@/lib/api/qa'
import type { CoaScanSignRow, CoaScanVerifyResult } from '@/types/qa'
import {
  SEVERITY_LABELS,
  STATUS_LABELS,
  STATUS_META,
  chunk,
  detailRows,
  formatElapsed,
  groupFindings,
  signatureCellText,
  standardOptionLabel,
  statusExplanation,
  statusTitle,
} from './coaScanVerifyModel'
import type { ScanDetailRow, ScanTone } from './coaScanVerifyModel'
import styles from './CoaScanVerifyModal.module.css'

const Dragger = Upload.Dragger

const TONE_ICON: Record<ScanTone, React.ReactNode> = {
  success: <CheckCircleFilled />,
  warning: <ExclamationCircleFilled />,
  error: <CloseCircleFilled />,
  neutral: <MinusCircleFilled />,
}

/** 一份文件的全部状态都在父组件的条目里，切换文件时结果不丢。 */
interface ScanEntry {
  id: string
  file: File
  status: 'queued' | 'verifying' | 'done'
  result: CoaScanVerifyResult | null
}

function failedResult(filename: string, error: string): CoaScanVerifyResult {
  return {
    filename,
    status: 'failed',
    error,
    page_count: 0,
    fallback_pages: [],
    report: null,
    standard: null,
    standard_candidates: [],
    fields: [],
    items: [],
    conclusion: null,
    signature: null,
    findings: [],
    counts: { fail: 0, review: 0, info: 0 },
    elapsed_ms: 0,
  }
}

function describeError(error: unknown): string {
  if (error instanceof DOMException && error.name === 'TimeoutError') {
    return '校验超时，请重试，或减少一次上传的份数'
  }
  return error instanceof Error && error.message ? error.message : '请稍后重试'
}

/** 不是 PDF 的文件在发请求之前就拦下，直接给一条失败结果，省得用户白等。 */
function isPdf(file: File) {
  return /\.pdf$/i.test(file.name)
}

const fileKey = (file: File) => `${file.name}|${file.size}|${file.lastModified}`

/** 扫描页预览：object URL 的创建与释放都留在 effect 里，不在渲染期产生副作用。 */
function ScanPreview({ file }: { file: File }) {
  const frameRef = useRef<HTMLIFrameElement>(null)
  useEffect(() => {
    const url = URL.createObjectURL(file)
    const frame = frameRef.current
    if (frame) frame.src = `${url}#toolbar=0&navpanes=0&view=FitH`
    return () => URL.revokeObjectURL(url)
  }, [file])
  return <iframe ref={frameRef} className={styles.preview} title={`${file.name} 扫描页预览`} />
}

/** 校验中 / 失败 / 重新校验时结果区的那块占位。 */
function StateBlock({ icon, title, children }: { icon: React.ReactNode; title: string; children?: React.ReactNode }) {
  return (
    <div className={styles.stateBlock} role="status">
      {icon}
      <b>{title}</b>
      {children}
    </div>
  )
}

export function CoaScanVerifyModal({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp()
  const [entries, setEntries] = useState<ScanEntry[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)
  // 没对上标准时，用户为当前这份文件挑的标准（重新校验时带上）
  const [pickedStandard, setPickedStandard] = useState<string | undefined>(undefined)
  const [rerunningId, setRerunningId] = useState<string | null>(null)
  const [showAll, setShowAll] = useState(false)
  // 在途请求：关弹窗时一并中止；只在事件回调与异步回调里读写
  const controllers = useRef(new Set<AbortController>())
  const entrySeq = useRef(0)
  const pendingBatch = useRef<File[]>([])
  const railRef = useRef<HTMLElement>(null)

  const patchEntry = (id: string, patch: Partial<ScanEntry>) =>
    setEntries((prev) => prev.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)))

  /** 一批文件按 SCAN_CHUNK_SIZE 分批提交，逐批把结果写回条目。 */
  const run = async (batch: ScanEntry[], standardId?: string | null) => {
    const controller = new AbortController()
    controllers.current.add(controller)
    try {
      for (const part of chunk(batch)) {
        if (controller.signal.aborted) return
        part.forEach((entry) => patchEntry(entry.id, { status: 'verifying', result: null }))
        try {
          const results = await verifyCoaScans(
            part.map((entry) => entry.file),
            standardId,
            controller.signal
          )
          results.forEach((result, index) => patchEntry(part[index].id, { status: 'done', result }))
        } catch (error) {
          if (controller.signal.aborted) return
          const text = describeError(error)
          part.forEach((entry) =>
            patchEntry(entry.id, { status: 'done', result: failedResult(entry.file.name, text) })
          )
          message.error(`有 ${part.length} 份没有校验成：${text}`)
        }
      }
    } finally {
      controllers.current.delete(controller)
    }
  }

  const addFiles = (picked: File[]) => {
    const seen = new Set(entries.map((entry) => fileKey(entry.file)))
    const fresh = picked.filter((file) => {
      const key = fileKey(file)
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
    if (fresh.length < picked.length) {
      message.info(`已跳过 ${picked.length - fresh.length} 个重复文件`)
    }
    if (!fresh.length) return
    const added: ScanEntry[] = fresh.map((file) => {
      entrySeq.current += 1
      const rejected = !isPdf(file)
      return {
        id: `e${entrySeq.current}`,
        file,
        status: rejected ? 'done' : 'queued',
        result: rejected ? failedResult(file.name, '校验报告只支持 PDF 文件（盖章签字后的 COA 扫描件）') : null,
      }
    })
    setEntries((prev) => [...prev, ...added])
    setCurrentId((prev) => prev ?? added[0].id)
    const queued = added.filter((entry) => entry.status === 'queued')
    if (queued.length) void run(queued)
  }

  /** 没对上标准 / 校验失败的文件：按用户选的标准（或不带标准）重新校验这一份。 */
  const rerun = async (entry: ScanEntry, standardId?: string | null) => {
    const controller = new AbortController()
    controllers.current.add(controller)
    setRerunningId(entry.id)
    try {
      const [result] = await verifyCoaScans([entry.file], standardId, controller.signal)
      patchEntry(entry.id, { status: 'done', result })
      setShowAll(false)
    } catch (error) {
      if (!controller.signal.aborted) message.error(describeError(error))
    } finally {
      controllers.current.delete(controller)
      setRerunningId(null)
    }
  }

  const goTo = (id: string) => {
    if (id === currentId) return
    setCurrentId(id)
    setPickedStandard(undefined)
    setShowAll(false)
  }

  // 当前项变动时把它滚进文件列表的可视区
  useEffect(() => {
    railRef.current
      ?.querySelector('[aria-current="true"]')
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [currentId])

  const close = () => {
    controllers.current.forEach((controller) => controller.abort())
    controllers.current.clear()
    onClose()
  }

  const openInNewTab = (file: File) => {
    const url = URL.createObjectURL(file)
    // noopener 下拿不到新标签页的引用，返回值只用来判断有没有被浏览器拦截
    if (!window.open(url, '_blank', 'noopener')) {
      URL.revokeObjectURL(url)
      message.warning('浏览器拦截了新窗口，请允许本站弹出窗口后重试')
      return
    }
    // 新标签页读完之前不能回收；一分钟后再放
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }

  const current = entries.find((entry) => entry.id === currentId) ?? null
  const doneCount = entries.filter((entry) => entry.status === 'done').length
  const busy = entries.some((entry) => entry.status !== 'done')
  const problemCount = current?.result ? detailRows(current.result, false).length : 0

  return (
    <Modal
      title="校验报告"
      open
      width={1360}
      centered
      onCancel={close}
      mask={{ closable: !busy }}
      keyboard={!busy}
      footer={
        <div className={styles.footer}>
          <span className={styles.footerNote}>校验结果不保存；识别可能有偏差，结论以纸质原件为准。</span>
          <Button onClick={close}>关闭</Button>
        </div>
      }
    >
      <p className={styles.lead}>
        上传盖章签字后的 COA 扫描件，对照客户标准核一遍检测结果、必填内容和签字栏。
      </p>
      {/* 整块拖拽区（还没选文件）与添加条（已选文件）是同一个 Dragger：随时可以继续拖入 */}
      <Dragger
        className={styles.upload}
        data-empty={entries.length === 0 ? 'true' : undefined}
        accept=".pdf"
        multiple
        showUploadList={false}
        disabled={rerunningId !== null}
        beforeUpload={(picked) => {
          // antd 对这一批里的每个文件各调一次 beforeUpload：先攒着，等这一轮同步调用
          // 结束后一次性入队，不依赖它传参的数组引用
          if (pendingBatch.current.length === 0) {
            queueMicrotask(() => {
              const batch = pendingBatch.current
              pendingBatch.current = []
              addFiles(batch)
            })
          }
          pendingBatch.current.push(picked)
          return false
        }}
      >
        {entries.length > 0 ? (
          <div className={styles.fileRow}>
            <FilePdfOutlined className={styles.fileIcon} aria-hidden="true" />
            <span className={styles.filePrompt}>点击或拖入继续添加 PDF，可多选</span>
            <span className={styles.progress} role="status">
              <progress
                className={styles.progressBar}
                value={doneCount}
                max={entries.length}
                aria-label="校验进度"
              />
              已校验 {doneCount} / {entries.length} 份
            </span>
          </div>
        ) : (
          <div className={styles.dropInner}>
            <p className={styles.dropIcon}>
              <InboxOutlined />
            </p>
            <p className={styles.dropTitle}>拖入 COA 扫描件 PDF，或点击选择文件</p>
            <p className={styles.dropHint}>
              可一次选择多份；每份约 20~40 秒，按 COA 上印的报告编号自动匹配客户标准
            </p>
          </div>
        )}
      </Dragger>

      {current && (
        <div className={styles.board}>
          <div className={styles.layout}>
            <nav className={styles.rail} aria-label="扫描件" ref={railRef}>
              <div className={styles.railHead}>
                <span className={styles.railTitle}>文件</span>
                <span className={styles.railTally}>
                  {doneCount < entries.length
                    ? `待校验 ${entries.length - doneCount} 份`
                    : `已全部校验（${entries.length} 份）`}
                </span>
              </div>
              <div className={styles.railList}>
                {entries.map((entry, index) => {
                  const active = entry.id === current.id
                  const tone = entry.result ? STATUS_META[entry.result.status].tone : null
                  const sub = railSub(entry)
                  return (
                    <button
                      key={entry.id}
                      type="button"
                      aria-current={active ? 'true' : undefined}
                      className={`${styles.railItem} ${active ? styles.railItemActive : ''}`}
                      onClick={() => goTo(entry.id)}
                    >
                      <span className={styles.railIndex}>{index + 1}</span>
                      <span className={styles.railText}>
                        <span className={styles.railName} title={entry.file.name}>
                          {entry.file.name}
                        </span>
                        <span className={`${styles.railSub} ${sub.tone === 'issues' ? styles.railIssues : ''} ${sub.tone === 'warn' ? styles.railWarn : ''}`}>
                          {sub.text}
                        </span>
                      </span>
                      <span className={styles.railIcon}>{railIcon(entry.status, tone)}</span>
                    </button>
                  )
                })}
              </div>
            </nav>

            <section className={styles.stage} aria-label="校验结果">
              <div className={styles.stageHead}>
                <span className={styles.stageFile} title={current.file.name}>
                  {current.file.name}
                </span>
                <button type="button" className={styles.linkButton} onClick={() => openInNewTab(current.file)}>
                  新窗口打开
                </button>
              </div>
              <div className={styles.stageBody}>
                {rerunningId === current.id ? (
                  <StateBlock icon={<Spin size="small" />} title="正在重新校验…">
                    <span className={styles.stateHint}>约 20~40 秒</span>
                  </StateBlock>
                ) : current.status !== 'done' || !current.result ? (
                  <StateBlock
                    icon={<Spin size="small" />}
                    title={current.status === 'verifying' ? '正在校验…' : '排队中…'}
                  >
                    <span className={styles.stateHint}>每份约 20~40 秒：先识别印刷内容，再看签字栏</span>
                  </StateBlock>
                ) : (
                  <ScanResultDetail
                    result={current.result}
                    showAll={showAll}
                    problemCount={problemCount}
                    retryable={isPdf(current.file)}
                    pickedStandard={pickedStandard}
                    onPickStandard={setPickedStandard}
                    onToggleShowAll={() => setShowAll((value) => !value)}
                    onRerun={(standardId) => void rerun(current, standardId)}
                  />
                )}
              </div>
            </section>

            <aside className={styles.previewPane}>
              <div className={styles.previewHead}>
                <span className={styles.previewTitle}>
                  <FilePdfOutlined aria-hidden="true" /> 扫描页
                </span>
              </div>
              {isPdf(current.file) ? (
                <ScanPreview key={current.id} file={current.file} />
              ) : (
                <div className={styles.previewEmpty}>不是 PDF，没有可预览的扫描页</div>
              )}
            </aside>
          </div>
        </div>
      )}
    </Modal>
  )
}

function railSub(entry: ScanEntry): { text: string; tone: '' | 'issues' | 'warn' } {
  if (entry.status !== 'done' || !entry.result) {
    return { text: entry.status === 'verifying' ? '校验中…' : '排队中', tone: '' }
  }
  const { result } = entry
  if (result.status === 'failed') return { text: '没有校验成', tone: '' }
  if (result.status === 'unmatched') return { text: '未匹配标准', tone: 'warn' }
  const batch = result.report?.batch_no ?? '—'
  if (result.status === 'issues') return { text: `${batch} · ${result.counts.fail} 处问题`, tone: 'issues' }
  if (result.status === 'review') return { text: `${batch} · 需核对`, tone: 'warn' }
  return { text: batch, tone: '' }
}

function railIcon(status: ScanEntry['status'], tone: ScanTone | null) {
  if (status !== 'done' || tone === null) return <LoadingOutlined className={styles.railIconSpin} />
  if (tone === 'success') return <CheckCircleFilled className={styles.railIconOk} />
  if (tone === 'error') return <CloseCircleFilled className={styles.railIconError} />
  if (tone === 'warning') return <ExclamationCircleFilled className={styles.railIconWarn} />
  return <MinusCircleFilled />
}

function toneOfStatus(status: ScanDetailRow['status']): ScanTone {
  if (status === 'fail' || status === 'missing') return 'error'
  if (status === 'review' || status === 'unaligned') return 'warning'
  return 'neutral'
}

/** 清单里的问题已带项目名（「水分：…」），明细表单独一列项目名，去掉重复的前缀。 */
function stripNamePrefix(message: string, name: string): string {
  return message.startsWith(`${name}：`) ? message.slice(name.length + 1) : message
}

function ScanResultDetail({
  result,
  showAll,
  problemCount,
  retryable,
  pickedStandard,
  onPickStandard,
  onToggleShowAll,
  onRerun,
}: {
  result: CoaScanVerifyResult
  showAll: boolean
  /** 只看有问题的格时的行数 */
  problemCount: number
  /** 不是 PDF 的文件重试也没用 */
  retryable: boolean
  pickedStandard: string | undefined
  onPickStandard: (value: string | undefined) => void
  onToggleShowAll: () => void
  onRerun: (standardId: string | undefined) => void
}) {
  const meta = STATUS_META[result.status]
  const rows = detailRows(result, showAll)
  const flagged = result.findings.filter((finding) => finding.severity !== 'info')
  const totalCount = result.fields.length + result.items.length + (result.conclusion ? 1 : 0)
  const signRows = (result.signature?.rows ?? []).map((row, index) => ({
    ...row,
    key: `${index}:${row.role}`,
  }))
  const candidates = result.standard_candidates.map((standard) => ({
    value: standard.id,
    label: standardOptionLabel(standard),
  }))

  const detailColumns: ColumnsType<ScanDetailRow> = [
    {
      title: '板块',
      dataIndex: 'group',
      key: 'group',
      width: 68,
      render: (value: string) => <span className={styles.cellGroup}>{value}</span>,
    },
    {
      title: '项目（标准要求）',
      key: 'name',
      render: (_value, row) => (
        <>
          <span className={styles.cellName}>{row.name}</span>
          {row.standard && <span className={styles.cellSpec}>{row.standard}</span>}
        </>
      ),
    },
    {
      title: 'COA 上识别到',
      dataIndex: 'recognized',
      key: 'recognized',
      width: 128,
      render: (value: string | null) =>
        value ? <span className={styles.cellValue}>{value}</span> : <span className={styles.empty}>（空白）</span>,
    },
    {
      title: '判定',
      key: 'status',
      width: 224,
      render: (_value, row) => {
        const label = STATUS_LABELS[row.status]
        if (!label) return <span className={styles.fine}>合格</span>
        return (
          <>
            <Tag className={styles.statusTag} data-tone={toneOfStatus(row.status)}>
              {label}
            </Tag>
            {row.message && <span className={styles.cellMessage}>{stripNamePrefix(row.message, row.name)}</span>}
          </>
        )
      },
    },
  ]

  const signColumns: ColumnsType<CoaScanSignRow & { key: string }> = [
    { title: '签署人', dataIndex: 'role', key: 'role', width: 112 },
    {
      title: '签名格',
      key: 'signature',
      render: (_value, row) => (
        <span className={row.signature.status === 'blank' ? styles.empty : styles.cellValue}>
          {signatureCellText(row.signature)}
        </span>
      ),
    },
    {
      title: '日期格',
      key: 'date',
      render: (_value, row) => (
        <span className={row.date.status === 'blank' ? styles.empty : styles.cellValue}>
          {signatureCellText(row.date)}
        </span>
      ),
    },
    {
      title: '判定',
      key: 'status',
      width: 200,
      render: (_value, row) =>
        row.status === 'pass' ? (
          <span className={styles.fine}>已签</span>
        ) : (
          <span className={row.status === 'fail' ? styles.problem : styles.caution}>{row.message}</span>
        ),
    },
  ]

  if (result.status === 'failed') {
    return (
      <StateBlock icon={<MinusCircleFilled className={styles.stateIcon} />} title={statusTitle(result)}>
        <span className={styles.stateError}>{result.error}</span>
        {retryable && (
          <Button icon={<ReloadOutlined />} onClick={() => onRerun(undefined)}>
            重新校验
          </Button>
        )}
      </StateBlock>
    )
  }

  return (
    <>
      {result.status === 'unmatched' ? (
        // 没对上标准时检测项目无从核起，但签字栏和转写提示不依赖标准，下面照常给出来
        <div className={styles.notice}>
          <b className={styles.noticeTitle}>{statusTitle(result)}</b>
          <span className={styles.noticeText}>{statusExplanation(result)}</span>
          {candidates.length > 0 ? (
            <div className={styles.pickRow}>
              <Select
                showSearch={{ optionFilterProp: 'label' }}
                placeholder="选择客户标准"
                aria-label="客户标准"
                value={pickedStandard}
                options={candidates}
                onChange={onPickStandard}
                className={styles.pick}
              />
              <Button type="primary" disabled={!pickedStandard} onClick={() => onRerun(pickedStandard)}>
                按这个标准校验
              </Button>
            </div>
          ) : (
            <span className={styles.noticeText}>系统里没有可选的客户标准。</span>
          )}
        </div>
      ) : (
        <div className={styles.verdict} data-tone={meta.tone} role="status">
          <div className={styles.verdictHead}>
            <span className={styles.verdictIcon} aria-hidden="true">
              {TONE_ICON[meta.tone]}
            </span>
            <span className={styles.verdictTitle}>{statusTitle(result)}</span>
            {result.fallback_pages.length > 0 && (
              <Tag className={styles.statusTag} title="这些页 OCR 没识别完整，改用多模态整页转写，数字请逐项核对">
                第 {result.fallback_pages.join('、')} 页为整页转写
              </Tag>
            )}
          </div>
          <p className={styles.verdictText}>{statusExplanation(result)}</p>
          <dl className={styles.verdictMeta}>
            <div>
              <dt>批号</dt>
              <dd>{result.report?.batch_no || '—'}</dd>
            </div>
            <div>
              <dt>流水号</dt>
              <dd>{result.report?.serial_no || '—'}</dd>
            </div>
            <div>
              <dt>客户标准</dt>
              <dd>{result.standard ? `${result.standard.code} ${result.standard.name}` : '—'}</dd>
            </div>
            <div>
              <dt>耗时</dt>
              <dd>{formatElapsed(result.elapsed_ms)}</dd>
            </div>
          </dl>
        </div>
      )}

      {flagged.length > 0 && (
        <div className={styles.section} role="group" aria-label="需要处理和核对">
          <div className={styles.sectionHead}>
            <span className={styles.sectionTitle}>需要处理 / 核对</span>
            <span className={styles.sectionMeta}>
              {result.counts.fail} 处问题 · {result.counts.review} 处需核对
            </span>
          </div>
          {groupFindings(flagged).map((group) => (
            <div key={group.section} className={styles.findingGroup}>
              <span className={styles.findingGroupLabel}>{group.label}</span>
              <ul role="list" className={styles.findings}>
                {group.findings.map((finding, index) => (
                  <li key={`${group.section}:${index}`} data-severity={finding.severity}>
                    <span className={styles.findingDot} aria-hidden="true" />
                    <span>{finding.message}</span>
                    <span className={styles.findingSeverity}>{SEVERITY_LABELS[finding.severity]}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}

      {result.signature?.found && (
        <div className={styles.section} role="group" aria-label="签字栏">
          <div className={styles.sectionHead}>
            <span className={styles.sectionTitle}>签字栏</span>
            <span className={styles.sectionMeta}>第 {result.signature.page} 页</span>
          </div>
          <Table
            rowKey="key"
            size="small"
            columns={signColumns}
            dataSource={signRows}
            pagination={false}
            className={styles.table}
          />
        </div>
      )}

      {totalCount > 0 && (
        <div className={styles.section} role="group" aria-label="逐项明细">
          <div className={styles.sectionHead}>
            <span className={styles.sectionTitle}>逐项明细</span>
            <span className={styles.sectionMeta}>{showAll ? `共 ${rows.length} 项` : `${rows.length} 项要处理`}</span>
            {(showAll || problemCount !== totalCount) && (
              <button
                type="button"
                className={`${styles.linkButton} ${styles.sectionAction}`}
                aria-expanded={showAll}
                onClick={onToggleShowAll}
              >
                {showAll ? '只看有问题的' : `显示全部 ${totalCount} 项`}
              </button>
            )}
          </div>
          {rows.length > 0 ? (
            <Table<ScanDetailRow>
              rowKey="key"
              size="small"
              columns={detailColumns}
              dataSource={rows}
              pagination={false}
              className={styles.table}
            />
          ) : (
            <p className={styles.note}>每一项都合格。</p>
          )}
        </div>
      )}
    </>
  )
}
