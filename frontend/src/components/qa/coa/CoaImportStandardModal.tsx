'use client'

import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Checkbox, Drawer, Form, Input, Radio, Upload } from 'antd'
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
import { actionError } from '@/components/qa/deviation/shared'
import {
  createCoaProduct,
  createCoaStandard,
  replaceCoaProductFields,
} from '@/actions/qa'
import {
  fetchCoaProductFields,
  fetchCoaStandards,
  importCoaStandardPreview,
  uploadCoaTemplate,
} from '@/lib/api/qa'
import type {
  CoaItemInput,
  CoaProduct,
  CoaProductFieldInput,
  CoaStandard,
  CoaStandardImportPreview,
} from '@/types/qa'
import { StateBlock } from '../QaAiImportDrawer'
import { nextTodo } from '../QaAiImportModel'
import {
  bumpVersionCode,
  focusFirstError,
  sopCodeOf,
  standardCodeRule,
  STANDARD_CODE_VALIDATE_TRIGGER,
  takenCodeMessage,
} from './coaStandardCode'
import {
  CoaItemsEditTable,
  rowsToItemPayload,
  toItemRow,
  validateItemRows,
  type CoaItemRow,
} from './CoaItemsEditTable'
import {
  CoaBatchFieldsEditor,
  rowsToFieldPayload,
  stripBuiltinFields,
  toFieldRow,
  validateFieldRows,
  type CoaBatchFieldRow,
} from './CoaBatchFieldsEditor'
import railStyles from './CoaIssuancePage.module.css'
import importStyles from '../QaStructuredData.module.css'
import styles from './CoaImportStandardModal.module.css'

export interface DraftPanelHandle {
  save: () => void
}

/** 导入落库后的去向：新建的标准（和顺手新建的产品）、这份 docx，以及要不要接着去标注。 */
export interface CoaImportedStandard {
  standard: CoaStandard
  /** 导入时新建的产品；选的是已有产品时为 null */
  product: CoaProduct | null
  file: File
  /** 单份导入时勾了「保存后用这份 docx 标注模板」；多份导入恒为 false（整批保存完不自动标注） */
  annotate: boolean
  /** 「更新版本」时被它接替的旧标准（保存时已随之停用） */
  superseded?: CoaStandard
}

/** 草稿面板收集好的一份保存内容。 */
interface DraftSaveInput {
  productTarget: string
  code: string
  name: string
  customer: string
  /** 执行标准；没填传空串，落库时转 null */
  executionStandard: string
  items: CoaItemInput[]
  /** 编辑后的批次字段草稿：新产品落产品默认；已有产品由后端与默认对比落覆盖。 */
  fields: CoaProductFieldInput[]
}

/** 同时最多解析的份数：每份都要跑一次 OCR + 模型提取（十几秒到一分钟），限并发边解析边核对（与 COA 报告单批量导入同一档）。 */
const PARSE_CONCURRENCY = 3

const fileKey = (file: File) => `${file.name}|${file.size}|${file.lastModified}`

const describeError = (error: unknown, fallback: string): string =>
  error instanceof Error && error.message ? error.message : fallback

interface ImportEntry {
  id: string
  file: File
  status: 'parsing' | 'ready' | 'failed' | 'saved'
  preview: CoaStandardImportPreview | null
  /** 解析失败的原因（failed），或上次保存没成功的原因（ready） */
  error?: string
  /** 保存成功后的标准 */
  standard?: CoaStandard
}

interface ParseJob {
  id: string
  file: File
}

/** 清单第二行：解析进度 / 匹配到了哪个产品 / 失败原因 / 已保存。 */
function railStatus(entry: ImportEntry): { text: string; tone: 'idle' | 'warn' | 'error' } {
  if (entry.status === 'parsing') return { text: '正在解析…', tone: 'idle' }
  if (entry.status === 'failed') return { text: entry.error ?? '解析失败', tone: 'error' }
  if (entry.status === 'saved') return { text: `已保存 ${entry.standard?.code ?? ''}`, tone: 'idle' }
  if (entry.error) return { text: entry.error, tone: 'error' }
  if (entry.preview?.product) {
    return { text: `已匹配 ${entry.preview.product.code} ${entry.preview.product.name}`, tone: 'idle' }
  }
  return { text: '未匹配到产品，请选择', tone: 'warn' }
}

