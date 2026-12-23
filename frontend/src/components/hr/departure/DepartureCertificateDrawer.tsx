'use client'

// 补开离职证明抽屉：按台账预填的核对表单 → 生成证明 PDF 并创建签署链接；
// 之后在这里看签署情况：复制链接、经飞书发给员工、员工有没有点开、签名图和历次记录。
// 状态由后端按签字记录现算，打开抽屉和点「刷新」时向签字服务刷新（签字服务没有回调），前端不轮询。
// 证明带完整身份证号：填表、预览、生成、拿链接、看签名图和看证明都要「敏感信息」权限
// （后端 can_view_detail）；经飞书发送只发链接、不接触证明内容，有离职管理权限就能发。

import { useCallback, useEffect, useRef, useState } from 'react'
import { App, Button, DatePicker, Drawer, Form, Image, Input, Spin, Steps, Table } from 'antd'
import type { InputRef } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { CopyOutlined, EyeOutlined, ReloadOutlined, SendOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import {
  fetchDepartureCertificate,
  fetchDepartureCertificatePdf,
  fetchDepartureCertificateSignature,
  initiateDepartureCertificate,
  previewDepartureCertificatePdf,
  sendDepartureCertificateLink,
} from '@/lib/api/hr'
import { copyText, formatDateTime } from '@/lib/hr'
import type {
  DepartureCertificateDetail,
  DepartureCertificateFields,
  DepartureCertificateRecord,
  DepartureCertificateState,
  DepartureLedgerRow,
} from '@/types/hr'
import { ToneTag } from '@/components/hr/labor-contract/ContractCells'
import { confirmAsync } from '@/components/hr/labor-contract/confirm'
import shared from '@/components/hr/labor-contract/laborContract.module.css'
import { CERT_STATUS_TONE, DEVICE_CHECK, RECORD_TONE, signChannelLabel, signSteps } from './certificateMeta'
import styles from './departure.module.css'

/** 进度条上的时间只到分：写成「月-日 时:分」，三步并排放得下 */
const fmtShort = (iso: string | null) => (iso ? dayjs(iso).format('MM-DD HH:mm') : '—');

/** 核对表单的值：日期用 dayjs，提交时转成 YYYY-MM-DD */
interface FormValues {
  name: string
  id_number: string
  department: string
  position: string
  leave_reason: string
  entry_date?: Dayjs
  leave_date?: Dayjs
  issued_date?: Dayjs
}

/** 校验通过后的表单值：日期都已填上 */
type CompleteFormValues = FormValues & { entry_date: Dayjs; leave_date: Dayjs; issued_date: Dayjs }

const REQUIRED_TEXT = (message: string) => [{ required: true, whitespace: true, message }]
const REQUIRED_DATE = (message: string) => [{ required: true, message }]

function toInitial(fields: DepartureCertificateFields): FormValues {
  return {
    name: fields.name,
    id_number: fields.id_number ?? '',
    department: fields.department,
    position: fields.position,
    leave_reason: fields.leave_reason,
    // 台账里没有的日期留空，由 HR 补（证明是正式文件，不带空位生成）
    entry_date: fields.entry_date ? dayjs(fields.entry_date) : undefined,
    leave_date: fields.leave_date ? dayjs(fields.leave_date) : undefined,
    issued_date: dayjs(fields.issued_date),
  }
}

function toFields(values: CompleteFormValues): DepartureCertificateFields {
  return {
    name: values.name.trim(),
    id_number: values.id_number.trim(),
    department: values.department.trim(),
    position: values.position.trim(),
    leave_reason: values.leave_reason.trim(),
    entry_date: values.entry_date.format('YYYY-MM-DD'),
    leave_date: values.leave_date.format('YYYY-MM-DD'),
    issued_date: values.issued_date.format('YYYY-MM-DD'),
  }
}

/** 新标签页里看 PDF：先同步开窗再取文件——await 之后的 window.open 不算用户手势，会被浏览器拦截。
 *  取回后让这个空白页跳到 blob 地址，交给浏览器自带的阅读器显示。 */
async function openPdfInNewTab(fetchPdf: () => Promise<Blob>, errorMessage: string): Promise<void> {
  const win = window.open('', '_blank')
  if (!win) throw new Error('浏览器拦截了新窗口，请允许本站弹出窗口后重试')
  win.document.title = '离职证明'
  win.document.body.textContent = '正在加载证明…'
  try {
    // 这个地址归新标签页用，抽屉关了它也得在：不主动释放，随页面卸载回收
    const url = URL.createObjectURL(await fetchPdf())
    win.location.href = url
  } catch (e) {
    win.close()
    throw e instanceof Error ? e : new Error(errorMessage)
  }
}

interface Props {
  open: boolean
  /** 要补开证明的台账行；关着的时候可以为空 */
  row: DepartureLedgerRow | null
  /** 有「管理离职」权限：能生成证明、经飞书发送 */
  canManage: boolean
  onClose: () => void
  /** 签署情况变了（发起 / 发送 / 刷新后发现与台账不一致）：台账重拉 */
  onChanged: () => void
}

export default function DepartureCertificateDrawer({ open, row, canManage, onClose, onChanged }: Props) {
  return (
    <Drawer
      open={open}
      onClose={onClose}
      size={600}
      destroyOnHidden
      // 正文内边距交给 styles.drawerInner：吸底的操作条要通栏到边，不能靠负边距往外撑
      styles={{ body: { display: 'flex', flexDirection: 'column', padding: 0 } }}
      title={row && (
        <div className={shared.drawerTitle}>
          <div className={shared.drawerTitleText}>
            <span className={shared.drawerMeta}>补开离职证明</span>
            <span className={shared.drawerName}>{row.name}</span>
            <span className={shared.drawerMeta}>
              工号 {row.employee_number || '—'}，{row.department}{row.position ? ` / ${row.position}` : ''}
            </span>
          </div>
        </div>
      )}
    >
      {open && row && (
        <CertificateBody key={row.id} row={row} canManage={canManage} onChanged={onChanged} />
      )}
    </Drawer>
  )
}

function CertificateBody({ row, canManage, onChanged }: {
  row: DepartureLedgerRow
  canManage: boolean
  onChanged: () => void
}) {
  const { message, modal } = App.useApp()
  const [detail, setDetail] = useState<DepartureCertificateDetail | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [busy, setBusy] = useState<'send' | 'pdf' | null>(null)
  const linkRef = useRef<InputRef>(null)
  // 打开抽屉时这一行在台账上的状态：取回来的和它不一样，就让台账重拉
  const knownStatus = useRef(row.cert_status)
  // onChanged 每次父级渲染都是新函数：存进 ref，不进取数函数的依赖（否则台账每重拉一次这里就跟着重取）
  const onChangedRef = useRef(onChanged)

  useEffect(() => {
    onChangedRef.current = onChanged
  }, [onChanged])

  /** 取回的详情落到界面；签署情况和台账上不一样时让台账重拉 */
  const apply = useCallback((data: DepartureCertificateDetail) => {
    setDetail(data)
    setLoadError(null)
    if (data.sign_state.status !== knownStatus.current) {
      knownStatus.current = data.sign_state.status
      onChangedRef.current()
    }
  }, [])

  // 打开抽屉：取核对表单预填值和签署情况（后端顺手向签字服务刷新）。setState 全在 await 之后
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchDepartureCertificate(row.id)
        if (!cancelled) apply(r.data)
      } catch (e) {
        if (!cancelled) setLoadError(e instanceof Error ? e.message : '加载证明信息失败')
      }
    })()
    return () => { cancelled = true }
  }, [row.id, apply])

  /** 手动刷新（员工刚签完、人还停在抽屉里时用）：按钮转一下圈，表示正在重新取 */
  const refresh = async () => {
    setRefreshing(true)
    try {
      apply((await fetchDepartureCertificate(row.id)).data)
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : '加载证明信息失败')
    } finally {
      setRefreshing(false)
    }
  }

  const state = detail?.sign_state ?? null
  const current = state?.current ?? null
  // 未开具 / 已过期 / 已撤销才能生成；待签署、已签收时后端不让重复发起
  const editable = Boolean(state?.can_initiate)
  const canEdit = Boolean(detail && canManage && detail.can_view_detail && editable)
  const device = current?.device_check ? DEVICE_CHECK[current.device_check] : undefined

  const applyState = (next: DepartureCertificateState) => {
    setDetail((prev) => (prev ? { ...prev, sign_state: next } : prev))
    knownStatus.current = next.status
    onChangedRef.current()
  }

  const handleCopy = async () => {
    if (!current?.sign_url) return
    if (await copyText(current.sign_url)) {
      message.success('签署链接已复制')
    } else {
      linkRef.current?.input?.select()
      message.error('复制失败，请手动选中链接复制')
    }
  }

  /** 经飞书发给员工：会真的发卡片，先确认 */
  const handleSend = () => {
    if (!current) return
    confirmAsync(modal, {
      title: `给 ${row.name} 发送签署链接？`,
      content: '将给员工本人发飞书卡片，员工点开链接查看证明并签名确认。',
      okText: '发送',
      onOk: async () => {
        setBusy('send')
        try {
          const r = await sendDepartureCertificateLink(row.id, current.token)
          applyState(r.data)
          message.success(r.message || '已通过飞书发送给员工')
        } catch (e) {
          // 多半是员工离职后飞书账号已注销：后端文案里带了出路（复制链接），停留久一点并把链接选中
          message.error(e instanceof Error ? e.message : '发送签署链接失败', 8)
          linkRef.current?.input?.select()
        } finally {
          setBusy(null)
        }
      },
    })
  }

  const handleViewPdf = async () => {
    if (!current) return
    setBusy('pdf')
    try {
      await openPdfInNewTab(
        () => fetchDepartureCertificatePdf(row.id, current.token), '加载证明文件失败',
      )
    } catch (e) {
      message.error(e instanceof Error ? e.message : '加载证明文件失败')
    } finally {
      setBusy(null)
    }
  }

  if (!detail) {
    return loadError ? (
      <div className={styles.drawerInner}>
        <p className={`${shared.archiveHint} m-0`}>证明信息加载失败：{loadError}</p>
        <div><Button onClick={() => void refresh()}>重试</Button></div>
      </div>
    ) : (
      <div className="py-16 text-center"><Spin /></div>
    )
  }

  return (
    <div className={styles.drawerInner}>
      <section className={shared.section} aria-label="签署情况">
        <div className={shared.sectionHead}>
          <h3 className={`${shared.sectionTitle} m-0`}>签署情况</h3>
          {state && <ToneTag tone={CERT_STATUS_TONE[state.status]}>{state.status_label}</ToneTag>}
          <div className={shared.sectionActions}>
            {current?.has_pdf && detail.can_view_detail && state?.status !== 'expired' && (
              <Button size="small" icon={<EyeOutlined />} loading={busy === 'pdf'} onClick={() => void handleViewPdf()}>
                查看证明
              </Button>
            )}
            {state?.status !== 'none' && (
              <Button
                type="text"
                size="small"
                icon={<ReloadOutlined />}
                loading={refreshing}
                onClick={() => void refresh()}
              >
                刷新
              </Button>
            )}
          </div>
        </div>

        {loadError && <p className={shared.archiveHint}>刷新失败：{loadError}</p>}

        {state?.status === 'none' && (
          <p className={shared.archiveHint}>
            还没有开过证明。{canEdit && '核对下面的信息后点「生成并创建签署链接」：员工点开链接查看证明，签名确认已收到。'}
          </p>
        )}

        {/* 签署进度：生成 → 员工打开 → 签收，停在哪一步一眼看得见；时间都在进度条上，下面不再重复 */}
        {current && state?.status !== 'none' && (
          <div className={styles.progress}>
            <Steps
              size="small"
              titlePlacement="vertical"
              items={signSteps(current, fmtShort)}
            />
          </div>
        )}

        {state?.status === 'pending' && current && (
          <>
            <div className={styles.linkRow}>
              {current.sign_url && (
                <>
                  <Input
                    readOnly
                    value={current.sign_url}
                    ref={linkRef}
                    aria-label="签署链接"
                    style={{ flex: '1 1 auto', minWidth: 0 }}
                  />
                  <Button icon={<CopyOutlined />} onClick={() => void handleCopy()}>复制链接</Button>
                </>
              )}
              {canManage && (
                <Button
                  type={current.sign_url ? 'default' : 'primary'}
                  icon={<SendOutlined />}
                  loading={busy === 'send'}
                  onClick={handleSend}
                >
                  飞书发送给员工
                </Button>
              )}
            </div>
            {/* 拿得到链接的人才需要「复制走」这句：没有敏感信息权限的人看不到链接 */}
            {current.sign_url && (
              <p className={shared.archiveHint}>
                员工离职后飞书账号可能已注销、收不到卡片：这时复制链接，通过其他渠道发给员工。
              </p>
            )}
          </>
        )}

        {state?.status === 'signed' && (
          current ? (
            <>
              {device && (
                <p className={shared.archiveHint}>
                  签署时的设备校验：<ToneTag tone={device.tone}>{device.label}</ToneTag>
                </p>
              )}
              {current.has_signature && detail.can_view_detail && (
                <>
                  <span className={shared.factLabel}>员工签名</span>
                  <SignatureImage recordId={row.id} token={current.token} />
                </>
              )}
            </>
          ) : (
            // 签收登记在台账行上、签字服务里没有对应记录（停用线上签字前登记的存量）：按台账行上的信息显示
            <dl className={shared.facts}>
              <LegacyFact label="签收时间" value={formatDateTime(row.cert_signed_at)} />
              <LegacyFact label="签收人" value={row.cert_sign_name || '—'} />
              <LegacyFact
                label="签收方式"
                value={signChannelLabel(row.cert_sign_channel)
                  || (row.has_sign_image ? '当面手写签名' : '纸质签收登记')}
              />
            </dl>
          )
        )}

        {state?.status === 'expired' && current && (
          <p className={shared.archiveHint}>
            链接过期时员工还没有签署。{canEdit && '核对下面的信息后可以重新生成，会创建新的签署链接。'}
          </p>
        )}

        {state?.status === 'revoked' && current && (
          <p className={shared.archiveHint}>
            签署链接已被发起人撤销，员工还没有签署。{canEdit && '核对下面的信息后可以重新生成，会创建新的签署链接。'}
          </p>
        )}
      </section>

      {editable && canEdit && (
        <CertificateForm recordId={row.id} initial={detail.fields} onGenerated={applyState} />
      )}
      {editable && canManage && !detail.can_view_detail && (
        <p className={shared.archiveHint}>离职证明带完整身份证号，需要「敏感信息」权限才能核对信息和生成。</p>
      )}

      {state && state.history.length > 1 && (
        <section className={shared.section} aria-label="历次记录">
          <div className={shared.sectionHead}>
            <h3 className={`${shared.sectionTitle} m-0`}>历次记录</h3>
            <span className={shared.sectionMeta}>共 {state.history.length} 次</span>
          </div>
          <HistoryTable records={state.history} />
        </section>
      )}
    </div>
  )
}

