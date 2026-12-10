'use client'

// 证件详情抽屉：一个员工的「证件夹」。上面六类证件一格一类（已归档的写第几版、没归档的空着、应交未交的标出来），
// 点一格在下面看这一类的登记信息，查看原件、更正、删除，以及历史版本。
// 原件不自动取回：要点「查看原件」才加载，每次查看都记调阅记录。
// 台账点行、缺件清单点人、调阅记录点人都开到这里。

import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { App, Button, Drawer, Empty, Spin, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useRouter } from 'next/navigation'
import { DeleteOutlined, EditOutlined, EyeOutlined } from '@ant-design/icons'
import { deleteEmployeeCertificate, fetchEmployeeCertificates } from '@/actions/hr'
import {
  certificateExpiryNote,
  certificateExpiryText,
  formatDateTime,
  formatSize,
} from '@/lib/hr'
import {
  CERTIFICATE_CATEGORY_LABELS,
  type CertificateCategory,
  type CertificateCategoryView,
  type EmployeeCertificate,
  type EmployeeCertificatesView,
} from '@/types/hr'
import EmployeeAvatar from '../employee/EmployeeAvatar'
import CertificateEditModal from './CertificateEditModal'
import CertificatePreviewDrawer, { type CertificatePreviewTarget } from './CertificatePreviewDrawer'
import { useDrawerTarget } from './useDrawerTarget'
import { ToneTag } from '../labor-contract/ContractCells'
import { confirmAsync } from '../labor-contract/confirm'
import styles from './certificates.module.css'

/** 打开哪位员工的证件夹；certificateId 是从哪一件证件点进来的（没有就落在第一类已归档的证件上） */
export interface CertificateDetailTarget {
  employeeId: string
  certificateId?: string | null
}

interface Props {
  /** 最后一次打开的证件夹：关闭后不清空（关闭动画期间还要显示它）；从没打开过是 null */
  target: CertificateDetailTarget | null
  /** 抽屉是否开着 */
  open: boolean
  /** 第几次打开（见 useDrawerTarget）：抽屉里点过的类别只属于那一次打开 */
  seq: number
  /** 有「管理证件」权限：可更正 / 删除 */
  canManage: boolean
  onClose: () => void
  /** 证件被更正 / 删除之后（台账要重拉） */
  onChanged: () => void
  /** 删掉了证件之后（缺件清单可能变） */
  onRemoved: () => void
  /** 这次查看原件记了调阅记录（调阅记录页签据此刷新） */
  onAccessed: () => void
}

const categoryLabel = (category: CertificateCategory) =>
  CERTIFICATE_CATEGORY_LABELS[category] || category

/** 证件夹里的一格：一类证件的当前状态 */
function Slot({ category, active, onSelect }: {
  category: CertificateCategoryView
  active: boolean
  onSelect: () => void
}) {
  const current = category.current
  const note = current ? certificateExpiryNote(current) : null
  return (
    <button
      type="button"
      className={current ? styles.slot : `${styles.slot} ${styles.slotEmpty}`}
      aria-pressed={active}
      onClick={onSelect}
    >
      <span className={styles.slotLabel}>{category.label}</span>
      <span className={styles.slotState}>
        {current ? (
          <>
            <span className={styles.cellCode}>第 {current.version_no} 版</span>
            {note && <ToneTag tone={note.tone}>{note.text}</ToneTag>}
          </>
        ) : (
          <>
            <span className={styles.cellCode}>未归档</span>
            {category.required && <ToneTag tone="warning">待补交</ToneTag>}
          </>
        )}
      </span>
      {category.history.length > 0 && (
        <span className={styles.slotFoot}>另有 {category.history.length} 个历史版本</span>
      )}
    </button>
  )
}

