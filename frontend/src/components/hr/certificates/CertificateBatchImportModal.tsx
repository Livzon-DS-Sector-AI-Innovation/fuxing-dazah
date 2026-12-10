'use client'

import { useMemo, useRef, useState } from 'react'
import {
  Alert, App, Button, Checkbox, DatePicker, Input, Modal, Select, Table, Tag, Tooltip, Upload,
} from 'antd'
import { InboxOutlined } from '@ant-design/icons'
import type { Dayjs } from 'dayjs'
import type {
  CertificateCategory,
  CertificateImportCommitResult,
  CertificateImportCommitRow,
  CertificateImportEmployeeOption,
  CertificateImportPrecheck,
  CertificateImportRow,
} from '@/types/hr'
import { CERTIFICATE_CATEGORY_LABELS } from '@/types/hr'
import styles from './certificates.module.css'
import {
  commitCertificateBatchImport,
  fetchBatchImportEmployeeOptions,
  precheckCertificateBatchImport,
} from '@/actions/hr'

const CATEGORY_OPTIONS = (Object.entries(CERTIFICATE_CATEGORY_LABELS) as [CertificateCategory, string][])
  .map(([value, label]) => ({ value, label }))

// 与后端 certificate_batch_import.MAX_ZIP_SIZE 一致
const MAX_ZIP_SIZE = 200 * 1024 * 1024

const STATUS_META: Record<CertificateImportRow['status'], { color: string; text: string }> = {
  ok: { color: 'green', text: '自动匹配' },
  unmatched: { color: 'red', text: '未匹配' },
  ambiguous: { color: 'orange', text: '重名待选' },
  invalid: { color: 'default', text: '无法导入' },
}

/** 可编辑行：预检行 + 确认页补充的员工/要素 */
interface EditRow extends CertificateImportRow {
  employee_id?: string | null
  certificate_no?: string | null
  issue_date?: Dayjs | null
  expiry_date?: Dayjs | null
  is_permanent: boolean
  selected: boolean
}

interface Props {
  open: boolean
  onClose: () => void
  /** 导入成功后回调（刷新台账） */
  onImported: () => void
}