/** 草稿表单面板：useForm 随本组件挂载即连接（解析完成才渲染，避免悬空实例）。 */
function DraftPanel({
  ref,
  preview,
  products,
  versionOf,
  onSave,
}: {
  ref?: Ref<DraftPanelHandle>
  preview: CoaStandardImportPreview
  products: CoaProduct[]
  /** 「更新版本」时的旧标准：归属产品锁定，编号默认把旧版本的末段 +1 */
  versionOf?: CoaStandard
  onSave: (input: DraftSaveInput) => Promise<void>
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  // 产品去向存在表单里（已有产品 id，或 'new' 用解析建议建品）：
  // 模板编号只在产品内唯一，编号字段依赖它，换产品时表单会自己重查
  const watchedTarget = Form.useWatch('productTarget', form)
  const productTarget = versionOf?.product_id ?? watchedTarget
  const product = products.find((p) => p.id === productTarget)
  const lockedProduct = versionOf ? products.find((p) => p.id === versionOf.product_id) : undefined
  const standardsQuery = useQuery({
    queryKey: ['qa', 'coa', 'standards', product?.id],
    queryFn: () => fetchCoaStandards(product!.id),
    enabled: !!product,
  })
  const uniqueness = {
    productCode: product?.code,
    fix: versionOf ? '新版编号通常只把末段版本号 +1' : '换个编号或改选产品',
  }
  // 编号栏被动过就交给常规校验（失焦/提交）。没动过时先把撞号的事实摆出来：
  // AI 建议的编号常常就是已有标准的编号，不该等填完几十项、点了保存才知道
  const [codeEdited, setCodeEdited] = useState(false)
  const code = Form.useWatch('code', form)
  const takenHint = codeEdited ? undefined : takenCodeMessage(code, standardsQuery.data, uniqueness)
  // 更新版本：docx 没印新编号（或 AI 读成了旧编号）时，默认把旧编号的末段版本号 +1
  const suggestedCode = preview.standard_draft.code?.trim() || ''
  const initialCode =
    versionOf && (!suggestedCode || suggestedCode === versionOf.code)
      ? (bumpVersionCode(versionOf.code) || suggestedCode)
      : suggestedCode
  // 解析结果可编辑：行集本地态，保存时整体提交（增删改/排序都在预览里完成）
  const [rows, setRows] = useState<CoaItemRow[]>(() =>
    preview.standard_draft.items.map(toItemRow)
  )
  // 批次信息字段草稿（结构提取的标签清单，可编辑）
  const [fieldRows, setFieldRows] = useState(() =>
    preview.batch_fields_draft.map(toFieldRow)
  )
  // 最近一次新增的行：挂载时聚焦中文名输入框（聚焦即滚动定位）
  const [focusRowKey, setFocusRowKey] = useState<string | null>(null)

  const handleAddRow = () => {
    const row = toItemRow({ name_cn: '', value_type: 'text' })
    setRows([...rows, row])
    setFocusRowKey(row.key)
  }

  const handleAddFieldRow = () => {
    setFieldRows([...fieldRows, toFieldRow({ key: '', label_cn: '', field_type: 'text' })])
  }

  const handleSave = async () => {
    // 校验失败时 antd 已在字段上标红，这里把焦点送过去并中断，不再向外抛 rejection
    const values = await form.validateFields().catch(() => {
      focusFirstError(form)
      return null
    })
    if (!values) return
    const problem = validateItemRows(rows)
    if (problem) {
      message.warning(problem)
      return
    }
    const fieldProblem = validateFieldRows(fieldRows)
    if (fieldProblem) {
      message.warning(fieldProblem)
      return
    }
    await onSave({
      // 更新版本时产品单选不渲染（归属产品跟着旧版本走），表单里没有这一项
      productTarget: versionOf?.product_id ?? values.productTarget,
      code: values.code,
      name: values.name,
      customer: values.customer ?? '',
      executionStandard: (values.execution_standard ?? '').trim(),
      items: rowsToItemPayload(rows),
      fields: rowsToFieldPayload(fieldRows),
    })
  }

  // 保存动作固定在弹窗底栏，这里只暴露触发入口
  useImperativeHandle(ref, () => ({ save: () => void handleSave() }))

  /** 编号改了，执行标准跟着重算——前提是它没被手改过（为空，或还是上一个编号的推导值）。 */
  const handleCodeChange = (nextCode: string) => {
    setCodeEdited(true)
    const current = (form.getFieldValue('execution_standard') ?? '') as string
    if (!current || current === sopCodeOf(code ?? '')) {
      form.setFieldValue('execution_standard', sopCodeOf(nextCode) ?? '')
    }
  }

  return (
    <>
      <section className={styles.section}>
        <header className={styles.sectionHead}>
          <div>
            <h3 className={styles.sectionTitle}>归属与标准信息</h3>
            <p className={styles.sectionHint}>保存后仍可在标准编辑器中继续调整项目</p>
          </div>
        </header>
        <Form
          form={form}
          layout="vertical"
          className={styles.formBody}
          initialValues={{
            // 已有产品 / 用解析建议建品 / 都没有（要人选）
            productTarget:
              versionOf?.product_id ??
              (preview.product?.id ?? (preview.product_draft.code ? 'new' : undefined)),
            code: initialCode,
            name: preview.standard_draft.name,
            customer: preview.standard_draft.customer ?? '',
            // 执行标准默认取模板编号的 SOP 写法（HAF-3205-006 → SOP.02.3205.006）
            execution_standard: sopCodeOf(initialCode) ?? '',
          }}
        >
          {versionOf ? (
            <div className={styles.lockedProduct}>
              <span className={styles.lockedLabel}>归属产品</span>
              <span>
                {lockedProduct
                  ? `${lockedProduct.code} ${lockedProduct.name}`
                  : '沿用旧版本的产品'}
              </span>
            </div>
          ) : (
            <Form.Item
              name="productTarget"
              className={styles.productItem}
              rules={[{ required: true, message: '请选择归属产品' }]}
            >
              <Radio.Group className={styles.productGroup}>
                {products.map((option) => (
                  <Radio.Button key={option.id} value={option.id}>
                    {option.code} {option.name}
                  </Radio.Button>
                ))}
                {preview.product_draft.code && (
                  <Radio.Button value="new">
                    <PlusOutlined /> 新建 {preview.product_draft.code} {preview.product_draft.name}
                  </Radio.Button>
                )}
              </Radio.Group>
            </Form.Item>
          )}
          <div className={styles.form}>
            <Form.Item
              name="code"
              label="模板编号"
              dependencies={['productTarget']}
              validateTrigger={STANDARD_CODE_VALIDATE_TRIGGER}
              help={takenHint}
              rules={[
                { required: true, message: '请填写模板编号（报告编号中缀）' },
                standardCodeRule(standardsQuery.data, uniqueness),
              ]}
            >
              <Input placeholder="如 3205" onChange={(event) => handleCodeChange(event.target.value)} />
            </Form.Item>
            <Form.Item name="name" label="标准名称" rules={[{ required: true }]}>
              <Input />
            </Form.Item>
            <Form.Item
              name="execution_standard"
              label="执行标准"
              help="默认取模板编号的 SOP 写法，可改"
            >
              <Input placeholder="如 SOP.02.3205.006" />
            </Form.Item>
            <Form.Item name="customer" label="客户">
              <Input placeholder="可选" />
            </Form.Item>
          </div>
        </Form>
      </section>

      <section className={styles.section}>
        <header className={styles.sectionHead}>
          <div>
            <h3 className={styles.sectionTitle}>
              批次信息字段<span className={styles.count}>{fieldRows.length}</span>
            </h3>
            <p className={styles.sectionHint}>
              品名/批号/流水号为内置字段，此处配置其余字段。
              {preview.product
                ? '与产品默认不同时，保存为该模板的自定义字段集'
                : '保存为该产品的默认字段集'}
            </p>
          </div>
          <Button icon={<PlusOutlined />} onClick={handleAddFieldRow}>
            新增字段
          </Button>
        </header>
        {preview.product && <FieldsDiffNote productId={preview.product.id} rows={fieldRows} />}
        <CoaBatchFieldsEditor rows={fieldRows} onChange={setFieldRows} editable />
      </section>

      <section className={styles.section}>
        <header className={styles.sectionHead}>
          <div>
            <h3 className={styles.sectionTitle}>
              检测项目<span className={styles.count}>{rows.length}</span>
            </h3>
            <p className={styles.sectionHint}>可直接编辑、增删、调整顺序，保存时以此为准</p>
          </div>
          <Button icon={<PlusOutlined />} onClick={handleAddRow}>
            新增项目
          </Button>
        </header>
        <CoaItemsEditTable
          rows={rows}
          onChange={setRows}
          editable
          scrollY={false}
          fitWidth
          focusRowKey={focusRowKey}
        />
      </section>
    </>
  )
}

/** 已匹配产品：草稿与产品默认的实时对比提示（key/标签/类型，顺序无关；
 * 内置 3 字段两侧恒同，不参与比对）。 */
function FieldsDiffNote({
  productId,
  rows,
}: {
  productId: string
  rows: CoaBatchFieldRow[]
}) {
  const { data } = useQuery({
    queryKey: ['qa', 'coa', 'product-fields', productId],
    queryFn: () => fetchCoaProductFields(productId),
  })
  if (data === undefined) return null
  const sig = (fields: CoaProductFieldInput[]) =>
    fields
      .map((f) => `${f.key}|${f.label_cn}|${f.label_en ?? ''}|${f.field_type}`)
      .sort()
      .join(';')
  const same = sig(rowsToFieldPayload(rows)) === sig(stripBuiltinFields(data))
  return (
    <p className={styles.syncFields}>
      {same
        ? '与产品默认字段集一致（不产生自定义）'
        : '与产品默认字段集不同，将保存为该模板的自定义字段集'}
    </p>
  )
}

/**
 * docx → 客户标准草稿导入：一次拖入多份 → 限并发解析（每份十几秒到一分钟）→
 * 左侧文件清单、右侧逐份核对 → 「保存并下一份」→ 全部保存完自动关闭。
 * 提取只产草稿，人工确认后才落库。每份的草稿面板各自挂载，切文件时编辑状态不丢。
 * 父组件条件挂载（开才挂），关闭即清空。
 *
 * 带 versionOf 是「更新版本」：只收一份新 docx，归属产品跟着旧版本走，保存时
 * 顺带把旧版本停用（后端在同一事务里做），没出过报的登记随后迁入新版本。
 */
export function CoaImportStandardModal({
  onClose,
  products,
  onSaved,
  versionOf,
}: {
  onClose: () => void
  products: CoaProduct[]
  onSaved: (imported: CoaImportedStandard) => void
  /** 「更新版本」时要被接替的旧标准 */
  versionOf?: CoaStandard
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [entries, setEntries] = useState<ImportEntry[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)
  // 正在保存的那份（null = 没在保存）
  const [savingId, setSavingId] = useState<string | null>(null)
  // 保存后要不要直接进模板标注：默认接着标（导入模板多半是为了生成 COA），不想标就取消勾选。
  // 只对单份导入生效：多份时每份都回传一次「接着标注」，页面只留得住最后一份，所以整批保存完一律不标
  const [annotateAfter, setAnnotateAfter] = useState(true)
  // 解析队列（限并发）、条目序号：只在事件回调与异步回调里读写
  const inflight = useRef(0)
  const waiting = useRef<ParseJob[]>([])
  const entrySeq = useRef(0)
  const pendingBatch = useRef<File[]>([])
  // 底栏的保存按钮触发当前这份草稿面板的校验与提交
  const draftRef = useRef<DraftPanelHandle>(null)
  const railRef = useRef<HTMLElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  // 本批刚新建的产品：同草稿编码的后续文件沿用它，不能再「新建」撞产品短码
  const createdProducts = useRef(new Map<string, CoaProduct>())

  const patchEntry = (id: string, patch: Partial<ImportEntry>) =>
    setEntries((prev) => prev.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)))

  const parseJob = async (job: ParseJob) => {
    try {
      const preview = await importCoaStandardPreview(job.file)
      patchEntry(job.id, { status: 'ready', preview, error: undefined })
    } catch (error) {
      // 文件不是 docx、模型超时、提取不出结构都在这里：原因留在清单里，可以手动重新解析
      patchEntry(job.id, {
        status: 'failed',
        preview: null,
        error: describeError(error, '解析失败'),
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

  const addFiles = (picked: File[]) => {
    // 更新版本一次只认一份：已经有一份（解析中或待确认）就不再收，多选只取第一份
    if (versionOf && entries.length) {
      message.info('更新版本一次只处理一份 docx，请先保存或关闭当前这份')
      return
    }
    const accepted = versionOf ? picked.slice(0, 1) : picked
    if (versionOf && accepted.length < picked.length) {
      message.info('更新版本只取第一份 docx')
    }
    const seen = new Set(entries.map((entry) => fileKey(entry.file)))
    const fresh = accepted.filter((file) => {
      const key = fileKey(file)
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
    if (fresh.length < accepted.length) {
      message.info(`已跳过 ${picked.length - fresh.length} 个重复文件`)
    }
    if (!fresh.length) return
    const added: ImportEntry[] = fresh.map((file) => {
      entrySeq.current += 1
      return { id: `e${entrySeq.current}`, file, status: 'parsing', preview: null }
    })
    setEntries((prev) => [...prev, ...added])
    setCurrentId((prev) => prev ?? added[0].id)
    waiting.current.push(...added.map((entry) => ({ id: entry.id, file: entry.file })))
    pump()
  }

  /** antd 对这一批里的每个文件各调一次 beforeUpload：先攒着，等这一轮同步调用结束后一次性入队。 */
  const collectFiles = (picked: File) => {
    if (pendingBatch.current.length === 0) {
      queueMicrotask(() => {
        const batch = pendingBatch.current
        pendingBatch.current = []
        addFiles(batch)
      })
    }
    pendingBatch.current.push(picked)
    return false
  }

  /** 解析失败的文件重新解析：间歇性的超时、模型失败值得再试一次。 */
  const retryEntry = (id: string) => {
    const entry = entries.find((item) => item.id === id)
    if (!entry) return
    patchEntry(id, { status: 'parsing', error: undefined })
    waiting.current.push({ id, file: entry.file })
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

  /** 全部处理完：汇总一句、关抽屉。 */
  const finish = (list: ImportEntry[]) => {
    const saved = list.filter((entry) => entry.status === 'saved').length
    const failed = list.length - saved
    if (failed) message.warning(`本次共创建 ${saved} 份标准，${failed} 份未导入`)
    else if (saved > 1) message.success(`本次共创建 ${saved} 份标准`)
    onClose()
  }

  /** 保存完一份后：没有待处理的了就收尾（返回 true），否则跳到下一份还没保存的。 */
  const afterSave = (entryId: string, standard: CoaStandard): boolean => {
    const nextList = entries.map((item) =>
      item.id === entryId ? { ...item, status: 'saved' as const, standard, error: undefined } : item
    )
    const unfinished = nextList.some(
      (item) => item.status === 'ready' || item.status === 'parsing'
    )
    const stuck = nextList.some((item) => item.status === 'failed' || Boolean(item.error))
    if (!unfinished && !stuck) {
      finish(nextList)
      return true
    }
    const target = nextTodo(nextList, entryId)
    if (target) goTo(target.id)
    return false
  }

  const handleSave = async (entryId: string, input: DraftSaveInput) => {
    const entry = entries.find((item) => item.id === entryId)
    // 解析结果存在时文件一定已经选了（file 是它的来源）
    if (!entry?.preview) return
    setSavingId(entryId)
    try {
      let productId: string
      let product: CoaProduct | null = null
      let batchFields: CoaProductFieldInput[] | null = null
      if (input.productTarget === 'new') {
        const draft = entry.preview.product_draft
        const draftCode = (draft.code ?? input.code).trim().toUpperCase()
        const known = createdProducts.current.get(draftCode)
        if (known) {
          productId = known.id
          product = known
          // 同批已有产品：字段随标准载荷走，后端与产品默认对比，不同才落该模板的覆盖
          batchFields = input.fields
        } else {
          const created = await createCoaProduct({
            code: draft.code ?? input.code,
            name: draft.name ?? `新产品 ${Date.now()}`,
            name_en: draft.name_en,
          })
          if (!created.success || !created.data) {
            message.error(actionError(created))
            return
          }
          createdProducts.current.set(draftCode, created.data)
          productId = created.data.id
          product = created.data
          // 新产品的第一份字段集=产品默认（草稿直接落默认，标准不再带覆盖）
          const fieldsResult = await replaceCoaProductFields(productId, input.fields)
          if (!fieldsResult.success) {
            message.error(actionError(fieldsResult))
            return
          }
        }
      } else {
        productId = input.productTarget
        // 已有产品：字段随标准载荷走，后端与产品默认对比，不同才落该模板的覆盖
        batchFields = input.fields
      }
      const result = await createCoaStandard({
        product_id: productId,
        code: input.code,
        name: input.name,
        customer: input.customer || null,
        execution_standard: input.executionStandard || null,
        items: input.items,
        batch_fields: batchFields,
        raw_extract: entry.preview.raw_extract,
        // 更新版本：后端在同一事务里把旧版本停用并指向这份新标准
        supersede_standard_id: versionOf?.id,
      })
      if (!result.success || !result.data) {
        message.error(actionError(result))
        return
      }
      const standard = result.data
      // 只有一份时才接着标注：多份整批保存完不自动标注，之后在各标准页点「去标注模板」
      const willAnnotate = annotateAfter && entries.length === 1
      // 每份 docx 都先传成该标准的模板；接着标注的，标注抽屉会再传一次并直接开始标注
      let templateUploaded = false
      try {
        await uploadCoaTemplate(standard.id, entry.file)
        templateUploaded = true
      } catch {
        message.warning(`标准 ${standard.code} 已创建，但模板文件没传上：之后在「模板标注」里重新上传`)
      }
      const created = versionOf
        ? `新版本 ${standard.code} 已创建，旧版本 ${versionOf.code} 已停用`
        : '标准已创建'
      message.success(
        willAnnotate || !templateUploaded
          ? `${created}（${input.items.length} 个项目）`
          : `${created}（${input.items.length} 个项目），这份 docx 已留作模板`,
        willAnnotate || !templateUploaded ? undefined : 6
      )
      void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
      // 页面落到新建的标准上（含地址栏）；接着标注的，等这个导入抽屉关了再打开标注抽屉
      onSaved({
        standard,
        product,
        file: entry.file,
        annotate: willAnnotate,
        superseded: versionOf,
      })
      patchEntry(entryId, { status: 'saved', standard, error: undefined })
      afterSave(entryId, standard)
    } finally {
      setSavingId(null)
    }
  }

  const savedCount = entries.filter((entry) => entry.status === 'saved').length
  const parsingCount = entries.filter((entry) => entry.status === 'parsing').length
  const failedCount = entries.filter((entry) => entry.status === 'failed').length
  // 剩下的就是解析完、等人确认（或上次没保存成）的
  const reviewCount = entries.length - savedCount - parsingCount - failedCount
  const busy = savingId !== null
  const current = entries.find((entry) => entry.id === currentId) ?? null
  const currentReady = current && current.status === 'ready' && current.preview ? current : null
  const unsaved = entries.filter((entry) => entry.status === 'ready' || entry.status === 'parsing').length
  // 只有单份导入才给「保存后接着标注」；多份时整批保存完不标，这个勾选框也就不出现
  const singleImport = entries.length === 1
  const target = current ? nextTodo(entries, current.id) : null
  // 底栏主按钮按当前这份的状态换动作；只记动作名，读 ref 的调用留给点击回调
  const primary = (() => {
    if (currentReady) {
      return {
        text: versionOf ? '保存为新版本' : unsaved > 1 ? '保存并下一份' : '保存为标准',
        loading: savingId === currentReady.id,
        disabled: busy && savingId !== currentReady.id,
        act: 'save' as const,
      }
    }
    if (target) return { text: '下一份未确认', loading: false, disabled: busy, act: 'next' as const }
    if (parsingCount > 0) return { text: '解析中…', loading: false, disabled: true, act: 'none' as const }
    return { text: '完成', loading: false, disabled: busy, act: 'finish' as const }
  })()

  const runPrimary = () => {
    if (primary.act === 'save') draftRef.current?.save()
    else if (primary.act === 'next' && target) goTo(target.id)
    else if (primary.act === 'finish') finish(entries)
  }

  return (
    <Drawer
      title={
        <div>
          <div className={styles.modalTitle}>
            {versionOf ? `更新版本：${versionOf.code}` : '导入 docx 生成客户标准'}
          </div>
          <div className={styles.modalSubtitle}>
            {versionOf
              ? '导入新版 docx，核对后保存为新标准：旧版本随之停用，它名下没出过报的登记迁入新版本'
              : '可一次拖入多份：从 COA 模板提取检测项目，逐份确认后保存为标准；每份 docx 都留作该标准的模板'}
          </div>
        </div>
      }
      open
      size="min(1280px, 100vw)"
      onClose={onClose}
      // 点遮罩不关闭：正在编辑的草稿会整份丢失
      mask={{ closable: false }}
      styles={{
        header: { padding: '18px 32px', borderBlockEnd: '1px solid var(--color-hairline-soft)' },
        // 内边距交给 .root：滚动条贴抽屉边缘，内容与它留出 32px
        body: { padding: 0 },
        footer: { padding: '16px 32px', borderBlockStart: '1px solid var(--color-hairline-soft)' },
      }}
      footer={
        <div className={styles.footer}>
          {currentReady &&
            (singleImport ? (
              <Checkbox
                className={styles.footerOption}
                checked={annotateAfter}
                disabled={busy}
                onChange={(e) => setAnnotateAfter(e.target.checked)}
              >
                保存后用这份 docx 标注模板
              </Checkbox>
            ) : (
              <span className={styles.footerNote}>
                多份一起导入，保存后不自动标注模板；之后在标准页点「去标注模板」
              </span>
            ))}
          <Button onClick={onClose}>返回</Button>
          {entries.length > 0 && (
            <Button
              type="primary"
              loading={primary.loading}
              disabled={primary.disabled}
              onClick={runPrimary}
            >
              {primary.text}
            </Button>
          )}
        </div>
      }
    >
      <div className={`${styles.root} ${importStyles.importRoot}`}>
        {entries.length === 0 ? (
          <Upload.Dragger
            multiple={!versionOf}
            accept=".docx"
            showUploadList={false}
            className={styles.dropzone}
            beforeUpload={collectFiles}
          >
            <FileWordOutlined className={styles.dropIcon} />
            <span className={styles.dropTitle}>
              {versionOf ? '拖入新版的 COA 模板 docx' : '拖入 COA 模板 docx，可一次多份'}
            </span>
            <span className={styles.dropHint}>
              或点击选择文件（.doc 请先另存为 .docx）；解析出的检测项目逐份确认后才保存
            </span>
          </Upload.Dragger>
        ) : (
          <>
            {/* 保存期间不能继续添加文件，避免请求返回时用旧列表收尾丢文件；更新版本只收一份，不给继续添加 */}
            {!versionOf && (
              <div className={importStyles.addRow}>
                <Upload.Dragger
                  className={`${railStyles.fileBar} ${importStyles.addRowBar}`}
                  accept=".docx"
                  multiple
                  showUploadList={false}
                  disabled={busy}
                  beforeUpload={collectFiles}
                >
                  <div className={railStyles.fileRow}>
                    <PlusOutlined className={railStyles.fileIcon} />
                    <span className={railStyles.filePrompt}>点击或拖入继续添加 docx，可多选</span>
                    <span className={railStyles.tally} aria-live="polite">
                      <span className={railStyles.tallyItem}><b>{entries.length}</b> 份</span>
                      {savedCount > 0 && <span className={railStyles.tallyItem}><b>{savedCount}</b> 已保存</span>}
                      {reviewCount > 0 && <span className={railStyles.tallyItem}><b>{reviewCount}</b> 待确认</span>}
                      {parsingCount > 0 && <span className={railStyles.tallyItem}><b>{parsingCount}</b> 解析中</span>}
                      {failedCount > 0 && <span className={railStyles.tallyItem}><b>{failedCount}</b> 未导入</span>}
                    </span>
                  </div>
                </Upload.Dragger>
              </div>
            )}

            <div className={importStyles.importLayout}>
              <nav className={`${railStyles.fileRail} ${styles.rail}`} aria-label="导入文件" ref={railRef}>
                <div className={railStyles.railHead}>
                  <span className={railStyles.railTitle}>文件</span>
                  <span className={railStyles.railTally}>已保存 {savedCount} / {entries.length}</span>
                </div>
                <div className={railStyles.railList}>
                  {entries.map((entry, index) => {
                    const active = entry.id === currentId
                    const status = railStatus(entry)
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
                          <span
                            className={`${railStyles.railSub} ${
                              status.tone === 'error'
                                ? railStyles.railOvers
                                : status.tone === 'warn'
                                  ? railStyles.railPossible
                                  : ''
                            }`}
                            title={status.text}
                          >
                            {status.text}
                          </span>
                        </span>
                        <span className={railStyles.railIcon}>
                          {entry.status === 'parsing' ? (
                            <LoadingOutlined className={railStyles.railIconSpin} />
                          ) : status.tone === 'error' ? (
                            <CloseCircleFilled className={railStyles.railIconError} />
                          ) : entry.status === 'saved' ? (
                            <CheckCircleFilled className={railStyles.railIconOk} />
                          ) : status.tone === 'warn' ? (
                            <ExclamationCircleFilled className={railStyles.railIconWarn} />
                          ) : (
                            <MinusCircleFilled />
                          )}
                        </span>
                      </button>
                    )
                  })}
                </div>
              </nav>

              <div className={importStyles.stage} ref={stageRef}>
                <div className={styles.stageInner}>
                  {current?.status === 'parsing' && (
                    <StateBlock icon={<LoadingOutlined />} title="正在解析…">
                      <span>每份通常十几秒到一分钟，请勿关闭</span>
                    </StateBlock>
                  )}
                  {current?.status === 'failed' && (
                    <StateBlock
                      icon={<CloseCircleFilled className={railStyles.stateIconError} />}
                      title="这份文件不能导入"
                    >
                      <span>{current.error}</span>
                      <Button
                        icon={<ReloadOutlined />}
                        disabled={busy}
                        onClick={() => retryEntry(current.id)}
                      >
                        重新解析
                      </Button>
                    </StateBlock>
                  )}
                  {current?.status === 'saved' && (
                    <StateBlock
                      icon={<CheckCircleFilled className={railStyles.stateIconOk} />}
                      title={`已保存为标准 ${current.standard?.code ?? ''}`}
                    >
                      <span>
                        {current.preview
                          ? `共 ${current.preview.standard_draft.items.length} 个检测项目`
                          : null}
                      </span>
                    </StateBlock>
                  )}
                  {/* 每份解析完的草稿面板各自挂载，只露出当前这份：切文件时表单和行集的编辑状态不丢。
                      外层只负责显隐（hidden），不带布局类，免得 display 压过它 */}
                  {entries.map((entry) =>
                    entry.status === 'ready' && entry.preview ? (
                      <div key={entry.id} hidden={entry.id !== currentId}>
                        <div className={importStyles.review}>
                          <DraftPanel
                            ref={entry.id === currentId ? draftRef : undefined}
                            preview={entry.preview}
                            products={products}
                            versionOf={versionOf}
                            onSave={(input) => handleSave(entry.id, input)}
                          />
                        </div>
                      </div>
                    ) : null
                  )}
                </div>
              </div>
            </div>
          </>
        )}
      </div>
    </Drawer>
  )
}