export default function CertificateDetailDrawer({
  target, open, seq, canManage, onClose, onChanged, onRemoved, onAccessed,
}: Props) {
  const { message, modal } = App.useApp()
  const router = useRouter()
  const [view, setView] = useState<EmployeeCertificatesView | null>(null)
  // 在抽屉里点过的类别 / 版本，记着是第几次打开时点的；没点过时落在打开时指定的那份证件上
  const [picked, setPicked] = useState<{
    seq: number
    category: CertificateCategory | null
    id: string | null
  } | null>(null)
  const [editTarget, setEditTarget] = useState<EmployeeCertificate | null>(null)
  // 原件预览从证件夹上再打开一层
  const preview = useDrawerTarget<CertificatePreviewTarget>()

  const employeeId = target?.employeeId ?? null

  // 每次打开 / 换人时加载：setState 全部在 await 之后，不在 effect 里同步触发级联渲染。
  // 关闭时不加载（target 保留着上一位，要靠 open 区分）
  useEffect(() => {
    if (!open || !employeeId) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchEmployeeCertificates(employeeId)
        if (!cancelled) setView(r.data)
      } catch (e) {
        if (cancelled) return
        message.error(e instanceof Error ? e.message : '加载证件详情失败')
        onClose()
      }
    })()
    return () => { cancelled = true }
    // message / onClose 刻意不进依赖：它们的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, employeeId])

  // 更正 / 删除之后的事件驱动刷新
  const load = useCallback(async (id: string) => {
    try {
      const r = await fetchEmployeeCertificates(id)
      setView(r.data)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '加载证件详情失败')
    }
  }, [message])

  // 只展示当前这位员工：换成别人时，旧数据不顶替
  const current = view && view.employee.id === employeeId ? view : null
  const categories = current?.categories ?? []
  const certificateId = target?.certificateId ?? null
  // 只认这一次打开期间点过的：上一次打开时点过的类别不带到下一次
  const pickedNow = picked && picked.seq === seq ? picked : null

  // 选中的类别：点过的优先；否则是打开时指定的那份证件所在类别；再否则第一类已归档的，然后第一类应交的
  const category =
    categories.find((c) => c.category === pickedNow?.category)
    ?? categories.find((c) => c.current?.id === certificateId || c.history.some((h) => h.id === certificateId))
    ?? categories.find((c) => c.current)
    ?? categories.find((c) => c.required)
    ?? categories[0]
    ?? null

  // 选中的版本：点过的优先；否则打开时指定的那份；再否则这类证件的当前版本
  const versions = category
    ? [...(category.current ? [category.current] : []), ...category.history]
    : []
  const selected =
    versions.find((v) => v.id === pickedNow?.id)
    ?? versions.find((v) => v.id === certificateId)
    ?? category?.current
    ?? null

  const pick = (next: { category: CertificateCategory; id: string | null }) => setPicked({ seq, ...next })

  const titleNode = current ? (
    <div className={styles.drawerTitle}>
      <EmployeeAvatar name={current.employee.name} size={40} />
      <div className={styles.drawerTitleText}>
        <span className={styles.drawerName}>{current.employee.name}</span>
        <span className={styles.drawerMeta}>
          工号 {current.employee.employee_number}，{current.employee.department}
          {current.employee.position ? ` / ${current.employee.position}` : ''}
        </span>
      </div>
    </div>
  ) : '证件详情'

  const expiryNote = selected ? certificateExpiryNote(selected) : null

  const facts: { key: string; label: string; value: ReactNode; wide?: boolean }[] = selected ? [
    { key: 'name', label: '证件名称', value: selected.certificate_name || '—' },
    {
      key: 'no',
      label: '证件号码',
      value: selected.certificate_no
        ? <span className={styles.cellMono}>{selected.certificate_no}</span>
        : '—',
    },
    { key: 'issue', label: '发证日期', value: selected.issue_date || '—' },
    {
      key: 'expiry',
      label: '有效期至',
      value: (
        <span className={styles.cellLine}>
          <span className={styles.cellNum}>{certificateExpiryText(selected)}</span>
          {expiryNote && <ToneTag tone={expiryNote.tone}>{expiryNote.text}</ToneTag>}
        </span>
      ),
    },
    { key: 'archived', label: '归档时间', value: formatDateTime(selected.created_at) },
    {
      key: 'file',
      label: '文件',
      value: <span title={selected.filename}>{selected.filename} · {formatSize(selected.size)}</span>,
    },
    ...(selected.remark
      ? [{ key: 'remark', label: '备注', value: selected.remark, wide: true }]
      : []),
  ] : []

  const openPreview = (cert: EmployeeCertificate) => preview.openWith({
    id: cert.id,
    filename: cert.filename,
    contentType: cert.content_type,
    title: current
      ? `${current.employee.name} · ${categoryLabel(cert.category)}（第 ${cert.version_no} 版）`
      : undefined,
  })

  const historyColumns: ColumnsType<EmployeeCertificate> = [
    {
      title: '版本',
      width: 88,
      render: (_, r) => <span className={styles.cellMain}>第 {r.version_no} 版</span>,
    },
    {
      title: '有效期至',
      width: 220,
      render: (_, r) => {
        const note = certificateExpiryNote(r)
        return (
          <span className={styles.cellLine}>
            <span className={styles.cellNum}>{certificateExpiryText(r)}</span>
            {note && <ToneTag tone={note.tone}>{note.text}</ToneTag>}
          </span>
        )
      },
    },
    { title: '归档时间', width: 130, render: (_, r) => formatDateTime(r.created_at) },
    {
      title: '操作',
      width: 104,
      render: (_, r) => (
        <Button type="link" size="small" className={styles.rowAction} onClick={() => openPreview(r)}>
          查看原件
        </Button>
      ),
    },
  ]

  /** 删除录错的证件：扫描件和登记信息一起软删；删的是当前版本时，上一版自动顶替 */
  function handleDelete(cert: EmployeeCertificate) {
    const name = current?.employee.name ?? ''
    // 删当前版本后有没有上一版可顶替，话要分开说：只有一版时说「上一版会顶替」会误导人
    const previous = category?.history[0]
    confirmAsync(modal, {
      title: `删除${name}的${categoryLabel(cert.category)}（第 ${cert.version_no} 版）？`,
      content: !cert.is_current
        ? '这个历史版本的扫描件和登记信息会一起删除，调阅记录里会留下这次删除。'
        : previous
          ? `删的是当前版本：扫描件和登记信息会一起删除，第 ${previous.version_no} 版自动顶替为当前版本。调阅记录里会留下这次删除。`
          : `这是这类证件仅有的一版：扫描件和登记信息会一起删除，删后${categoryLabel(cert.category)}就没有归档了。调阅记录里会留下这次删除。`,
      okText: '删除',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await deleteEmployeeCertificate(cert.id)
          message.success('已删除')
          if (employeeId) await load(employeeId)
          onChanged()
          onRemoved()
        } catch (e) {
          message.error(e instanceof Error ? e.message : '删除失败')
        }
      },
    })
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      size={760}
      title={titleNode}
      destroyOnHidden
    >
      <Spin spinning={open && !current}>
        {current && (
          <div className={styles.drawerBody}>
            <section className={styles.section}>
              <div className={styles.sectionHead}>
                <h2 className={styles.sectionTitle}>证件</h2>
                <span className={styles.sectionMeta}>
                  共 {current.categories.filter((c) => c.current).length} 类已归档
                  {current.missing.length > 0 ? `，${current.missing.length} 类应交未交` : ''}
                </span>
              </div>
              <div className={styles.wallet}>
                {categories.map((c) => (
                  <Slot
                    key={c.category}
                    category={c}
                    active={c.category === category?.category}
                    onSelect={() => pick({ category: c.category, id: null })}
                  />
                ))}
              </div>
            </section>

            {selected ? (
              <section className={styles.section}>
                <div className={styles.sectionHead}>
                  <h2 className={styles.sectionTitle}>
                    {categoryLabel(selected.category)}
                    <span className={styles.sectionTitleMeta}>
                      第 {selected.version_no} 版 · {selected.is_current ? '当前版本' : '历史版本'}
                    </span>
                  </h2>
                  <div className={styles.sectionActions}>
                    <Button icon={<EyeOutlined />} onClick={() => openPreview(selected)}>
                      查看原件
                    </Button>
                    {canManage && (
                      <>
                        <Button icon={<EditOutlined />} onClick={() => setEditTarget(selected)}>更正</Button>
                        <Button danger icon={<DeleteOutlined />} onClick={() => void handleDelete(selected)}>
                          删除
                        </Button>
                      </>
                    )}
                  </div>
                </div>
                <dl className={styles.facts}>
                  {facts.map((f) => (
                    <div
                      key={f.key}
                      className={[styles.fact, f.wide ? styles.factWide : ''].filter(Boolean).join(' ')}
                    >
                      <dt className={styles.factLabel}>{f.label}</dt>
                      <dd className={styles.factValue}>{f.value}</dd>
                    </div>
                  ))}
                </dl>
              </section>
            ) : category ? (
              <section className={styles.section}>
                <div className={styles.sectionHead}>
                  <h2 className={styles.sectionTitle}>{category.label}</h2>
                </div>
                <div className={styles.emptySlot}>
                  <p style={{ margin: 0 }}>还没有归档{category.label}。</p>
                  {category.required && (
                    <p style={{ margin: '4px 0 0' }}>
                      按应交配置，这是{current.employee.is_key_position ? '重点岗位员工' : '每位员工'}要交的证件。
                    </p>
                  )}
                  {canManage && (
                    <div className={styles.emptySlotAction}>
                      {/* 员工档案页默认就停在「证件档案」页签，上传 / 换证（带自动识别）在那里 */}
                      <Button type="primary" onClick={() => router.push(`/hr/profile/${current.employee.id}`)}>
                        去员工档案上传
                      </Button>
                    </div>
                  )}
                </div>
              </section>
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这位员工还没有证件记录" />
            )}

            {category && category.history.length > 0 && (
              <section className={styles.section}>
                <div className={styles.sectionHead}>
                  <h2 className={styles.sectionTitle}>历史版本</h2>
                  <span className={styles.sectionMeta}>
                    换证后旧版本留在这里；点一行看它的登记信息
                  </span>
                </div>
                <Table<EmployeeCertificate>
                  className={styles.historyTable}
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={category.history}
                  rowClassName={(r) => (r.id === selected?.id ? 'ant-table-row-current' : 'cursor-pointer')}
                  onRow={(r) => ({ onClick: () => pick({ category: r.category, id: r.id }) })}
                  columns={historyColumns}
                />
              </section>
            )}
          </div>
        )}
      </Spin>

      <CertificatePreviewDrawer
        target={preview.target}
        open={preview.open}
        onClose={preview.close}
        onAccessed={onAccessed}
      />

      {editTarget && (
        <CertificateEditModal
          key={editTarget.id}
          certificate={editTarget}
          employeeName={current?.employee.name}
          onClose={() => setEditTarget(null)}
          onSaved={() => {
            setEditTarget(null)
            if (employeeId) void load(employeeId)
            onChanged()
          }}
        />
      )}
    </Drawer>
  )
}
