'use client'

// 证件台账：筛选 + 证件列表。一行一件证件，列的是每类证件的当前版本（同一员工的各类证件挨着排；
// 历史版本在证件详情抽屉里）。行内「查看原件」直接打开扫描件（记调阅），「更正」改登记信息；
// 点行打开这个员工的证件夹（六类证件 + 历史版本）。
// 筛选、页码、刷新计数都走同一条加载路径：变了就按当前条件重拉当前页。

import { useEffect, useMemo, useRef, useState } from 'react'
import { App, Button, Empty, Input, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { CloudUploadOutlined, EyeOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { fetchCertificatesLedger } from '@/actions/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import { certificateExpiryNote, certificateExpiryText } from '@/lib/hr'
import {
  CERTIFICATE_CATEGORY_LABELS,
  type CertificateCategory,
  type EmployeeCertificate,
} from '@/types/hr'
import { PersonCell, ToneTag } from '../labor-contract/ContractCells'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import CertificateBatchImportModal from './CertificateBatchImportModal'
import CertificateEditModal from './CertificateEditModal'
import { type CertificatePreviewTarget } from './CertificatePreviewDrawer'
import { type CertificateDetailTarget } from './CertificateDetailDrawer'
import styles from './certificates.module.css'

const CATEGORY_OPTIONS = (Object.entries(CERTIFICATE_CATEGORY_LABELS) as [CertificateCategory, string][])
  .map(([value, label]) => ({ value, label }))

interface Props {
  departments: string[]
  canManage: boolean
  /** 外层要求重拉的计数（证件详情抽屉里更正 / 删除之后） */
  refreshSeq: number
  /** 本页签里更正了登记信息之后：外层同步刷新调阅记录 */
  onChanged: () => void
  /** 批量导入之后：记了上传的调阅记录，缺件清单也可能变 */
  onImported: () => void
  onOpenDetail: (target: CertificateDetailTarget) => void
  onOpenPreview: (target: CertificatePreviewTarget) => void
}

export default function CertificateLedgerTab({
  departments, canManage, refreshSeq, onChanged, onImported, onOpenDetail, onOpenPreview,
}: Props) {
  const { message } = App.useApp()

  const [rows, setRows] = useState<EmployeeCertificate[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  // 屏上这批数据对应的查询条件；null = 还没加载过
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [department, setDepartment] = useState<string | undefined>()
  const [category, setCategory] = useState<CertificateCategory | undefined>()
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  // 刷新按钮 / 导入之后自增，触发重拉（条件不变时也要刷新）
  const [refreshTick, setRefreshTick] = useState(0)

  // 更正登记信息：有目标行才挂载弹窗（弹窗自带表单实例，随目标行挂载）
  const [editTarget, setEditTarget] = useState<EmployeeCertificate | null>(null)
  const [importOpen, setImportOpen] = useState(false)

  const seqRef = useRef(0)

  const filters = useMemo(() => ({
    keyword: keyword || undefined,
    department: department || undefined,
    category,
  }), [keyword, department, category])

  // 正在加载 = 屏上数据对应的条件已不是当前条件：筛选 / 翻页 / 刷新一变，渲染时就是「加载中」。
  // 不在 effect 里同步 setLoading(true)（react-hooks/set-state-in-effect 禁止），也不触发级联渲染；
  // 慢请求期间表格带加载圈，不会把上一组结果当成当前筛选的结果
  const queryKey = JSON.stringify([filters, page, pageSize, refreshSeq, refreshTick])
  const loading = loadedKey !== queryKey

  // 筛选 / 页码 / 刷新计数变化 → 按当前条件重拉。请求序号守卫：慢响应回来时若已有更新的查询，丢弃旧结果
  useEffect(() => {
    const seq = ++seqRef.current
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchCertificatesLedger({ ...filters, page, page_size: pageSize })
        if (cancelled || seq !== seqRef.current) return
        setRows(r.data)
        setTotal(r.meta?.total ?? 0)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载证件台账失败')
      } finally {
        if (!cancelled && seq === seqRef.current) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, page, pageSize, refreshSeq, refreshTick, queryKey])

  const applyKeyword = (value: string) => {
    setKeyword(value.trim())
    setPage(1)
  }
  const { run: debouncedKeyword } = useDebouncedCallback(applyKeyword, 300)

  const refreshAll = () => setRefreshTick((n) => n + 1)

  const openDetail = (r: EmployeeCertificate) =>
    onOpenDetail({ employeeId: r.employee_id, certificateId: r.id })

  const openPreview = (r: EmployeeCertificate) =>
    onOpenPreview({
      id: r.id,
      filename: r.filename,
      contentType: r.content_type,
      title: `${r.employee_name ?? ''} · ${CERTIFICATE_CATEGORY_LABELS[r.category] || r.category}（第 ${r.version_no} 版）`,
    })

  const columns: ColumnsType<EmployeeCertificate> = [
    {
      title: '员工',
      key: 'employee',
      width: 236,
      render: (_, r) => (
        <PersonCell
          name={r.employee_name ?? ''}
          employeeNumber={r.employee_number}
          department={r.department}
          position={r.position}
          onOpen={() => openDetail(r)}
        />
      ),
    },
    {
      title: '证件',
      key: 'certificate',
      width: 272,
      render: (_, r) => {
        // 多数证件没有单独填名称：退一步显示扫描件文件名，能看出用的是哪份文件
        const subtitle = r.certificate_name || r.filename
        return (
          <div className={styles.cellStack}>
            <div className={styles.cellLine}>
              <span className={styles.cellMain}>{CERTIFICATE_CATEGORY_LABELS[r.category] || r.category}</span>
              {r.version_no > 1 && <ToneTag tone="history">第 {r.version_no} 版</ToneTag>}
            </div>
            <span className={styles.cellSub} title={subtitle}>{subtitle}</span>
          </div>
        )
      },
    },
    {
      title: '证件号码',
      key: 'number',
      width: 136,
      render: (_, r) => (r.certificate_no
        ? <span className={styles.cellMono}>{r.certificate_no}</span>
        : <span className={styles.cellMuted}>—</span>),
    },
    {
      title: '发证日期',
      key: 'issue',
      width: 108,
      render: (_, r) => (r.issue_date
        ? <span className={styles.cellNum}>{r.issue_date}</span>
        : <span className={styles.cellMuted}>—</span>),
    },
    {
      title: '有效期至',
      key: 'expiry',
      width: 160,
      render: (_, r) => {
        const note = certificateExpiryNote(r)
        return (
          <div className={styles.cellStack}>
            <span className={r.expiry_date || r.is_permanent ? styles.cellNum : styles.cellMuted}>
              {certificateExpiryText(r)}
            </span>
            {note && <ToneTag tone={note.tone}>{note.text}</ToneTag>}
          </div>
        )
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: canManage ? 168 : 100,
      // 窗口更窄时表格横向滚动，操作列留在右边看得见
      fixed: 'right',
      render: (_, r) => (
        <span className={`${styles.cellLine} ${styles.cellLineNowrap}`}>
          <Button
            type="link"
            size="small"
            className={styles.rowAction}
            icon={<EyeOutlined />}
            // 行内按钮：不再触发行点击（否则详情抽屉会一起弹出）
            onClick={(e) => { e.stopPropagation(); openPreview(r) }}
          >
            查看原件
          </Button>
          {canManage && (
            <Button
              size="small"
              autoInsertSpace={false}
              className={styles.rowAction}
              onClick={(e) => { e.stopPropagation(); setEditTarget(r) }}
            >
              更正
            </Button>
          )}
        </span>
      ),
    },
  ]

  const narrowed = !!(keyword || department || category)
  const emptyText = narrowed
    ? '这个筛选下没有证件。'
    : canManage
      ? '还没有归档证件。点右上角「批量导入」把扫描件成批导进来，单个人也可以在员工档案的「证件档案」里上传。'
      : '还没有归档证件。有证件管理权限的同事可以批量导入，或在员工档案的「证件档案」里上传。'

  return (
    <div className="flex flex-col gap-4">
      <search className={styles.toolbar} aria-label="筛选证件台账">
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          prefix="部门"
          placeholder="全部部门"
          style={{ width: 196 }}
          value={department}
          onChange={(v) => { setDepartment(v); setPage(1) }}
          options={departments.map((d) => ({ value: d, label: d }))}
          aria-label="按部门筛选"
        />
        <Select
          allowClear
          prefix="类别"
          placeholder="全部类别"
          style={{ width: 176 }}
          value={category}
          onChange={(v) => { setCategory(v); setPage(1) }}
          options={CATEGORY_OPTIONS}
          aria-label="按证件类别筛选"
        />
        <Input
          allowClear
          prefix={<SearchOutlined style={{ color: 'var(--color-stone)' }} />}
          placeholder="姓名 / 工号"
          aria-label="按姓名或工号搜索"
          // 搜索框吃掉行内剩余宽度；行放不下时它先收窄，其它筛选保持原样
          style={{ flex: '1 1 150px', minWidth: 150, maxWidth: 220 }}
          value={keywordInput}
          onChange={(e) => { setKeywordInput(e.target.value); debouncedKeyword(e.target.value) }}
          onPressEnter={(e) => applyKeyword((e.target as HTMLInputElement).value)}
        />
        <Tooltip title="刷新">
          <Button aria-label="刷新证件台账" icon={<ReloadOutlined />} onClick={refreshAll} />
        </Tooltip>
        {canManage && (
          <div className={styles.toolbarActions}>
            <Button type="primary" icon={<CloudUploadOutlined />} onClick={() => setImportOpen(true)}>
              批量导入
            </Button>
          </div>
        )}
      </search>

      <div className={styles.table}>
        <Table<EmployeeCertificate>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          dataSource={rows}
          // 整行可点开证件夹：历史版本、这个人的其他证件都在里面
          onRow={(r) => ({ onClick: () => openDetail(r), style: { cursor: 'pointer' } })}
          // 列宽合计 1080：1366 宽的窗口里不出横向滚动条
          scroll={{ x: 1080 }}
          // 加载中传空白：loading 期间结果性文案会显示在加载圈下面
          locale={{ emptyText: loading ? null : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} /> }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 件证件`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
        />
      </div>

      {editTarget && (
        <CertificateEditModal
          key={editTarget.id}
          certificate={editTarget}
          employeeName={editTarget.employee_name}
          onClose={() => setEditTarget(null)}
          onSaved={() => {
            setEditTarget(null)
            refreshAll()
            onChanged()
          }}
        />
      )}

      <CertificateBatchImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => {
          refreshAll()
          onImported()
        }}
      />
    </div>
  )
}
