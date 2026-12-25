'use client'

import { useEffect, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, App, Button, Checkbox, DatePicker, Drawer, Form, Input, Select, Upload } from 'antd'
import {
  CheckCircleFilled,
  CloseCircleFilled,
  ExclamationCircleFilled,
  FileWordOutlined,
  LoadingOutlined,
  MinusCircleFilled,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import { confirmQaAiImport, fetchQaAiImportTypes, previewQaAiImport } from '@/lib/api/qa'
import type { QaAiImportConfirm, QaAiImportPreview, QaDepartmentReference } from '@/types/qa'
import { focusFirstError } from './coa/coaStandardCode'
import { matchIssuingDepartment, newSpecRow } from './QaSpecModel'
import {
  bulkSavable,
  buildConfirm,
  departmentValue,
  initialReview,
  ledgerStateOf,
  nextTodo,
  railStatusOf,
  type LedgerFormValues,
  type SpecImportEntry,
  type SpecReview,
} from './QaAiImportModel'
import { QaSpecInfoInputs } from './QaSpecInfo'
import { QaSpecItemsTable } from './QaSpecItemsTable'
import drawerStyles from './coa/CoaImportStandardModal.module.css'
import railStyles from './coa/CoaIssuancePage.module.css'
import styles from './QaStructuredData.module.css'

const DATE_FORMAT = 'YYYY-MM-DD'

/** 同时最多提取的份数：每份都要跑一次模型，限并发边提边核对（与 COA 批量导入同一档）。 */
const PARSE_CONCURRENCY = 3

const fileKey = (file: File) => `${file.name}|${file.size}|${file.lastModified}`

const describeError = (error: unknown, fallback: string): string =>
  error instanceof Error && error.message ? error.message : fallback

interface ParseJob {
  id: string
  file: File
  typeId: string
}

/** 提取完成、可以核对的条目。 */
type ReadyEntry = SpecImportEntry & { preview: QaAiImportPreview; review: SpecReview }

interface ReviewPanelHandle {
  save: () => void
}

/** 提取中 / 不能导入 / 已登记的占位；沿用 COA 批量导入的样式。 */
export function StateBlock({ icon, title, children }: { icon: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className={railStyles.stateBlock} role="status">
      <span className={railStyles.stateIcon}>{icon}</span>
      <b>{title}</b>
      {children}
    </div>
  )
}

/** 核对区：台账信息 + 产品信息 + 检验项目。编辑状态在父组件的条目上（切换文件不丢），按条目 id 挂载。 */
function ReviewPanel({
  ref,
  entry,
  departments,
  canSetCurrent,
  disabled,
  onPatch,
  onSave,
}: {
  ref?: Ref<ReviewPanelHandle>
  entry: ReadyEntry
  departments: QaDepartmentReference[]
  canSetCurrent: boolean
  disabled: boolean
  onPatch: (patch: Partial<SpecReview>) => void
  onSave: (confirm: QaAiImportConfirm) => Promise<void>
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<LedgerFormValues>()
  const { preview, review } = entry
  const { draft } = preview
  const [focusRowKey, setFocusRowKey] = useState<string | null>(null)
  const { info, rows, makeCurrent } = review

  const documentNo = Form.useWatch('document_no', form) ?? review.form.document_no
  const versionLabel = Form.useWatch('version_label', form) ?? review.form.version_label
  const { existingApplies, typeConflict, versionTaken, reuseExisting, currentLabel } = ledgerStateOf(preview, {
    ...review.form,
    document_no: documentNo,
    version_label: versionLabel,
  })
  const flaggedRows = rows.filter((row) => row.flag).length

  // 页眉的「颁发部门」多半就是责任部门：按名称在飞书部门里预选，不对可以改
  const departmentMatch = matchIssuingDepartment(departments, draft.file.issuing_department)
  const issuingDepartment = departmentMatch.department

  const handleAddRow = () => {
    const row = newSpecRow()
    onPatch({ rows: [...rows, row] })
    setFocusRowKey(row.key)
  }

  const handleSave = async () => {
    // 校验失败时 antd 已在字段上标红，这里把焦点送过去并中断，不再向外抛 rejection
    const values = await form.validateFields().catch(() => {
      focusFirstError(form)
      return null
    })
    if (!values) return
    const built = buildConfirm(preview, { ...review, form: values }, departments, canSetCurrent)
    if (!built.ok) {
      message.warning(built.problem)
      return
    }
    await onSave(built.confirm)
  }

  // 保存动作固定在抽屉底栏，这里只暴露触发入口
  useImperativeHandle(ref, () => ({ save: () => { void handleSave() } }))

  // 责任部门框下的一句话：有没有预选上、为什么没预选上，照实说
  const issuingName = draft.file.issuing_department?.trim()
  const departmentHint = reuseExisting
    ? '已有台账的责任部门沿用原值；需要修改请到文件台账'
    : !issuingName
      ? undefined
      : issuingDepartment
        ? `页眉的颁发部门是「${issuingName}」，已帮你预选，可改`
        : departmentMatch.candidates > 1
          ? `页眉的颁发部门「${issuingName}」对上 ${departmentMatch.candidates} 个飞书部门，请选择`
          : `页眉的颁发部门是「${issuingName}」，没有对上飞书部门，请选择`

  return (
    <>
      {entry.error && (
        <Alert type="error" showIcon title="上次没有保存成功" description={entry.error} />
      )}
      {preview.review_flags.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`有 ${preview.review_flags.length} 处需要核对`}
          description={
            <ul className={styles.flagList}>
              {/* 同一句话可能出现两次（两个项目被改写），键带上序号 */}
              {preview.review_flags.map((flag, index) => <li key={`${index}-${flag}`}>{flag}</li>)}
            </ul>
          }
        />
      )}
      {flaggedRows > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`${flaggedRows} 个检验项目已标黄`}
          description="标黄的行在检验方法一栏写明了原因，请对照原件核对后再保存。"
        />
      )}
      {existingApplies && reuseExisting && (
        <Alert
          type={typeConflict || versionTaken ? 'error' : 'info'}
          showIcon
          title={
            typeConflict
              ? `编号 ${documentNo} 已登记为其他文件类型`
              : versionTaken
                ? `编号 ${documentNo} 的版本 ${versionLabel} 已登记`
                : `编号 ${documentNo} 已登记${currentLabel ? `（现行版本 ${currentLabel}）` : '，还没有现行版本'}`
          }
          description={
            typeConflict
              ? '同一编号不能挂两种文件类型。请核对文件编号，或先把原台账改成其他类型。'
              : versionTaken
                ? '同一个编号下版本号不能重复。这份文件要是新版本，请改版本号；要是和已登记的是同一份，就不用再导入。'
                : `保存后会追加为版本 ${versionLabel}${makeCurrent && canSetCurrent ? '，并设为现行版本' : ''}。`
          }
        />
      )}

      <section className={drawerStyles.section}>
        <header className={drawerStyles.sectionHead}>
          <div>
            <h3 className={drawerStyles.sectionTitle}>台账信息</h3>
            <p className={drawerStyles.sectionHint}>编号取自页眉的「文件编号」去掉末段版本号，保存后不可修改</p>
          </div>
        </header>
        {/* 表单值每次改动都写回条目：切到别的文件再切回来，填过的还在 */}
        <Form<LedgerFormValues>
          form={form}
          layout="vertical"
          disabled={disabled}
          initialValues={review.form}
          onValuesChange={(_, values) => onPatch({ form: values })}
        >
          <div className={styles.ledgerForm}>
            <Form.Item name="document_no" label="文件编号" rules={[{ required: true, message: '请填写文件编号' }]}>
              <Input maxLength={100} />
            </Form.Item>
            <Form.Item name="version_label" label="版本号" rules={[{ required: true, message: '请填写版本号' }]}>
              <Input maxLength={64} />
            </Form.Item>
            <Form.Item
              className={styles.spanAll}
              name="title"
              label="标题"
              rules={[{ required: true, message: '请填写文件标题' }]}
              extra={reuseExisting ? '沿用已登记台账的标题；需要修改请到文件台账' : undefined}
            >
              <Input maxLength={500} disabled={Boolean(reuseExisting)} />
            </Form.Item>
            <Form.Item name="effective_date" label="生效日期">
              <DatePicker style={{ width: '100%' }} format={DATE_FORMAT} />
            </Form.Item>
            <Form.Item name="department_id" label="责任部门" extra={departmentHint}>
              <Select
                allowClear
                disabled={Boolean(reuseExisting)}
                showSearch={{ optionFilterProp: 'label' }}
                options={departments.map((item) => ({ value: departmentValue(item), label: item.name }))}
                placeholder="选择飞书组织部门"
              />
            </Form.Item>
          </div>
        </Form>
        {canSetCurrent && (
          <Checkbox disabled={disabled} checked={makeCurrent} onChange={(event) => onPatch({ makeCurrent: event.target.checked })}>
            保存后设为现行版本
            {currentLabel ? `（现在是 ${currentLabel}，勾选会替换）` : ''}
          </Checkbox>
        )}
      </section>

      <section className={drawerStyles.section}>
        <header className={drawerStyles.sectionHead}>
          <div>
            <h3 className={drawerStyles.sectionTitle}>产品信息</h3>
            <p className={drawerStyles.sectionHint}>文件里没有的项留空即可</p>
          </div>
        </header>
        <QaSpecInfoInputs value={info} onChange={(next) => onPatch({ info: next })} disabled={disabled} omit={['effective_date']} />
      </section>

      <section className={drawerStyles.section}>
        <header className={drawerStyles.sectionHead}>
          <div>
            <h3 className={drawerStyles.sectionTitle}>
              检验项目<span className={drawerStyles.count}>{rows.length}</span>
            </h3>
            <p className={drawerStyles.sectionHint}>一条表格行一条，可直接编辑、增删、调整顺序；检验方法编号供 COA 客户标准按项目名对照</p>
          </div>
          <Button icon={<PlusOutlined />} disabled={disabled} onClick={handleAddRow}>新增项目</Button>
        </header>
        <QaSpecItemsTable
          rows={rows}
          onChange={(next) => onPatch({ rows: next })}
          editable
          disabled={disabled}
          scrollY={false}
          focusRowKey={focusRowKey}
        />
      </section>
    </>
  )
}

