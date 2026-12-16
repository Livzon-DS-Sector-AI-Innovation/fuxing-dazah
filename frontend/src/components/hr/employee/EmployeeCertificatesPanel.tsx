'use client'

import { useCallback, useEffect, useState } from 'react'
import { App, Alert, Button, DatePicker, Drawer, Empty, Form, Input, Modal, Spin, Switch, Tag, Upload } from 'antd'
import { EyeOutlined, HistoryOutlined, PlusOutlined, UploadOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import {
  CERTIFICATE_CATEGORY_LABELS,
  type CertificateCategory,
  type CertificateCategoryView,
  type CertificateUploadInput,
  type EmployeeCertificatesView,
} from '@/types/hr'
import { parseCertificateFile, uploadEmployeeCertificate } from '@/lib/api/hr'
import {
  deleteEmployeeCertificate,
  downloadCertificateFile,
  fetchEmployeeCertificates,
  previewCertificateFile,
  updateEmployeeCertificate,
} from '@/actions/hr'
import { usePermission } from '@/hooks/usePermission'
import { certificateDaysLeft, certificateExpiryNote } from '@/lib/hr'
import { downloadBase64File, base64ToObjectUrl } from '@/lib/hr/download'
import styles from './employee.module.css'

function fmtSize(size: number): string {
  if (size > 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)}MB`
  return `${Math.max(1, Math.round(size / 1024))}KB`
}

/** 有效期文字的配色：判定与证件资料库同一处（certificateFlow）——已过期标红、30 天内到期标橙，其余不强调 */
function expiryClass(cert: NonNullable<CertificateCategoryView['current']>): string {
  const note = certificateExpiryNote(cert)
  if (!note) return ''
  return note.tone === 'risk' ? styles.certExpired : styles.certExpiring
}

function expiryTag(cert: NonNullable<CertificateCategoryView['current']>): string {
  if (cert.is_permanent) return '长期有效'
  const left = certificateDaysLeft(cert)
  return left === null ? '未登记有效期' : left < 0 ? `已过期 ${-left} 天` : `剩余 ${left} 天`
}

/** 员工证件档案区：六类分组（当前版本 + 历史折叠 + 待补交标注 + 上传/换证） */
export default function EmployeeCertificatesPanel({ employeeId }: { employeeId: string }) {
  const { message: msg, modal } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:certificate:manage')

  const [view, setView] = useState<EmployeeCertificatesView | null>(null)
  const [loading, setLoading] = useState(true)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})

  // 上传/换证
  const [uploadOpen, setUploadOpen] = useState(false)
  const [uploadTarget, setUploadTarget] = useState<CertificateCategoryView | null>(null)
  const [uploading, setUploading] = useState(false)
  const [file, setFile] = useState<File | null>(null)
  const [parsing, setParsing] = useState(false)
  const [parsedInfo, setParsedInfo] = useState<'ok' | 'fail' | null>(null)
  const [form] = Form.useForm()

  // 预览
  const [previewInfo, setPreviewInfo] = useState<{ url: string; type: string; name: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await fetchEmployeeCertificates(employeeId)
      setView(r.data)
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '加载证件失败')
    } finally {
      setLoading(false)
    }
  }, [employeeId, msg])

  useEffect(() => {
    // 加载函数入口处会同步置 loading（存量写法），不在 effect 里触发级联渲染的写法见 useInfoCollections
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load()
  }, [load])

  useEffect(() => () => {
    if (previewInfo) window.URL.revokeObjectURL(previewInfo.url)
  }, [previewInfo])

  const openUpload = (cat: CertificateCategoryView) => {
    setUploadTarget(cat)
    setFile(null)
    setParsedInfo(null)
    form.resetFields()
    form.setFieldsValue({
      certificate_name: cat.current?.certificate_name ?? undefined,
      certificate_no: undefined,
      issue_date: undefined,
      expiry_date: undefined,
      is_permanent: false,
    })
    setUploadOpen(true)
  }

  /** 选文件后自动识别回填（视觉模型，仅预填——以人工核对为准） */
  const handleFilePicked = async (f: File) => {
    setFile(f)
    setParsedInfo(null)
    setParsing(true)
    try {
      const r = await parseCertificateFile(f)
      const d = r.data
      form.setFieldsValue({
        certificate_name: d.certificate_name ?? undefined,
        certificate_no: d.certificate_no ?? undefined,
        issue_date: d.issue_date ? dayjs(d.issue_date) : undefined,
        expiry_date: (!d.is_permanent && d.expiry_date) ? dayjs(d.expiry_date) : undefined,
        is_permanent: d.is_permanent,
      })
      setParsedInfo('ok')
    } catch {
      setParsedInfo('fail')
    } finally {
      setParsing(false)
    }
  }

  const handleUpload = async () => {
    if (!file) { msg.warning('请选择证件扫描件（图片/PDF）'); return }
    // 校验失败走行内红字提示：不接住的话 rejection 沿 Modal onOk 抛出变成 unhandled rejection
    let v: Awaited<ReturnType<typeof form.validateFields>>
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    setUploading(true)
    try {
      const r = await uploadEmployeeCertificate(employeeId, {
        category: uploadTarget!.category,
        certificate_name: v.certificate_name,
        certificate_no: v.certificate_no,
        issue_date: v.issue_date?.format('YYYY-MM-DD'),
        expiry_date: v.is_permanent ? undefined : v.expiry_date?.format('YYYY-MM-DD'),
        is_permanent: !!v.is_permanent,
        remark: v.remark,
      }, file)
      msg.success(r.message || '已归档')
      setUploadOpen(false)
      void load()
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '上传失败')
    } finally {
      setUploading(false)
    }
  }

  const handlePreview = async (certId: string, contentType: string, filename: string) => {
    try {
      const r = await previewCertificateFile(certId)
      const type = contentType === 'application/pdf' ? 'application/pdf'
        : contentType.startsWith('image/') ? contentType : 'application/octet-stream'
      setPreviewInfo({ url: base64ToObjectUrl(r.base64, type), type, name: filename })
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '获取原件失败')
    }
  }

  const handleDownload = async (certId: string, filename: string) => {
    try {
      const r = await downloadCertificateFile(certId)
      downloadBase64File(r.base64, r.filename || filename)
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '下载失败')
    }
  }

  /** 更正登记要素：直接开表单弹窗（此前先弹一层确认再开表单，多一次无意义点击） */
  const openEditModal = (cert: NonNullable<CertificateCategoryView['current']>) => {
    setUploadTarget(null)
    setFile(null)
    form.resetFields()
    // 证号后端返回的是脱敏值，不回填（留空=保持不变）；日期回填真实值，清空即清除
    form.setFieldsValue({
      certificate_name: cert.certificate_name ?? undefined,
      is_permanent: cert.is_permanent,
      issue_date: cert.issue_date ? dayjs(cert.issue_date) : undefined,
      expiry_date: !cert.is_permanent && cert.expiry_date ? dayjs(cert.expiry_date) : undefined,
      remark: cert.remark ?? undefined,
    })
    // 带上类别：上传目标为空时标题要靠它显示「更正哪一类证件」
    setEditTarget({ id: cert.id, category: cert.category })
    setUploadOpen(true)
  }

  // 更正目标（null = 当前是上传/换证模式）
  const [editTarget, setEditTarget] = useState<{ id: string; category: CertificateCategory } | null>(null)

  const handleDelete = (cert: NonNullable<CertificateCategoryView['current']>) => {
    modal.confirm({
      title: `删除「${CERTIFICATE_CATEGORY_LABELS[cert.category]}」v${cert.version_no}？`,
      content: '软删除；若删除的是当前版本，最新历史版本将自动顶替。',
      okText: '删除', okButtonProps: { danger: true },
      onOk: async () => {
        const r = await deleteEmployeeCertificate(cert.id)
        if (!r.ok) {
          msg.error(r.error)
          return
        }
        msg.success('已删除')
        void load()
      },
    })
  }

  if (loading) return <div className="py-8 text-center"><Spin /></div>
  if (!view) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未加载到证件档案" style={{ padding: '24px 0' }} />

  const missingSet = new Set(view.missing.map(m => m.category))

  return (
    <div>
      {/* antd 组件上的 Tailwind 间距类不生效（组件自带的 margin: 0 优先级更高），间距走 style */}
      {view.missing.length > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          title={`待补交 ${view.missing.length} 项：${view.missing.map(m => m.label).join('、')}`}
          description={`应交清单按${view.employee.is_key_position ? '重点岗位' : '一般岗位'}口径计算。`}
        />
      )}
      <div className={styles.certGrid}>
        {view.categories.map(cat => {
          const missing = missingSet.has(cat.category)
          const cur = cat.current
          return (
            <div key={cat.category} className={missing ? `${styles.certCard} ${styles.certCardMissing}` : styles.certCard}>
              <div className={styles.certHead}>
                <span className={styles.certTitle}>{cat.label}</span>
                {cat.required && <Tag className="!mr-0">应交</Tag>}
                {missing && <Tag color="orange" className="!mr-0">待补交</Tag>}
                {canManage && (
                  <div className={styles.certHeadActions}>
                    <Button size="small" icon={cur ? <HistoryOutlined /> : <PlusOutlined />} onClick={() => openUpload(cat)}>
                      {cur ? '换证 / 补交新版本' : '上传'}
                    </Button>
                  </div>
                )}
              </div>
              {cur ? (
                <>
                  <div className={styles.certMeta}>
                    <span className={styles.certName}>{cur.certificate_name || '（未填证件名称）'}</span>
                    <Tag color="blue" className="!mr-0">v{cur.version_no} 当前版</Tag>
                    <span className={expiryClass(cur)}>{expiryTag(cur)}</span>
                  </div>
                  <div className={`${styles.certMeta} mt-1`}>
                    {cur.certificate_no && <span className={styles.certMono}>证号 {cur.certificate_no}</span>}
                    {cur.issue_date && <span>发证 {cur.issue_date}</span>}
                    {cur.expiry_date && <span>有效期至 {cur.expiry_date}</span>}
                    <span className={styles.certMono}>{cur.filename} · {fmtSize(cur.size)}</span>
                  </div>
                  <div className={`${styles.rowActions} mt-2`}>
                    <Button size="small" icon={<EyeOutlined />} onClick={() => handlePreview(cur.id, cur.content_type, cur.filename)}>
                      查看
                    </Button>
                    <Button size="small" onClick={() => handleDownload(cur.id, cur.filename)}>下载</Button>
                    {canManage && <Button size="small" type="text" onClick={() => openEditModal(cur)}>更正要素</Button>}
                    {canManage && <Button size="small" type="text" danger onClick={() => handleDelete(cur)}>删除</Button>}
                  </div>
                  {cat.history.length > 0 && (
                    <div className={styles.certHistory}>
                      <Button size="small" type="link" className="!px-0"
                        onClick={() => setExpanded(p => ({ ...p, [cat.category]: !p[cat.category] }))}>
                        历史版本（{cat.history.length}）{expanded[cat.category] ? '收起' : '展开'}
                      </Button>
                      {expanded[cat.category] && (
                        <div className="space-y-1 pt-1">
                          {cat.history.map(h => (
                            <div key={h.id} className={`${styles.certMeta} rounded bg-[var(--color-surface)] px-2 py-1`}>
                              <span className="min-w-0 flex-1 truncate">
                                v{h.version_no} · {h.certificate_name || h.filename} · {h.issue_date || '未登记发证日期'}
                              </span>
                              <span className={`${styles.rowActions} shrink-0`}>
                                <Button size="small" type="text" onClick={() => handlePreview(h.id, h.content_type, h.filename)}>查看</Button>
                                <Button size="small" type="text" onClick={() => handleDownload(h.id, h.filename)}>下载</Button>
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </>
              ) : (
                <div className={styles.certEmpty}>尚未归档{cat.required ? '，属应交证件' : ''}</div>
              )}
            </div>
          )
        })}
      </div>

      <Modal
        title={editTarget
          ? `更正证件要素 — ${CERTIFICATE_CATEGORY_LABELS[editTarget.category]}`
          : `上传证件 — ${uploadTarget?.label || ''}${uploadTarget?.current ? `（当前 v${uploadTarget.current.version_no}，将升为新版本）` : ''}`}
        open={uploadOpen}
        onOk={async () => {
          if (editTarget) {
            // 校验失败只走行内提示
            type EditValues = {
              certificate_name?: string; certificate_no?: string; remark?: string
              issue_date?: Dayjs; expiry_date?: Dayjs; is_permanent?: boolean
            }
            let v: EditValues
            try { v = await form.validateFields() } catch { return }
            setUploading(true)
            try {
              await updateEmployeeCertificate(editTarget.id, {
                certificate_name: v.certificate_name,
                // 证号留空=保持不变（展示值是脱敏的，不回填）
                certificate_no: v.certificate_no || undefined,
                // 日期清空须显式传 null：undefined 会被序列化丢弃，后端按「不更新」处理
                issue_date: v.issue_date ? v.issue_date.format('YYYY-MM-DD') : null,
                expiry_date: v.is_permanent || !v.expiry_date ? null : v.expiry_date.format('YYYY-MM-DD'),
                is_permanent: !!v.is_permanent,
                remark: v.remark ?? null,
              } as unknown as Partial<CertificateUploadInput>)
              msg.success('已更正')
              setUploadOpen(false)
              void load()
            } catch (e) { msg.error(e instanceof Error ? e.message : '更正失败') }
            finally { setUploading(false) }
          } else {
            await handleUpload()
          }
        }}
        okText={editTarget ? '保存更正' : '上传归档'}
        confirmLoading={uploading}
        onCancel={() => { setUploadOpen(false); setEditTarget(null) }}
      >
        <Form form={form} layout="vertical" style={{ marginTop: 8 }}>
          {!editTarget && (
            <>
              <Form.Item label="证件扫描件" required rules={[{ required: true, message: '' }]}>
                <Upload accept=".jpg,.jpeg,.png,.webp,.bmp,.pdf" maxCount={1} showUploadList
                  beforeUpload={(f) => { void handleFilePicked(f); return false }}>
                  <Button icon={<UploadOutlined />}>选择文件（图片/PDF，≤20MB）</Button>
                </Upload>
              </Form.Item>
              {parsing && (
                <Alert type="info" showIcon style={{ marginBottom: 12 }}
                  title="正在自动识别证件要素…" />
              )}
              {parsedInfo === 'ok' && (
                <Alert type="success" showIcon style={{ marginBottom: 12 }} closable
                  title="已自动识别并回填要素，请核对无误后上传（识别结果仅供参考）" />
              )}
              {parsedInfo === 'fail' && (
                <Alert type="warning" showIcon style={{ marginBottom: 12 }} closable
                  title="自动识别不可用或未识别出内容，请手动填写要素" />
              )}
            </>
          )}
          <div className="grid grid-cols-2 gap-x-3">
            <Form.Item name="certificate_name" label="证件名称">
              <Input placeholder="如：低压电工证" maxLength={128} />
            </Form.Item>
            <Form.Item name="certificate_no" label="证件号码（展示时脱敏）">
              <Input placeholder={editTarget ? '留空保持不变（展示值为脱敏）' : '选填'} maxLength={64} />
            </Form.Item>
            <Form.Item name="issue_date" label="发证日期">
              <DatePicker className="w-full" />
            </Form.Item>
            {/* 「长期有效」变化时要重新求值 disabled：直接读 getFieldValue 不会随表单值变化重渲染 */}
            <Form.Item noStyle shouldUpdate={(prev, cur) => prev.is_permanent !== cur.is_permanent}>
              {({ getFieldValue }) => (
                <Form.Item name="expiry_date" label="有效期至">
                  <DatePicker className="w-full" disabled={!!getFieldValue('is_permanent')} />
                </Form.Item>
              )}
            </Form.Item>
          </div>
          <Form.Item name="is_permanent" label="长期有效" valuePropName="checked">
            <Switch onChange={(checked: boolean) => {
              if (checked) form.setFieldValue('expiry_date', undefined)
            }} />
          </Form.Item>
          <Form.Item name="remark" label="备注">
            <Input.TextArea rows={2} maxLength={512} />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        title={previewInfo?.name || '证件原件'}
        size={620}
        open={!!previewInfo}
        onClose={() => setPreviewInfo(null)}
        extra={previewInfo && (
          <Button size="small" onClick={() => {
            const a = document.createElement('a')
            a.href = previewInfo.url
            a.download = previewInfo.name
            a.click()
          }}>另存为</Button>
        )}
      >
        {previewInfo && (
          previewInfo.type === 'application/pdf' ? (
            // 抽屉内容区不是定高容器，h-full 会塌成 iframe 默认的 150px；按视口高度撑满
            <iframe src={previewInfo.url} title="证件预览" className="w-full border-0"
              style={{ height: 'calc(100vh - 110px)' }} />
          ) : previewInfo.type.startsWith('image/') ? (
            <img src={previewInfo.url} alt={previewInfo.name} className="w-full" />
          ) : (
            <Empty description="该文件类型不支持在线预览，请下载后查看" />
          )
        )}
      </Drawer>
    </div>
  )
}