/** 证件批量导入：ZIP 一次性上传 → 确认页修正（选人/改类别/补要素）→ 批量归档 */
export default function CertificateBatchImportModal({ open, onClose, onImported }: Props) {
  const { message: msg } = App.useApp()
  const [stage, setStage] = useState<'upload' | 'review' | 'result'>('upload')
  const [prechecking, setPrechecking] = useState(false)
  const [committing, setCommitting] = useState(false)
  const [rows, setRows] = useState<EditRow[]>([])
  const [summary, setSummary] = useState<CertificateImportPrecheck['summary'] | null>(null)
  const [result, setResult] = useState<CertificateImportCommitResult | null>(null)

  // 补选员工：搜索结果累积进池子，供各行 Select 复用
  const [employeePool, setEmployeePool] = useState<Record<string, CertificateImportEmployeeOption>>({})
  const searchTimer = useRef<ReturnType<typeof setTimeout>>(undefined)

  // 同一文件按类别拆出的多行 filename 相同：行键、勾选、编辑一律认后端给的行标识
  const patchRow = (rowId: string, patch: Partial<EditRow>) =>
    setRows(prev => prev.map(r => (r.row_id === rowId ? { ...r, ...patch } : r)))

  const searchEmployees = (kw: string) => {
    clearTimeout(searchTimer.current)
    searchTimer.current = setTimeout(async () => {
      try {
        const r = await fetchBatchImportEmployeeOptions(kw.trim() || undefined)
        setEmployeePool(prev => {
          const next = { ...prev }
          for (const o of r.data || []) next[o.id] = o
          return next
        })
      } catch { /* 搜索失败不打断编辑 */ }
    }, 300)
  }

  // 同批同「员工×类别」出现多行：只允许勾选第一行，其余提示合并/改类别
  const dupRows = useMemo(() => {
    const seen = new Set<string>()
    const dup = new Set<string>()
    for (const r of rows) {
      const empId = r.employee?.id ?? r.employee_id
      if (!empId || r.status === 'invalid') continue
      const pair = `${empId}|${r.category}`
      if (seen.has(pair)) dup.add(r.row_id)
      seen.add(pair)
    }
    return dup
  }, [rows])

  // 文件名里写了多类证件的文件被拆成多行：标出来，解释同一个文件名为什么重复出现
  const splitFileNames = useMemo(() => {
    const count = new Map<string, number>()
    for (const r of rows) count.set(r.filename, (count.get(r.filename) ?? 0) + 1)
    return new Set([...count].filter(([, n]) => n > 1).map(([name]) => name))
  }, [rows])

  const isSelectable = (r: EditRow) =>
    r.status !== 'invalid' && !!r.storage_key && !!(r.employee?.id ?? r.employee_id) && !dupRows.has(r.row_id)

  const selectedRows = rows.filter(r => r.selected && isSelectable(r))

  const optionsFor = (r: EditRow): { value: string; label: string }[] => {
    const pool: CertificateImportEmployeeOption[] = [...r.candidates]
    if (r.employee) pool.push(r.employee)
    const empId = r.employee?.id ?? r.employee_id
    if (empId && employeePool[empId]) pool.push(employeePool[empId])
    const seen = new Set<string>()
    return pool
      .filter(o => (seen.has(o.id) ? false : (seen.add(o.id), true)))
      .map(o => ({ value: o.id, label: `${o.name}（${o.employee_number || '-'} / ${o.department || '-'}）` }))
  }

  const handlePrecheck = async (file: File) => {
    // 超限不要发出去：请求体会被 Next 按上限截断，用户看到的只会是英文「Unexpected end of form」
    if (file.size > MAX_ZIP_SIZE) {
      msg.error(`ZIP 包不能超过 200MB（当前 ${(file.size / 1024 / 1024).toFixed(0)}MB），请分批导入`)
      return
    }
    setPrechecking(true)
    try {
      const r = await precheckCertificateBatchImport(file)
      if (!r.ok) {
        msg.error(r.error)
        return
      }
      setRows((r.data.rows || []).map(row => ({
        ...row,
        is_permanent: false,
        // 自动匹配的行默认勾选；重名/未匹配需人工选人后再勾
        selected: row.status === 'ok' && !row.dup_in_batch,
      })))
      setSummary(r.data.summary ?? null)
      setEmployeePool({})
      setStage('review')
    } catch (e) {
      // action 结构化返回覆盖业务失败；此处兜底传输层失败
      //（超 200MB 被 Next 拒绝 / 断网等，action 内部 try/catch 不会执行）
      msg.error(e instanceof Error ? e.message : '预检失败')
    } finally {
      setPrechecking(false)
    }
  }

  const handleCommit = async () => {
    const payload: CertificateImportCommitRow[] = selectedRows.map(r => ({
      storage_key: r.storage_key!,
      filename: r.filename,
      employee_id: (r.employee?.id ?? r.employee_id)!,
      category: r.category,
      certificate_no: r.certificate_no?.trim() || null,
      issue_date: r.issue_date?.format('YYYY-MM-DD') ?? null,
      expiry_date: r.is_permanent ? null : (r.expiry_date?.format('YYYY-MM-DD') ?? null),
      is_permanent: r.is_permanent,
    }))
    if (payload.length === 0) return
    setCommitting(true)
    try {
      const r = await commitCertificateBatchImport(payload)
      if (!r.ok) {
        msg.error(r.error)
        return
      }
      setResult(r.data)
      setStage('result')
      onImported()
    } catch (e) {
      msg.error(e instanceof Error ? e.message : '导入失败')
    } finally {
      setCommitting(false)
    }
  }

  const columns = [
    {
      title: '文件名', dataIndex: 'filename', width: 220, ellipsis: true,
      render: (v: string, r: EditRow) => (
        <Tooltip title={r.status === 'invalid' ? `${v}（${r.error}）`
          : (splitFileNames.has(v) ? `${v}（一个扫描件含多类证件，已按类别拆成多行）` : v)}>
          <span className={r.status === 'invalid' ? 'text-[var(--color-steel)] line-through' : ''}>
            {v}
            {splitFileNames.has(v) && <Tag style={{ marginInlineStart: 4, marginInlineEnd: 0 }}>多类</Tag>}
          </span>
        </Tooltip>
      ),
    },
    {
      title: '状态', dataIndex: 'status', width: 100,
      render: (v: CertificateImportRow['status'], r: EditRow) => (
        <Tooltip title={r.error || undefined}>
          <Tag color={STATUS_META[v].color}>{STATUS_META[v].text}</Tag>
        </Tooltip>
      ),
    },
    {
      title: '员工', key: 'employee', width: 230,
      render: (_: unknown, r: EditRow) => {
        if (r.status === 'invalid') return '-'
        if (r.status === 'ok' && r.employee) {
          return (
            <span>
              {r.employee.name}
              <span className="text-xs text-[var(--color-steel)]">
                （{r.employee.employee_number || '-'} / {r.employee.department || '-'}）
              </span>
            </span>
          )
        }
        return (
          <Select showSearch allowClear filterOption={false}
            placeholder="搜索姓名/工号选员工" style={{ width: '100%' }}
            value={r.employee?.id ?? r.employee_id ?? undefined}
            onSearch={searchEmployees}
            onChange={v => patchRow(r.row_id, { employee_id: v ?? null, selected: v ? r.selected : false })}
            options={optionsFor(r)} />
        )
      },
    },
    {
      title: '类别', dataIndex: 'category', width: 150,
      render: (v: CertificateCategory, r: EditRow) => (
        <Select style={{ width: '100%' }} status={r.category_matched ? undefined : 'warning'}
          value={v} options={CATEGORY_OPTIONS}
          onChange={val => patchRow(r.row_id, { category: val })} />
      ),
    },
    {
      title: '证号', key: 'certificate_no', width: 150,
      render: (_: unknown, r: EditRow) => (
        <Input maxLength={64} allowClear placeholder="可空" value={r.certificate_no ?? ''}
          onChange={e => patchRow(r.row_id, { certificate_no: e.target.value })} />
      ),
    },
    {
      title: '有效期', key: 'expiry_date', width: 140,
      render: (_: unknown, r: EditRow) => (
        <DatePicker style={{ width: '100%' }} value={r.expiry_date ?? null}
          disabled={r.is_permanent}
          onChange={d => patchRow(r.row_id, { expiry_date: d })} />
      ),
    },
    {
      title: '长期', key: 'is_permanent', width: 55, align: 'center' as const,
      render: (_: unknown, r: EditRow) => (
        <Checkbox checked={r.is_permanent}
          onChange={e => patchRow(r.row_id, { is_permanent: e.target.checked, expiry_date: null })} />
      ),
    },
    {
      title: '换证', key: 'replaces', width: 90,
      render: (_: unknown, r: EditRow) => r.replaces ? (
        <Tooltip title={`该员工该类别已有 v${r.replaces.version_no}（有效期 ${r.replaces.is_permanent ? '长期' : r.replaces.expiry_date || '-'}），导入后旧版本转历史`}>
          <Tag color="orange">替换 v{r.replaces.version_no}</Tag>
        </Tooltip>
      ) : (dupRows.has(r.row_id)
        ? <Tooltip title="同批内该员工该类别有多个文件，只能导入其一，其余请改类别或删除文件后重新打包"><Tag color="red">同批重复</Tag></Tooltip>
        : '-'),
    },
  ]

  const employeeName = (r: CertificateImportCommitResult['results'][number]) =>
    r.employee_name || '-'

  const handleClose = () => {
    // 关闭即复位：destroyOnHidden 只销毁 Modal 内容，组件 state 仍保留，
    // 不复位则再次打开会停在上一次导入的结果页、无法上传新 ZIP
    setStage('upload')
    setRows([])
    setSummary(null)
    setResult(null)
    onClose()
  }

  return (
    <Modal
      title="证件批量导入"
      open={open}
      width={1200}
      destroyOnHidden
      onCancel={handleClose}
      footer={stage === 'review'
        ? [
            <Button key="cancel" onClick={handleClose}>取消</Button>,
            <Button key="ok" type="primary" loading={committing}
              disabled={selectedRows.length === 0} onClick={() => void handleCommit()}>
              确认导入（{selectedRows.length} 件）
            </Button>,
          ]
        : [
            <Button key="close" type="primary" onClick={handleClose}>
              {stage === 'result' ? '完成' : '取消'}
            </Button>,
          ]}
    >
      {stage === 'upload' && (
        <div>
          {/* 怎么做是先后顺序，写成三步；每步一句话加一个例子，不把规则和例子揉成一段 */}
          <ol className={styles.importSteps}>
            <li>
              扫描件的文件名写「姓名_证件类别」，系统按文件名对上人和类别，如 <code>张三_身份证.jpg</code>、
              <code>李四-健康证.pdf</code>。一个扫描件里有几类证件的，把类别都写上，如
              <code>王伟芳身份证毕业证书.pdf</code>。
            </li>
            <li>把扫描件打包成一个 ZIP（可以按员工分文件夹），拖到下面的框里。</li>
            <li>上传后先核对再导入：对上人的直接导入，没对上人的手动选员工，类别认不出的归到「其他」。</li>
          </ol>
          <Upload.Dragger accept=".zip" maxCount={1} showUploadList={false}
            disabled={prechecking}
            beforeUpload={f => { void handlePrecheck(f as unknown as File); return false }}>
            <p className="py-2"><InboxOutlined style={{ fontSize: 40 }} /></p>
            <p className="text-sm">{prechecking ? '正在解析 ZIP…' : '把 ZIP 文件拖到这里，或点击选择'}</p>
            <p className="text-xs text-[var(--color-steel)]">ZIP 不超过 200MB、200 个文件；单个扫描件不超过 20MB（图片 / PDF）</p>
          </Upload.Dragger>
        </div>
      )}

      {stage === 'review' && summary && (
        <div className="space-y-3">
          {/* antd v6 标题属性是 title；message 已弃用，dev 下每次渲染都会 console.error，
              这条告警会带着这条 <Alert> 的位置进 Next 的报错代码框，直接打崩 dev 服务 */}
          <Alert
            type={summary.unmatched + summary.ambiguous + summary.invalid > 0 ? 'warning' : 'info'}
            showIcon
            title={
              <span>
                共 {summary.files} 个文件
                {summary.total !== summary.files && `（含多类证件的已按类别拆成 ${summary.total} 行）`}，
                {summary.ok} 个已对上员工。
                {summary.unmatched > 0 && ` 没对上员工的有 ${summary.unmatched} 个，请在「员工」列选人。`}
                {summary.ambiguous > 0 && ` 重名待选的有 ${summary.ambiguous} 个，请在「员工」列选人。`}
                {summary.invalid > 0 && ` 无法导入的有 ${summary.invalid} 个，不会导入。`}
                {summary.replaces > 0 && ` 其中 ${summary.replaces} 个会替换员工已有的同类证件，旧版本保留为历史版本。`}
                {' '}核对下面的类别、证号和有效期后点「确认导入」；不想导入的行取消勾选。
              </span>
            }
          />
          <Table size="small" rowKey="row_id" dataSource={rows} columns={columns}
            scroll={{ x: 1130 }} pagination={false}
            rowSelection={{
              selectedRowKeys: rows.filter(r => r.selected).map(r => r.row_id),
              getCheckboxProps: r => ({ disabled: !isSelectable(r as EditRow) }),
              onChange: keys => setRows(prev => prev.map(r => ({ ...r, selected: keys.includes(r.row_id) }))),
            }} />
        </div>
      )}

      {stage === 'result' && result && (
        <div className="space-y-3">
          <Alert showIcon
            type={result.summary.failed === 0 ? 'success' : 'warning'}
            title={`已导入 ${result.summary.imported} 件${result.summary.failed > 0 ? `，失败 ${result.summary.failed} 件` : ''}`}
            description={result.summary.failed === 0
              ? '证件已按员工和类别归档。员工已有同类证件的，这次导入的成为新版本，旧版本在证件详情里可以查看。'
              : '失败的按下面的原因处理后，到员工档案的「证件档案」里单独上传。'} />
          {result.summary.failed > 0 && (
            <Table size="small" rowKey={r => `${r.filename}|${r.category_label}`} pagination={false}
              dataSource={result.results.filter(r => !r.ok)}
              columns={[
                { title: '文件名', dataIndex: 'filename', ellipsis: true },
                { title: '员工', dataIndex: 'employee_name', width: 110, render: employeeName },
                { title: '类别', dataIndex: 'category_label', width: 130 },
                { title: '失败原因', dataIndex: 'error', ellipsis: true },
              ]} />
          )}
        </div>
      )}
    </Modal>
  )
}