/** 核对表单：按台账预填，生成前可以改。只在能生成的时候挂载（未开具 / 已过期 / 已撤销），
 *  所以 initialValues 就够用——抽屉里点「刷新」不会冲掉已经改过的内容 */
function CertificateForm({ recordId, initial, onGenerated }: {
  recordId: string
  initial: DepartureCertificateFields
  onGenerated: (next: DepartureCertificateState) => void
}) {
  const { message, modal } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  const [busy, setBusy] = useState<'preview' | 'generate' | null>(null)

  /** 取表单值；有没填的就把焦点交给第一个出错的字段，错误提示由表单自己显示 */
  const readValues = async (): Promise<CompleteFormValues | null> => {
    try {
      // 必填规则都过了，日期才会有值
      return (await form.validateFields()) as CompleteFormValues
    } catch (e) {
      const first = (e as { errorFields?: { name: (string | number)[] }[] }).errorFields?.[0]
      if (first) form.scrollToField(first.name, { focus: true, scrollMode: 'if-needed' })
      return null
    }
  }

  const handlePreview = async () => {
    const values = await readValues()
    if (!values) return
    setBusy('preview')
    try {
      await openPdfInNewTab(
        () => previewDepartureCertificatePdf(recordId, toFields(values)), '生成证明预览失败',
      )
    } catch (e) {
      message.error(e instanceof Error ? e.message : '生成证明预览失败')
    } finally {
      setBusy(null)
    }
  }

  /** 生成并创建签署链接：员工签署前同一人不能再生成，所以先让 HR 确认一眼 */
  const handleGenerate = async () => {
    const values = await readValues()
    if (!values) return
    confirmAsync(modal, {
      title: '生成证明并创建签署链接？',
      content: '将按上面核对的信息生成《解除劳动关系证明》，并创建一个 7 天内有效的签署链接。员工签署、链接过期或被撤销前，同一人不能重复生成。',
      okText: '生成',
      onOk: async () => {
        setBusy('generate')
        try {
          const r = await initiateDepartureCertificate(recordId, toFields(values))
          onGenerated(r.data)
          message.success(r.message || '证明已生成，签署链接已创建')
        } catch (e) {
          message.error(e instanceof Error ? e.message : '创建签署链接失败')
        } finally {
          setBusy(null)
        }
      },
    })
  }

  return (
    <section className={`${shared.section} ${styles.formSection}`} aria-label="证明内容">
      <div className={shared.sectionHead}>
        <h3 className={`${shared.sectionTitle} m-0`}>证明内容</h3>
        <span className={shared.sectionMeta}>已按台账预填，生成前请核对，可直接修改</span>
      </div>
      <Form<FormValues> form={form} layout="vertical" initialValues={toInitial(initial)} className={styles.certForm}>
        <div className={styles.formGrid}>
          <Form.Item name="name" label="姓名" rules={REQUIRED_TEXT('请填写姓名')}>
            <Input maxLength={64} autoComplete="off" />
          </Form.Item>
          <Form.Item name="id_number" label="身份证号" rules={REQUIRED_TEXT('请填写身份证号')}>
            <Input maxLength={32} autoComplete="off" />
          </Form.Item>
          <Form.Item name="entry_date" label="入职日期" rules={REQUIRED_DATE('请选择入职日期')}>
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="leave_date" label="离职日期" rules={REQUIRED_DATE('请选择离职日期')}>
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="department" label="部门" rules={REQUIRED_TEXT('请填写部门')}>
            <Input maxLength={64} autoComplete="off" />
          </Form.Item>
          <Form.Item name="position" label="岗位" rules={REQUIRED_TEXT('请填写岗位')}>
            <Input maxLength={64} autoComplete="off" />
          </Form.Item>
          <Form.Item
            name="leave_reason"
            label="离职原因"
            extra="「现因……」后面的内容，如：个人原因"
            rules={REQUIRED_TEXT('请填写离职原因')}
          >
            <Input maxLength={64} autoComplete="off" />
          </Form.Item>
          <Form.Item name="issued_date" label="开具日期" rules={REQUIRED_DATE('请选择开具日期')}>
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
        </div>
        <div className={styles.actionsBar}>
          <Button icon={<EyeOutlined />} loading={busy === 'preview'} onClick={() => void handlePreview()}>
            预览 PDF
          </Button>
          <Button type="primary" loading={busy === 'generate'} onClick={() => void handleGenerate()}>
            生成并创建签署链接
          </Button>
        </div>
      </Form>
    </section>
  )
}