/**
 * 标准文件 AI 导入：一次拖入多份 docx → 限并发提取（每份十几秒到一分钟）→ 左侧文件清单、
 * 右侧逐份核对 → 没有核对提示的可一键保存，其余逐份「保存并下一份」→ 全部登记完自动关闭。
 * 提取只产草稿，确认后才落库；草案拒收。每份文件的核对状态都在父组件的条目里，切换不丢。
 * 关闭即清空，重新打开从选文件开始。
 */
export function QaAiImportDrawer({
  open,
  departments,
  canSetCurrent,
  onClose,
  onSaved,
}: {
  open: boolean
  departments: QaDepartmentReference[]
  canSetCurrent: boolean
  onClose: () => void
  /** 保存成功：带上新登记的台账 id，页面打开它的详情 */
  onSaved: (documentId: string) => void
}) {
  const { message } = App.useApp()
  const typesQuery = useQuery({
    queryKey: ['qa', 'ai-import', 'types'],
    queryFn: fetchQaAiImportTypes,
    enabled: open,
  })
  const [entries, setEntries] = useState<SpecImportEntry[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)
  // 单份保存中的条目；一键保存的进度（null = 没在跑）
  const [savingId, setSavingId] = useState<string | null>(null)
  const [bulkProgress, setBulkProgress] = useState<{ done: number; total: number } | null>(null)
  // 提取队列（限并发）、条目序号、会话号：只在事件回调与异步回调里读写
  const inflight = useRef(0)
  const waiting = useRef<ParseJob[]>([])
  const entrySeq = useRef(0)
  const pendingBatch = useRef<File[]>([])
  // 关闭抽屉时加一：在途的一键保存看到它变了就停在当前这份之后
  const session = useRef(0)
  const reviewRef = useRef<ReviewPanelHandle>(null)
  const railRef = useRef<HTMLElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)

  const types = typesQuery.data ?? []
  // 现在只有「质量标准」一种类型，不露出类型选择器；以后多了再加
  const typeId = types[0]?.document_type_id

  const patchEntry = (id: string, patch: Partial<SpecImportEntry>) =>
    setEntries((prev) => prev.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)))

  const parseJob = async (job: ParseJob) => {
    try {
      const preview = await previewQaAiImport(job.file, job.typeId)
      patchEntry(job.id, {
        status: 'ready',
        preview,
        review: initialReview(preview, departments),
        error: undefined,
      })
    } catch (error) {
      // 草案拒收、文件不是 docx、模型超时都在这里：原因留在清单里，可以手动重新提取
      patchEntry(job.id, {
        status: 'failed',
        preview: null,
        review: undefined,
        error: describeError(error, '提取失败'),
      })
    }
  }

  const pump = () => {
    while (inflight.current < PARSE_CONCURRENCY && waiting.current.length) {
      const job = waiting.current.shift()
      if (!job) break
      inflight.current += 1
      void parseJob(job).finally(() => {
        inflight.current -= 1
        pump()
      })
    }
  }

  const addFiles = (picked: File[], pickedTypeId: string) => {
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
    const added: SpecImportEntry[] = fresh.map((file) => {
      entrySeq.current += 1
      return { id: `e${entrySeq.current}`, file, status: 'parsing', preview: null }
    })
    setEntries((prev) => [...prev, ...added])
    setCurrentId((prev) => prev ?? added[0].id)
    waiting.current.push(...added.map((entry) => ({ id: entry.id, file: entry.file, typeId: pickedTypeId })))
    pump()
  }

  /** antd 对这一批里的每个文件各调一次 beforeUpload：先攒着，等这一轮同步调用结束后一次性入队。 */
  const collectFiles = (picked: File) => {
    const pickedTypeId = typeId
    if (pendingBatch.current.length === 0) {
      queueMicrotask(() => {
        const batch = pendingBatch.current
        pendingBatch.current = []
        if (pickedTypeId) addFiles(batch, pickedTypeId)
      })
    }
    pendingBatch.current.push(picked)
    return false
  }

  /** 提取失败的文件重新提取：间歇性的超时、模型失败值得再试一次（草案重试也还是会被拒）。 */
  const retryEntry = (id: string) => {
    const entry = entries.find((item) => item.id === id)
    if (!entry || !typeId) return
    patchEntry(id, { status: 'parsing', error: undefined })
    waiting.current.push({ id, file: entry.file, typeId })
    pump()
  }

  const goTo = (id: string) => {
    if (id === currentId) return
    setCurrentId(id)
    // 核对区是同一个滚动容器：换了一份文件就从顶部看起
    stageRef.current?.scrollTo({ top: 0 })
  }

  // 当前项变动时把它滚进文件清单的可视区
  useEffect(() => {
    railRef.current
      ?.querySelector('[aria-current="true"]')
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [currentId])

  const isClean = (entry: SpecImportEntry): entry is ReadyEntry =>
    entry.status === 'ready' &&
    entry.preview !== null &&
    entry.review !== undefined &&
    bulkSavable(entry.preview, entry.review, departments, canSetCurrent)

  // 关闭即重来：清掉这次的文件与草稿，并作废还在路上的提取结果和一键保存
  const reset = () => {
    session.current += 1
    waiting.current = []
    setEntries([])
    setCurrentId(null)
    setSavingId(null)
    setBulkProgress(null)
  }

  /** 全部处理完：汇总一句、关抽屉；登记成功过的就打开最后一份的详情。 */
  const finish = (list: SpecImportEntry[]) => {
    const saved = list.filter((entry) => entry.status === 'saved')
    const failed = list.filter((entry) => entry.status === 'failed').length
    if (failed) message.warning(`本次共登记 ${saved.length} 份，${failed} 份未导入`)
    else if (saved.length > 1) message.success(`本次共登记 ${saved.length} 份`)
    const lastId = saved.length ? saved[saved.length - 1].documentId : undefined
    reset()
    if (lastId) onSaved(lastId)
    else onClose()
  }

  /** 登记完一份后：没有待处理的了就收尾（返回 true），当前这份已经不在核对中就跳到下一份。 */
  const afterSave = (list: SpecImportEntry[]): boolean => {
    const unfinished = list.some((entry) => entry.status === 'ready' || entry.status === 'parsing')
    const stuck = list.some((entry) => entry.status === 'failed' || Boolean(entry.error))
    if (!unfinished && !stuck) {
      finish(list)
      return true
    }
    // 用户正开着一份在核对（比如一键保存时）：停在原地，不打断
    if (list.some((entry) => entry.id === currentId && entry.status === 'ready')) return false
    const target = nextTodo(list, currentId)
    if (target) goTo(target.id)
    return false
  }

  const handleSave = async (confirm: QaAiImportConfirm, entryId: string) => {
    const entry = entries.find((item) => item.id === entryId)
    if (!entry) return
    const mySession = session.current
    setSavingId(entryId)
    try {
      const document = await confirmQaAiImport(confirm, entry.file)
      if (mySession !== session.current) return
      patchEntry(entryId, { status: 'saved', documentId: document.id, savedTitle: document.title, error: undefined })
      message.success(`已登记「${document.title}」版本 ${confirm.version_label}，共 ${confirm.structure.items.length} 个检验项目`)
      afterSave(entries.map((item) => (item.id === entryId ? { ...item, status: 'saved' as const, error: undefined } : item)))
    } catch (error) {
      if (mySession !== session.current) return
      const reason = describeError(error, '保存失败')
      patchEntry(entryId, { error: reason })
      message.error(reason)
    } finally {
      if (mySession === session.current) setSavingId(null)
    }
  }

  /** 一键保存：按清单顺序逐份登记当下「无需核对」的文件；一份失败不影响其余，没保存成的留在清单里。 */
  const saveBulk = async () => {
    const targets = entries.filter(isClean)
    if (!targets.length) return
    const mySession = session.current
    const savedIds = new Set<string>()
    const errors = new Map<string, string>()
    setBulkProgress({ done: 0, total: targets.length })
    for (const [index, entry] of targets.entries()) {
      // 关了抽屉就停在当前这份之后
      if (mySession !== session.current) return
      // 保存期间编辑已锁住，按点击时那批「无需核对」的内容保存
      if (isClean(entry)) {
        const built = buildConfirm(entry.preview, entry.review, departments, canSetCurrent)
        try {
          if (!built.ok) throw new Error(built.problem)
          const document = await confirmQaAiImport(built.confirm, entry.file)
          savedIds.add(entry.id)
          patchEntry(entry.id, { status: 'saved', documentId: document.id, savedTitle: document.title, error: undefined })
        } catch (error) {
          errors.set(entry.id, describeError(error, '保存失败'))
        }
        if (mySession !== session.current) return
      }
      setBulkProgress({ done: index + 1, total: targets.length })
    }
    setBulkProgress(null)
    errors.forEach((reason, id) => patchEntry(id, { error: reason }))
    const nextList = entries.map((item) =>
      savedIds.has(item.id)
        ? { ...item, status: 'saved' as const, error: undefined }
        : errors.has(item.id)
          ? { ...item, error: errors.get(item.id) }
          : item,
    )
    if (afterSave(nextList)) return
    const failed = errors.size
    if (failed) {
      message.warning(
        savedIds.size ? `已登记 ${savedIds.size} 份，${failed} 份没保存成，原因见文件清单` : `${failed} 份都没保存成，原因见文件清单`,
      )
    } else if (savedIds.size) {
      message.success(`已登记 ${savedIds.size} 份`)
    }
  }

  // 关闭抽屉后页面上的清单要跟着刷新（中途关掉时已有登记成功的）；草稿全部丢弃
  const handleClose = () => {
    reset()
    onClose()
  }

  const clean = entries.filter(isClean)
  const savedCount = entries.filter((entry) => entry.status === 'saved').length
  const parsingCount = entries.filter((entry) => entry.status === 'parsing').length
  const failedCount = entries.filter((entry) => entry.status === 'failed').length
  // 剩下的就是提取完但要人处理的（需核对、被拦截、上次没保存成）
  const reviewCount = entries.length - savedCount - parsingCount - failedCount - clean.length
  const busy = savingId !== null || bulkProgress !== null
  const current = entries.find((entry) => entry.id === currentId) ?? null
  const currentReady: ReadyEntry | null =
    current && current.status === 'ready' && current.preview && current.review
      ? { ...current, preview: current.preview, review: current.review }
      : null
  const unsaved = entries.filter((entry) => entry.status === 'ready' || entry.status === 'parsing').length
  const target = current ? nextTodo(entries, current.id) : null
  // 底栏主按钮按当前这份的状态换动作；只记动作名，读 ref 的调用留给点击回调
  const primary = (() => {
    if (!current) return null
    if (currentReady) {
      return {
        text: unsaved > 1 ? '保存并下一份' : '保存并登记',
        loading: savingId === current.id,
        disabled: busy,
        act: 'save' as const,
      }
    }
    if (target) return { text: '下一份未登记', loading: false, disabled: busy, act: 'next' as const }
    if (parsingCount > 0) return { text: '提取中…', loading: false, disabled: true, act: 'none' as const }
    return { text: '完成', loading: false, disabled: busy, act: 'finish' as const }
  })()

  const runPrimary = () => {
    if (primary?.act === 'save') reviewRef.current?.save()
    else if (primary?.act === 'next' && target) goTo(target.id)
    else if (primary?.act === 'finish') finish(entries)
  }

  const railIcon = (entry: SpecImportEntry) => {
    if (entry.status === 'parsing') return <LoadingOutlined className={railStyles.railIconSpin} />
    if (entry.status === 'failed' || entry.error) return <CloseCircleFilled className={railStyles.railIconError} />
    if (entry.status === 'saved') return <CheckCircleFilled className={railStyles.railIconOk} />
    // 要人看的用警示色，干净的（无需核对）用中性图标
    return railStatusOf(entry).tone === 'warn'
      ? <ExclamationCircleFilled className={railStyles.railIconWarn} />
      : <MinusCircleFilled />
  }
  /** 清单第二行的着色沿用 COA 清单的两个色类：橙 = 要人看，红 = 出错。 */
  const railTone = (entry: SpecImportEntry) => {
    const tone = railStatusOf(entry).tone
    if (tone === 'warn') return railStyles.railPossible
    if (tone === 'error') return railStyles.railOvers
    return ''
  }

  return (
    <Drawer
      title={
        <div>
          <div className={drawerStyles.modalTitle}>AI 导入标准文件</div>
          <div className={drawerStyles.modalSubtitle}>
            可一次拖入多份：直读 docx 提取文件编号、版本号、标题与检验项目，核对后登记；没有核对提示的可一键保存，草案文件会被拒收
          </div>
        </div>
      }
      open={open}
      size="min(1280px, 100vw)"
      closable={savingId === null}
      keyboard={savingId === null}
      onClose={handleClose}
      // 点遮罩不关闭：核对到一半的草稿会整份丢失
      mask={{ closable: false }}
      destroyOnHidden
      styles={{
        header: { padding: '18px 32px', borderBlockEnd: '1px solid var(--color-hairline-soft)' },
        // 内边距交给 .root：滚动条贴抽屉边，内容与它保持 32px
        body: { padding: 0 },
        footer: { padding: '16px 32px', borderBlockStart: '1px solid var(--color-hairline-soft)' },
      }}
      footer={
        <div className={drawerStyles.footer}>
          <Button disabled={savingId !== null} onClick={handleClose}>取消</Button>
          {primary && (
            <Button type="primary" loading={primary.loading} disabled={primary.disabled} onClick={runPrimary}>
              {primary.text}
            </Button>
          )}
        </div>
      }
    >
      <div className={`${drawerStyles.root} ${styles.importRoot}`}>
        {typesQuery.isError && (
          <Alert
            type="error"
            showIcon
            title="AI 导入类型加载失败"
            action={<Button size="small" onClick={() => void typesQuery.refetch()}>重试</Button>}
          />
        )}
        {typesQuery.isSuccess && types.length === 0 && (
          <Alert type="info" showIcon title="没有支持 AI 导入的文件类型" description="需要先在「文件类型」里启用「质量标准」类型。" />
        )}
        {entries.length > 0 ? (
          <div className={styles.addRow}>
            {/* 保存期间不能继续添加文件，避免请求返回时用旧列表收尾丢文件 */}
            <Upload.Dragger
              className={`${railStyles.fileBar} ${styles.addRowBar}`}
              accept=".docx"
              multiple
              showUploadList={false}
              disabled={!typeId || busy}
              beforeUpload={collectFiles}
            >
              <div className={railStyles.fileRow}>
                <PlusOutlined className={railStyles.fileIcon} />
                <span className={railStyles.filePrompt}>点击或拖入继续添加 docx，可多选</span>
                <span className={railStyles.tally} aria-live="polite">
                  <span className={railStyles.tallyItem}><b>{entries.length}</b> 份</span>
                  {savedCount > 0 && <span className={railStyles.tallyItem}><b>{savedCount}</b> 已登记</span>}
                  {reviewCount > 0 && <span className={railStyles.tallyItem}><b>{reviewCount}</b> 需核对</span>}
                  {clean.length > 0 && <span className={railStyles.tallyItem}><b>{clean.length}</b> 无需核对</span>}
                  {parsingCount > 0 && <span className={railStyles.tallyItem}><b>{parsingCount}</b> 提取中</span>}
                  {failedCount > 0 && <span className={railStyles.tallyItem}><b>{failedCount}</b> 未导入</span>}
                </span>
              </div>
            </Upload.Dragger>
            {/* 保存到最后一份时「无需核对」的计数已经归零，进度按钮要留到跑完 */}
            {(clean.length > 0 || bulkProgress !== null) && (
              <Button
                className={styles.bulkButton}
                loading={bulkProgress !== null}
                disabled={savingId !== null}
                onClick={() => void saveBulk()}
              >
                {bulkProgress ? `正在保存 ${bulkProgress.done} / ${bulkProgress.total}` : `保存 ${clean.length} 份无需核对的`}
              </Button>
            )}
          </div>
        ) : (
          <Upload.Dragger
            multiple
            accept=".docx"
            showUploadList={false}
            disabled={!typeId || busy}
            className={drawerStyles.dropzone}
            beforeUpload={collectFiles}
          >
            <FileWordOutlined className={drawerStyles.dropIcon} />
            <span className={drawerStyles.dropTitle}>拖入质量标准 docx，可一次多份</span>
            <span className={drawerStyles.dropHint}>
              或点击选择文件（.doc 请先另存为 .docx）；没有核对提示的可一键保存，其余核对后才登记
            </span>
          </Upload.Dragger>
        )}

        {entries.length > 0 && (
          <div className={styles.importLayout}>
            <nav className={railStyles.fileRail} aria-label="导入文件" ref={railRef}>
              <div className={railStyles.railHead}>
                <span className={railStyles.railTitle}>文件</span>
                <span className={railStyles.railTally}>已登记 {savedCount} / {entries.length}</span>
              </div>
              <div className={railStyles.railList}>
                {entries.map((entry, index) => {
                  const active = entry.id === currentId
                  const status = railStatusOf(entry)
                  return (
                    <button
                      key={entry.id}
                      type="button"
                      aria-current={active ? 'true' : undefined}
                      disabled={busy}
                      className={`${railStyles.railItem} ${active ? railStyles.railItemActive : ''} ${
                        entry.status === 'saved' ? railStyles.railItemDone : ''
                      }`}
                      onClick={() => goTo(entry.id)}
                    >
                      <span className={railStyles.railIndex}>{index + 1}</span>
                      <span className={railStyles.railText}>
                        <span className={railStyles.railName} title={entry.file.name}>
                          {entry.file.name}
                        </span>
                        <span className={`${railStyles.railSub} ${railTone(entry)}`} title={status.detail}>
                          {status.text}
                        </span>
                      </span>
                      <span className={railStyles.railIcon}>{railIcon(entry)}</span>
                    </button>
                  )
                })}
              </div>
            </nav>

            <div className={styles.stage} ref={stageRef}>
              {current?.status === 'parsing' && (
                <StateBlock icon={<LoadingOutlined />} title="正在提取…">
                  <span>每份通常 15～60 秒，请勿关闭</span>
                </StateBlock>
              )}
              {current?.status === 'failed' && (
                <StateBlock icon={<CloseCircleFilled className={railStyles.stateIconError} />} title="这份文件不能导入">
                  <span>{current.error}</span>
                  <Button icon={<ReloadOutlined />} disabled={busy} onClick={() => retryEntry(current.id)}>重新提取</Button>
                </StateBlock>
              )}
              {current?.status === 'saved' && (
                <StateBlock icon={<CheckCircleFilled className={railStyles.stateIconOk} />} title={`已登记「${current.savedTitle}」`}>
                  <span>共 {current.review?.rows.length ?? 0} 个检验项目</span>
                </StateBlock>
              )}
              {currentReady && (
                <div className={styles.review}>
                  <ReviewPanel
                    key={currentReady.id}
                    ref={reviewRef}
                    entry={currentReady}
                    departments={departments}
                    canSetCurrent={canSetCurrent}
                    disabled={busy}
                    onPatch={(patch) => patchEntry(currentReady.id, { review: { ...currentReady.review, ...patch } })}
                    onSave={(confirm) => handleSave(confirm, currentReady.id)}
                  />
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </Drawer>
  )
}
