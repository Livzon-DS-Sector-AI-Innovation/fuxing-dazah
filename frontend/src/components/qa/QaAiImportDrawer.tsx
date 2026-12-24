'use client'

import { useImperativeHandle, useRef, useState, type Ref } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, App, Button, Checkbox, DatePicker, Drawer, Form, Input, Select, Upload } from 'antd'
import {
  CheckCircleFilled,
  FileWordOutlined,
  LoadingOutlined,
  PlusOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { confirmQaAiImport, fetchQaAiImportTypes, previewQaAiImport } from '@/lib/api/qa'
import type { QaAiImportConfirm, QaAiImportPreview, QaDepartmentReference } from '@/types/qa'
import { focusFirstError } from './coa/coaStandardCode'
import {
  matchIssuingDepartment,
  newSpecRow,
  rowsToSpecItems,
  specInfoOf,
  specStructureOf,
  toSpecRows,
  validateSpecRows,
  type QaSpecInfo,
  type QaSpecItemRow,
} from './QaSpecModel'
import { QaSpecInfoInputs } from './QaSpecInfo'
import { QaSpecItemsTable } from './QaSpecItemsTable'
import drawerStyles from './coa/CoaImportStandardModal.module.css'
import styles from './QaStructuredData.module.css'

const DATE_FORMAT = 'YYYY-MM-DD'

// 与台账登记弹窗同口径：责任部门存飞书部门 ID（没有才是引用 ID）
const departmentValue = (item: QaDepartmentReference) => item.feishu_department_id || item.id

interface LedgerFormValues {
  document_no: string
  version_label: string
  title: string
  effective_date?: Dayjs | null
  department_id?: string
}

const sameCode = (left: string, right: string) => left.trim().toUpperCase() === right.trim().toUpperCase()

interface ReviewPanelHandle {
  save: () => void
}

/** 核对区：台账信息 + 产品信息 + 检验项目。useForm 随本组件挂载即连接（提取完成才渲染）。 */
function ReviewPanel({
  ref,
  preview,
  departments,
  canSetCurrent,
  onSave,
}: {
  ref?: Ref<ReviewPanelHandle>
  preview: QaAiImportPreview
  departments: QaDepartmentReference[]
  canSetCurrent: boolean
  onSave: (input: QaAiImportConfirm) => Promise<void>
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<LedgerFormValues>()
  const { draft, existing } = preview
  const [info, setInfo] = useState<QaSpecInfo>(() => specInfoOf(draft))
  const [rows, setRows] = useState<QaSpecItemRow[]>(() => toSpecRows(draft.items, preview.row_flags))
  const [focusRowKey, setFocusRowKey] = useState<string | null>(null)
  // 新台账（或台账还没有现行版本）默认设为现行；已有现行版本时不抢，要换由人勾
  const [makeCurrent, setMakeCurrent] = useState(() => !existing?.current_version_label)
  // 页眉的「颁发部门」多半就是责任部门：按名称在飞书部门里预选（尾部的「（QA部）」这类后缀不算差异），不对可以改
  const departmentMatch = matchIssuingDepartment(departments, draft.file.issuing_department)
  const issuingDepartment = departmentMatch.department
  const initialTitle = existing?.title ?? draft.file.title ?? ''
  const initialDepartmentId = existing
    ? existing.responsible_department_id ?? undefined
    : issuingDepartment
      ? departmentValue(issuingDepartment)
      : undefined

  const documentNo = Form.useWatch('document_no', form) ?? draft.file.document_no ?? ''
  const versionLabel = Form.useWatch('version_label', form) ?? draft.file.version ?? ''
  // 同编号台账是按提取到的编号查的；编号被动过就以保存时的后端校验为准，这里不再下结论
  const existingApplies = Boolean(existing) && sameCode(documentNo, draft.file.document_no ?? '')
  const reuseExisting = existingApplies ? existing : null
  const typeConflict = Boolean(existingApplies && existing && existing.document_type_id !== preview.document_type.id)
  const versionTaken = Boolean(
    existingApplies && existing?.version_labels.some((label) => sameCode(label, versionLabel)),
  )
  const flaggedRows = rows.filter((row) => row.flag).length

  const handleAddRow = () => {
    const row = newSpecRow()
    setRows([...rows, row])
    setFocusRowKey(row.key)
  }

  const handleSave = async () => {
    // 校验失败时 antd 已在字段上标红，这里把焦点送过去并中断，不再向外抛 rejection
    const values = await form.validateFields().catch(() => {
      focusFirstError(form)
      return null
    })
    if (!values) return
    if (typeConflict) {
      message.warning(`编号 ${documentNo} 已登记为其他文件类型，不能按「${preview.document_type.name}」导入`)
      return
    }
    if (versionTaken) {
      message.warning(`版本号 ${versionLabel} 已登记，请换一个版本号`)
      return
    }
    const problem = validateSpecRows(rows)
    if (problem) {
      message.warning(problem)
      return
    }
    const documentNoValue = values.document_no.trim()
    const versionLabelValue = values.version_label.trim()
    const title = reuseExisting ? reuseExisting.title : values.title.trim()
    const departmentId = reuseExisting
      ? reuseExisting.responsible_department_id
      : values.department_id ?? null
    const department = departments.find((item) => departmentValue(item) === departmentId)
    const departmentName = reuseExisting
      ? reuseExisting.responsible_department_name_snapshot
      : department?.name ?? null
    await onSave({
      document_type_id: preview.document_type.id,
      document_no: documentNoValue,
      title,
      version_label: versionLabelValue,
      responsible_department_id: departmentId,
      responsible_department_name_snapshot: departmentName,
      set_current: canSetCurrent && makeCurrent,
      structure: specStructureOf(
        {
          ...info,
          effective_date: values.effective_date ? values.effective_date.format(DATE_FORMAT) : '',
        },
        {
          document_no: documentNoValue,
          document_no_full: draft.file.document_no_full,
          version_label: versionLabelValue,
          title,
        },
        rowsToSpecItems(rows),
        draft.meta,
      ),
    })
  }

  // 保存动作固定在抽屉底栏，这里只暴露触发入口
  useImperativeHandle(ref, () => ({ save: () => { void handleSave() } }))

  // 现行版本号只在「同编号台账」这条提示确实适用时才拿来说事
  const currentLabel = existingApplies ? existing?.current_version_label : undefined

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
      {existingApplies && existing && (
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
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            document_no: draft.file.document_no ?? '',
            version_label: draft.file.version ?? '',
            title: initialTitle,
            effective_date: draft.file.effective_date ? dayjs(draft.file.effective_date) : null,
            department_id: initialDepartmentId,
          }}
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
          <Checkbox checked={makeCurrent} onChange={(event) => setMakeCurrent(event.target.checked)}>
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
        <QaSpecInfoInputs value={info} onChange={setInfo} omit={['effective_date']} />
      </section>

      <section className={drawerStyles.section}>
        <header className={drawerStyles.sectionHead}>
          <div>
            <h3 className={drawerStyles.sectionTitle}>
              检验项目<span className={drawerStyles.count}>{rows.length}</span>
            </h3>
            <p className={drawerStyles.sectionHint}>一条表格行一条，可直接编辑、增删、调整顺序；检验方法编号供 COA 客户标准按项目名对照</p>
          </div>
          <Button icon={<PlusOutlined />} onClick={handleAddRow}>新增项目</Button>
        </header>
        <QaSpecItemsTable
          rows={rows}
          onChange={setRows}
          editable
          scrollY={false}
          focusRowKey={focusRowKey}
        />
      </section>
    </>
  )
}

/**
 * 标准文件 AI 导入：拖入 docx → 直读提取（约 15～60 秒）→ 人工核对 → 一步完成
 * 建台账、登记版本、存文件、写结构化数据。提取只产草稿，确认后才落库；草案拒收。
 * 关闭即销毁，重新打开从选文件开始。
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
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<QaAiImportPreview | null>(null)
  const [parsing, setParsing] = useState(false)
  const [saving, setSaving] = useState(false)
  // 提取失败的原文（如草案拒收原因）：留在选择区，不只是一闪而过的提示
  const [failure, setFailure] = useState<string | null>(null)
  // 重新选文件时整块核对区重挂载（表单初值、行集都按新的提取结果重置）
  const [previewSeq, setPreviewSeq] = useState(0)
  const requestSeq = useRef(0)
  const reviewRef = useRef<ReviewPanelHandle>(null)

  const types = typesQuery.data ?? []
  // 现在只有「质量标准」一种类型，不露出类型选择器；以后多了再加
  const typeId = types[0]?.document_type_id

  const handleFile = async (picked: File) => {
    if (!typeId) {
      message.warning('AI 导入类型还没加载成功，请稍后重试')
      return
    }
    requestSeq.current += 1
    const request = requestSeq.current
    setFile(picked)
    setParsing(true)
    setFailure(null)
    setPreview(null)
    try {
      const result = await previewQaAiImport(picked, typeId)
      // 提取要几十秒，期间可能又选了别的文件或关了抽屉：旧结果作废
      if (request !== requestSeq.current) return
      setPreview(result)
      setPreviewSeq((seq) => seq + 1)
    } catch (error) {
      if (request !== requestSeq.current) return
      setFailure(error instanceof Error ? error.message : '提取失败')
      setFile(null)
    } finally {
      if (request === requestSeq.current) setParsing(false)
    }
  }

  // 关闭即重来：状态挂在本组件、不随抽屉销毁，得手动清掉这次的文件与草稿，
  // 并作废还在路上的提取结果（否则下次打开先冒出上一次的内容）
  const reset = () => {
    requestSeq.current += 1
    setFile(null)
    setPreview(null)
    setFailure(null)
    setParsing(false)
  }

  const handleSave = async (input: QaAiImportConfirm) => {
    // 核对区存在时文件一定已经选了（file 是它的来源）
    if (!file) return
    setSaving(true)
    try {
      const document = await confirmQaAiImport(input, file)
      message.success(`已登记「${document.title}」版本 ${input.version_label}，共 ${input.structure.items.length} 个检验项目`)
      // 保存成功后是页面把抽屉关掉的，不走 handleClose，这里也得清
      reset()
      onSaved(document.id)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const handleClose = () => {
    reset()
    onClose()
  }

  return (
    <Drawer
      title={
        <div>
          <div className={drawerStyles.modalTitle}>AI 导入标准文件</div>
          <div className={drawerStyles.modalSubtitle}>
            直读 docx 提取文件编号、版本号、标题与检验项目，核对后一步完成登记；草案文件会被拒收
          </div>
        </div>
      }
      open={open}
      size="min(1120px, 100vw)"
      onClose={handleClose}
      // 点遮罩不关闭：核对到一半的草稿会整份丢失
      mask={{ closable: false }}
      destroyOnHidden
      styles={{
        header: { padding: '18px 32px', borderBlockEnd: '1px solid var(--color-hairline-soft)' },
        // 内边距交给 .root：滚动条贴抽屉边缘，内容与它留出 32px
        body: { padding: 0 },
        footer: { padding: '16px 32px', borderBlockStart: '1px solid var(--color-hairline-soft)' },
      }}
      footer={
        <div className={drawerStyles.footer}>
          <Button onClick={handleClose}>取消</Button>
          {preview && (
            <Button
              type="primary"
              loading={saving}
              onClick={() => reviewRef.current?.save()}
            >
              保存并登记
            </Button>
          )}
        </div>
      }
    >
      <div className={drawerStyles.root}>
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
        {file ? (
          <div className={drawerStyles.sourceCard}>
            <span className={drawerStyles.sourceIcon}><FileWordOutlined /></span>
            <div className={drawerStyles.sourceBody}>
              <div className={drawerStyles.sourceName} title={file.name}>{file.name}</div>
              <div className={`${drawerStyles.sourceMeta} ${preview ? drawerStyles.sourceMatched : ''}`}>
                {parsing
                  ? <><LoadingOutlined spin /> 正在提取，通常 15～60 秒，请勿关闭…</>
                  : preview
                    ? <><CheckCircleFilled /> 已提取 {preview.draft.items.length} 个检验项目，请逐项核对</>
                    : null}
              </div>
            </div>
            <Upload
              maxCount={1}
              accept=".docx"
              showUploadList={false}
              beforeUpload={(picked) => {
                void handleFile(picked)
                return false
              }}
            >
              <Button size="small" icon={<UploadOutlined />} loading={parsing}>重新选择</Button>
            </Upload>
          </div>
        ) : (
          <Upload.Dragger
            maxCount={1}
            accept=".docx"
            showUploadList={false}
            disabled={!typeId}
            className={drawerStyles.dropzone}
            beforeUpload={(picked) => {
              void handleFile(picked)
              return false
            }}
          >
            <FileWordOutlined className={drawerStyles.dropIcon} />
            <span className={drawerStyles.dropTitle}>拖入质量标准 docx</span>
            <span className={drawerStyles.dropHint}>
              或点击选择文件（.doc 请先另存为 .docx），提取结果核对后才登记
            </span>
          </Upload.Dragger>
        )}
        {failure && <Alert type="error" showIcon title="这份文件不能导入" description={failure} />}
        {preview && (
          <ReviewPanel
            key={previewSeq}
            ref={reviewRef}
            preview={preview}
            departments={departments}
            canSetCurrent={canSetCurrent}
            onSave={handleSave}
          />
        )}
      </div>
    </Drawer>
  )
}