/** 台账行上的签收信息（签字服务里没有对应记录时用）：与事实清单同款，标签在上、值在下 */
function LegacyFact({ label, value }: { label: string; value: string }) {
  return (
    <div className={shared.fact}>
      <dt className={shared.factLabel}>{label}</dt>
      <dd className={`${shared.factValue} m-0`}>{value}</dd>
    </div>
  )
}

/** 员工的签名图：透明背景 PNG，按「这条台账行 + token」取回；点开可放大 */
function SignatureImage({ recordId, token }: { recordId: string; token: string }) {
  const [url, setUrl] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    let objectUrl: string | null = null
    ;(async () => {
      try {
        const blob = await fetchDepartureCertificateSignature(recordId, token)
        objectUrl = URL.createObjectURL(blob)
        if (!cancelled) setUrl(objectUrl)
      } catch {
        // 签名图取不到就留空：签收状态不受影响
      }
      if (cancelled && objectUrl) URL.revokeObjectURL(objectUrl)
    })()
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [recordId, token])

  if (!url) return null
  return (
    <div className={`${shared.scanFrame} ${styles.signature}`}>
      <Image src={url} alt="员工签收签名" width={320} />
    </div>
  )
}

/** 发起过多次的话，历次记录都列出来 */
function HistoryTable({ records }: { records: DepartureCertificateRecord[] }) {
  const columns: ColumnsType<DepartureCertificateRecord> = [
    {
      title: '创建时间', width: 160,
      render: (_, r) => <span className={shared.cellNum}>{formatDateTime(r.created_at)}</span>,
    },
    {
      title: '状态', width: 100,
      render: (_, r) => <ToneTag tone={RECORD_TONE[r.status]}>{r.status_label}</ToneTag>,
    },
    {
      title: '签署时间', width: 160,
      render: (_, r) => (r.signed_at
        ? <span className={shared.cellNum}>{formatDateTime(r.signed_at)}</span>
        : <span className={shared.cellMuted}>—</span>),
    },
  ]
  return (
    <Table<DepartureCertificateRecord>
      rowKey="token"
      size="small"
      pagination={false}
      columns={columns}
      dataSource={records}
    />
  )
}
