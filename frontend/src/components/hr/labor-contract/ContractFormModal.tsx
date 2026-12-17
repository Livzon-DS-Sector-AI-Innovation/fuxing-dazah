'use client'

// 合同表单弹窗：录入（mode=create）/ 编辑（edit）。
// 合同没有流转状态，续签的合同也在这里按「录入一份新合同」登记（签订次数放进这位员工的合同
// 时间线自动推算，可人工指定）；期限按合同上实际的起止日期填，不按次数硬算。
// 录入时可以顺手选扫描件，保存后按顺序：录合同 → 归档扫描件 → （勾选了）发送签收确认。
// 三步各走各的接口：合同一旦录进去，后面哪一步失败都不重录（重录会撞签订次数），
// 弹窗照常关闭，按走到哪一步提示，剩下的到合同详情里补办。
// 录入表单分两栏：左栏填合同信息与期限，右栏是随表单实时变化的合同摘要和（HR 的）归档与签收。

import { useRef, useState } from 'react'
import { App, Checkbox, DatePicker, Form, Input, Modal, Select, Upload } from 'antd'
import type { UploadFile } from 'antd'
import { DeleteOutlined, FileTextOutlined, InboxOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import {
  createLaborContract,
  fetchContractEntryPreview,
  updateLaborContract,
} from '@/actions/hr'
import { sendContractReceipt, uploadContractArchive } from '@/lib/api/hr'
import { formatSize, seqLabel } from '@/lib/hr'
import type { ContractEntryPreview, LaborContract } from '@/types/hr'
import { ACCEPT, MAX_SIZE_MB } from './ContractArchiveUploadModal'
import styles from './laborContract.module.css'

export type ContractFormMode = 'create' | 'edit'

interface Props {
  open: boolean
  mode: ContractFormMode
  contract?: LaborContract | null
  /** 能归档扫描件（仅 HR）：录入时才显示「合同扫描件」和「保存后发送签收确认」 */
  canArchive?: boolean
  onClose: () => void
  /** 保存成功；带上后端返回的那份合同 */
  onSaved: (saved?: LaborContract) => void
}

interface FormValues {
  employee_option?: { value: string; label: string }
  /** 'auto' = 放进合同时间线自动推算；数字 = 人工指定 */
  seq_option?: 'auto' | number
  start_date?: Dayjs
  open_ended?: boolean
  end_date?: Dayjs
  sign_date?: Dayjs
  position?: string
  remark?: string
  /** 保存后给员工本人发送签收确认；选了扫描件才能勾 */
  send_receipt?: boolean
}

/** 可选的签订次数：公司规则第 3 次起是无固定期限，只到第三次；编辑第 3 次以后的存量合同时带上它自己那一项 */
function seqOptions(current?: number | null): { value: number; label: string }[] {
  const seqNos = current != null && current > 3 ? [1, 2, 3, current] : [1, 2, 3]
  return seqNos.map((seqNo) => ({ value: seqNo, label: seqLabel(seqNo) }))
}

interface SummaryProps {
  chosenSeq: number | null
  preview: ContractEntryPreview | null
  previewLoading: boolean
  startDate?: Dayjs
  endDate?: Dayjs
  openEnded: boolean
}

/**
 * 合同摘要：期限取表单里将要保存的起止日期，不照搬推算结果——人把到期日改掉之后，
 * 摘要也要跟着变，不能还挂着旧算法算出来的日期。
 */
function ContractSummary({ chosenSeq, preview, previewLoading, startDate, endDate, openEnded }: SummaryProps) {
  const seqText = chosenSeq != null
    ? seqLabel(chosenSeq)
    : previewLoading ? null : preview?.seq_label ?? null
  const startText = startDate?.format('YYYY-MM-DD')
  const endText = openEnded ? '无固定期限' : endDate?.format('YYYY-MM-DD')
  const periodText = startText || endText
    ? `${startText ?? '起始日待填'} ~ ${endText ?? '到期日待填'}`
    : '按下方填写的起止日期'
  const basisText = chosenSeq != null
    ? '人工指定'
    : preview
      ? (preview.years_employed != null ? `司龄 ${preview.years_employed} 年` : '按已有合同排时间线')
      : null

  return (
    <div aria-live="polite">
      {seqText ? (
        <>
          <p className={styles.summarySeq}>{seqText}</p>
          <dl className={styles.summaryList}>
            <div className={styles.summaryRow}>
              <dt>合同期限</dt>
              <dd>{periodText}</dd>
            </div>
            {basisText && (
              <div className={styles.summaryRow}>
                <dt>推算依据</dt>
                <dd>{basisText}</dd>
              </div>
            )}
          </dl>
        </>
      ) : (
        <p className={styles.summaryEmpty}>
          {previewLoading ? '正在按合同时间线推算…' : '选择员工和起始日后，自动推算签订次数与到期日。'}
        </p>
      )}
    </div>
  )
}

const errorText = (e: unknown, fallback: string): string => (e instanceof Error ? e.message : fallback)

const TITLE: Record<ContractFormMode, string> = { create: '录入劳动合同', edit: '编辑合同' }

export default function ContractFormModal(props: Props) {
  // 只在打开时挂载：表单实例随弹窗创建、销毁，每次打开读到的都是这份合同的最新值
  return props.open ? <ContractFormDialog {...props} /> : null
}

/** 弹窗本体（自带表单实例与录入推算状态） */
function ContractFormDialog({ open, mode, contract, canArchive = false, onClose, onSaved }: Props) {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [saving, setSaving] = useState(false)
  const isCreate = mode === 'create'
  // 录入时顺手选的扫描件：只存在表单里，点「保存」才随合同一起提交
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const scanFile = fileList[0]?.originFileObj as File | undefined
  const sendReceipt = Form.useWatch('send_receipt', form) ?? false
  // 录入时显示上传槽和「保存后发送签收确认」：归档扫描件仅限 HR
  const withScan = isCreate && canArchive

  // 员工下拉：录入时远程搜索在职员工（与提醒配置卡的口径一致）
  const [employeeOptions, setEmployeeOptions] = useState<{ value: string; label: string }[]>([])
  const [employeeSearching, setEmployeeSearching] = useState(false)

  // 录入预推：缺省签订次数 + 按规则算出的到期日（后端按入职日期、已有合同排时间线）
  const [preview, setPreview] = useState<ContractEntryPreview | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const previewSeqRef = useRef(0)
  // 上次自动填进表单的到期日：只有当前值仍等于它（或空着）才允许被新的推算结果覆盖
  const autoEndRef = useRef<string | null>(null)

  const seqOption = Form.useWatch('seq_option', form)
  const openEnded = Form.useWatch('open_ended', form) ?? false
  const startDate = Form.useWatch('start_date', form)
  const endDate = Form.useWatch('end_date', form)
  const chosenSeq = typeof seqOption === 'number' ? seqOption : null

  // 选人搜索序号：全模块唯一没守卫的远程搜索，慢响应晚归会把「李四」的
  // 输入框配上「张三」的候选，误选后合同录到错误员工名下
  const employeeSearchSeqRef = useRef(0)
  const searchEmployees = async (keyword: string) => {
    const seq = ++employeeSearchSeqRef.current
    setEmployeeSearching(true)
    try {
      const { fetchEmployeesAction } = await import('@/actions/hr')
      const d = await fetchEmployeesAction({
        status: '在职',
        keyword: keyword || undefined,
        page: 1,
        page_size: 20,
      })
      if (seq !== employeeSearchSeqRef.current) return
      setEmployeeOptions(
        d.data.map((e) => ({
          value: e.employee_number,
          label: `${e.name}（${e.employee_number || '-'}，${e.department || '-'}）`,
        })),
      )
    } catch { /* 静默：保留下拉里的上一次结果 */ }
    finally {
      if (seq === employeeSearchSeqRef.current) setEmployeeSearching(false)
    }
  }

  /** 换了员工或起始日就重新推算；到期日跟着推算结果走（人手动改过的不动） */
  const refreshPreview = async () => {
    if (!isCreate) return
    const values = form.getFieldsValue()
    const employeeNumber = values.employee_option?.value
    const start = values.start_date
    if (!employeeNumber || !start) {
      setPreview(null)
      return
    }
    const seq = ++previewSeqRef.current
    setPreviewLoading(true)
    try {
      const res = await fetchContractEntryPreview(employeeNumber, start.format('YYYY-MM-DD'))
      if (seq !== previewSeqRef.current) return
      setPreview(res.data)
      // 到期日还等于上次自动填的那个值（或空着）就换成新算的；人手动改过的不覆盖。
      // 只判断「有没有值」是不够的：改了起始日 / 换了员工后，旧自动值会留在表单里，
      // 摘要显示的是新算的到期日，两处不一致，保存下去就是错的日期。
      const current = form.getFieldValue('end_date') as Dayjs | undefined
      const currentText = current ? current.format('YYYY-MM-DD') : null
      if (!form.getFieldValue('open_ended') && (!currentText || currentText === autoEndRef.current)) {
        autoEndRef.current = res.data.end_date
        form.setFieldsValue({ end_date: res.data.end_date ? dayjs(res.data.end_date) : undefined })
      }
    } catch {
      if (seq === previewSeqRef.current) setPreview(null)
    } finally {
      if (seq === previewSeqRef.current) setPreviewLoading(false)
    }
  }

  /** 录入之后的两步：归档扫描件、发送签收确认。失败不抛出——合同已经录进去了，由调用方按走到哪一步提示 */
  const afterCreate = async (contractId: string) => {
    if (!scanFile) return { done: 'none' as const, error: null }
    try {
      await uploadContractArchive(contractId, scanFile)
    } catch (e) {
      return { done: 'none' as const, error: { step: '扫描件上传', reason: errorText(e, '请稍后重试') } }
    }
    if (!sendReceipt) return { done: 'archived' as const, error: null }
    try {
      await sendContractReceipt(contractId)
    } catch (e) {
      return { done: 'archived' as const, error: { step: '签收确认发送', reason: errorText(e, '请稍后重试') } }
    }
    return { done: 'sent' as const, error: null }
  }

  /** 拿掉扫描件：签收确认随之不可发送，勾选一并取消 */
  const removeScan = () => {
    setFileList([])
    form.setFieldsValue({ send_receipt: false })
  }

  const submit = async (values: FormValues) => {
    // 扫描件的格式先在浏览器里粗检：合同一录进去就不能重录，格式不对要在录之前拦下
    if (isCreate && scanFile && !ACCEPT.split(',').some((ext) => scanFile.name.toLowerCase().endsWith(ext))) {
      message.error('合同扫描件只支持 PDF、JPG、PNG、WebP')
      return
    }
    setSaving(true)
    let saved: LaborContract | undefined
    try {
      if (isCreate) {
        const r = await createLaborContract({
          employee_number: values.employee_option?.value || '',
          start_date: values.start_date!.format('YYYY-MM-DD'),
          end_date: values.open_ended || !values.end_date ? null : values.end_date.format('YYYY-MM-DD'),
          sign_date: values.sign_date ? values.sign_date.format('YYYY-MM-DD') : null,
          seq_no: typeof values.seq_option === 'number' ? values.seq_option : null,
          remark: null,
        })
        saved = r.data
        if (saved.id) {
          const after = await afterCreate(saved.id)
          if (after.error) {
            const done = after.done === 'archived' ? '合同已录入、扫描件已归档，但' : '合同已录入，但'
            message.warning(`${done}${after.error.step}失败：${after.error.reason}。可在合同详情里补办`)
          } else {
            message.success(
              after.done === 'sent' ? '合同已录入，签收确认已发送'
                : after.done === 'archived' ? '合同已录入，扫描件已归档'
                  : '合同已录入',
            )
          }
        }
      } else if (contract?.id) {
        const r = await updateLaborContract(contract.id, {
          seq_no: typeof values.seq_option === 'number' ? values.seq_option : (contract.seq_no ?? 1),
          start_date: values.start_date!.format('YYYY-MM-DD'),
          end_date: values.open_ended || !values.end_date ? null : values.end_date.format('YYYY-MM-DD'),
          sign_date: values.sign_date ? values.sign_date.format('YYYY-MM-DD') : null,
          position: values.position?.trim() || null,
          remark: values.remark?.trim() || null,
        })
        saved = r.data
        message.success('已保存')
      }
      onSaved(saved)
    } catch (e) {
      message.error(errorText(e, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  /** 校验失败把焦点交给第一个出错字段 */
  const handleOk = () => {
    form.validateFields()
      .then((v) => submit(v as FormValues))
      .catch(({ errorFields }) => {
        if (errorFields?.length) {
          form.scrollToField(errorFields[0].name, { focus: true, block: 'center', scrollMode: 'if-needed' })
        }
      })
  }

  const seqItem = (
    <Form.Item
      name="seq_option"
      label="签订次数"
      extra={isCreate ? '缺省按合同时间线自动推算；非标准履历可人工指定' : undefined}
    >
      <Select
        loading={previewLoading}
        options={[
          ...(isCreate
            ? [{
                value: 'auto' as const,
                label: previewLoading ? '自动推算中…' : preview ? `自动推算（${preview.seq_label}）` : '自动推算',
              }]
            : []),
          ...seqOptions(contract?.seq_no),
        ]}
      />
    </Form.Item>
  )

  const periodFields = (
    <>
      <div className={styles.periodRow}>
        <Form.Item
          name="start_date"
          label="起始日"
          rules={[{ required: true, message: '请选择起始日' }]}
        >
          <DatePicker style={{ width: '100%' }} />
        </Form.Item>
        <span className={styles.periodJoin} aria-hidden="true">至</span>
        <Form.Item
          name="end_date"
          label="到期日"
          required={!openEnded}
          dependencies={['open_ended', 'start_date']}
          rules={[{
            validator: (_, value: Dayjs | undefined) => {
              if (openEnded) return Promise.resolve()
              if (!value) return Promise.reject(new Error('请选择到期日，或勾选无固定期限'))
              const start = form.getFieldValue('start_date') as Dayjs | undefined
              if (start && !value.isAfter(start)) return Promise.reject(new Error('到期日应晚于起始日'))
              return Promise.resolve()
            },
          }]}
        >
          <DatePicker style={{ width: '100%' }} disabled={openEnded} placeholder={openEnded ? '无固定期限' : '按合同上的日期'} />
        </Form.Item>
      </div>
      <Form.Item
        name="open_ended"
        valuePropName="checked"
        className={styles.openEndedItem}
      >
        <Checkbox>无固定期限（不设到期日）</Checkbox>
      </Form.Item>
    </>
  )

  const signDateItem = (
    <Form.Item name="sign_date" label="签订日（选填）">
      <DatePicker style={{ width: '100%' }} />
    </Form.Item>
  )

  const subtitle = isCreate
    ? (withScan ? '按合同原件填写；扫描件与签收确认也可稍后在合同详情补办。' : '按合同原件填写。')
    : undefined
  const modalWidth = isCreate ? (withScan ? 880 : 760) : 560

  return (
    <Modal
      open={open}
      centered
      width={modalWidth}
      title={(
        <div className={styles.formTitle}>
          <h2 className={styles.formTitleMain}>
            {contract ? `${TITLE[mode]}：${contract.name}` : TITLE[mode]}
          </h2>
          {subtitle && <p className={styles.formTitleSub}>{subtitle}</p>}
        </div>
      )}
      okText="保存"
      confirmLoading={saving}
      onCancel={onClose}
      onOk={handleOk}
      styles={{ body: { maxHeight: 'calc(100vh - 200px)', overflowY: 'auto', paddingTop: 4 } }}
    >
      <Form<FormValues>
        form={form}
        layout="vertical"
        className={styles.contractForm}
        initialValues={isCreate
          ? { seq_option: 'auto', open_ended: false, send_receipt: false }
          : {
              seq_option: contract?.seq_no ?? 1,
              start_date: contract?.start_date ? dayjs(contract.start_date) : undefined,
              open_ended: !contract?.end_date,
              end_date: contract?.end_date ? dayjs(contract.end_date) : undefined,
              sign_date: contract?.sign_date ? dayjs(contract.sign_date) : undefined,
              position: contract?.position || undefined,
              remark: contract?.remark || undefined,
            }}
        onValuesChange={(changed) => {
          if (isCreate && ('employee_option' in changed || 'start_date' in changed)) void refreshPreview()
          if ('open_ended' in changed && changed.open_ended) form.setFieldsValue({ end_date: undefined })
        }}
      >
        {isCreate ? (
          <div className={styles.formLayout}>
            <div className={styles.formMain}>
              <fieldset className={styles.formGroup}>
                <legend className={styles.formGroupTitle}>合同信息</legend>
                <Form.Item
                  name="employee_option"
                  label="员工"
                  rules={[{ required: true, message: '请选择员工' }]}
                >
                  {/* labelInValue：表单值是 { value: 工号, label }，录入预推和提交都按 .value 取工号 */}
                  <Select
                    showSearch
                    labelInValue
                    filterOption={false}
                    options={employeeOptions}
                    loading={employeeSearching}
                    placeholder="输入姓名 / 工号搜索在职员工"
                    onSearch={(v) => void searchEmployees(v)}
                    onOpenChange={(o) => { if (o && employeeOptions.length === 0) void searchEmployees('') }}
                    notFoundContent={employeeSearching ? '搜索中…' : undefined}
                  />
                </Form.Item>
                {seqItem}
              </fieldset>

              <fieldset className={styles.formGroup}>
                <legend className={styles.formGroupTitle}>合同期限与签署</legend>
                {periodFields}
                {signDateItem}
              </fieldset>
            </div>

            <aside className={styles.formSide} aria-label="合同摘要与归档">
              <section className={styles.sideBlock}>
                <div className={styles.sideHead}>
                  <h3 className={styles.sideTitle}>合同摘要</h3>
                </div>
                <ContractSummary
                  chosenSeq={chosenSeq}
                  preview={preview}
                  previewLoading={previewLoading}
                  startDate={startDate}
                  endDate={endDate}
                  openEnded={openEnded}
                />
              </section>

              {withScan && (
                <section className={styles.sideBlock}>
                  <div className={styles.sideHead}>
                    <h3 className={styles.sideTitle}>归档与签收</h3>
                    <span className={styles.sideTag}>选填</span>
                  </div>
                  <Form.Item label="合同扫描件" className={styles.scanField}>
                    <Upload.Dragger
                      className={styles.scanPicker}
                      accept={ACCEPT}
                      maxCount={1}
                      fileList={fileList}
                      showUploadList={false}
                      beforeUpload={(f) => {
                        if (f.size > MAX_SIZE_MB * 1024 * 1024) {
                          message.error(`文件超过 ${MAX_SIZE_MB}MB，请压缩后再上传`)
                          return Upload.LIST_IGNORE
                        }
                        return false // 不自动上传，点「保存」才随合同一起提交
                      }}
                      onChange={({ fileList: next }) => setFileList(next)}
                    >
                      <span className={styles.scanIcon} aria-hidden="true">
                        <InboxOutlined />
                      </span>
                      <p className={styles.scanTitle}>点击或拖拽上传扫描件</p>
                      <p className={styles.scanHint}>
                        PDF、JPG、PNG、WebP，单份不超过 {MAX_SIZE_MB}MB
                      </p>
                    </Upload.Dragger>
                    {scanFile && (
                      <div className={styles.scanFile}>
                        <FileTextOutlined className={styles.scanFileIcon} aria-hidden="true" />
                        <span className={styles.scanFileName} title={scanFile.name}>{scanFile.name}</span>
                        <span className={styles.scanFileMeta}>{formatSize(scanFile.size)}</span>
                        <button
                          type="button"
                          className={styles.scanRemove}
                          aria-label="移除已选扫描件"
                          onClick={removeScan}
                        >
                          <DeleteOutlined aria-hidden="true" />
                        </button>
                      </div>
                    )}
                  </Form.Item>
                  <Form.Item
                    name="send_receipt"
                    valuePropName="checked"
                    className={styles.receiptItem}
                    extra={scanFile
                      ? '员工点开链接查看合同扫描件并手写签名，确认已收到合同'
                      : '先选择合同扫描件，才可发送签收确认'}
                  >
                    <Checkbox disabled={!scanFile}>保存后发送签收确认</Checkbox>
                  </Form.Item>
                </section>
              )}
            </aside>
          </div>
        ) : (
          <>
            <fieldset className={styles.formGroup}>
              <legend className={styles.formGroupTitle}>合同期限与签署</legend>
              {seqItem}
              {periodFields}
              {signDateItem}
            </fieldset>
            <fieldset className={styles.formGroup}>
              <legend className={styles.formGroupTitle}>补充信息</legend>
              <Form.Item name="position" label="岗位（快照）">
                <Input maxLength={64} />
              </Form.Item>
              <Form.Item name="remark" label="备注">
                <Input.TextArea rows={2} maxLength={500} placeholder="选填" />
              </Form.Item>
            </fieldset>
          </>
        )}
      </Form>
    </Modal>
  )
}
