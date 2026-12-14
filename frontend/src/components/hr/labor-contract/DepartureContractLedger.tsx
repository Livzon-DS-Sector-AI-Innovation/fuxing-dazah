'use client'

// 离职合同台账（P3）：离职人员合同单独管理，与在职台账分开（两本台账不交叉）。
// 一行回答「这个人离职后，合同和材料结清了没有」：签了几份合同、怎么终止的、
// 离职证明 / 合同原件 / 扫描件三样各到哪一步；审批依据、流程单号等展开行再看。
// 按部门、离职时间、终止方式筛选，可导出「离职人员合同情况说明」。仅 HR（后端限全量数据范围）。

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { App, Button, DatePicker, Form, Input, Modal, Select, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { Dayjs } from 'dayjs'
import { DownloadOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { archiveDepartureContract } from '@/lib/api/hr'
import {
  exportDepartureContracts,
  fetchDepartureContractFilterOptions,
  fetchDepartureContracts,
  fetchDepartureFilterOptionsAction,
  updateDepartureContractProcedure,
} from '@/actions/hr'
import { downloadBase64File } from '@/lib/hr/download'
import { useDebouncedCallback } from '@/hooks/hr'
import { usePermission } from '@/hooks/usePermission'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import type {
  DepartureContractFilterOptions,
  DepartureContractProcedureInput,
  DepartureContractView,
} from '@/types/hr'
import ContractArchiveUploadModal from './ContractArchiveUploadModal'
import ContractDetailDrawer from './ContractDetailDrawer'
import { PersonCell, ToneTag, type Tone } from './ContractCells'
import styles from './laborContract.module.css'
import { STICKY_HEADER } from './stickyHeader'

/** 离职证明：没签收之前都是进行中的事，签收才算结清 */
const CERT_TONE: Record<DepartureContractView['certificate_status'], Tone> = {
  pending: 'warning',
  issued: 'progress',
  delivering: 'progress',
  signed: 'done',
}
/** 合同原件：待回收要提醒，无需回收是中性 */
const ORIGINAL_TONE: Record<DepartureContractView['contract_original_status'], Tone> = {
  unrecovered: 'warning',
  recovered: 'done',
  waived: 'neutral',
}

interface ProcedureValues {
  termination_type?: string
  approval_ref?: string
  separation_process_no?: string
  contract_original_status: NonNullable<DepartureContractView['contract_original_status']>
}

function reasonsText(r: DepartureContractView): string {
  const value = r.offboarding_reason
  if (Array.isArray(value)) return value.join('、') || '—'
  return value || '—'
}

function countText(r: DepartureContractView): string {
  if (r.contract_count_known) return `共 ${r.contract_count} 份`
  return r.has_contract ? '离职台账登记 1 份' : '无合同记录'
}

/** 历次合同起止，一份一行 */
function periodLines(r: DepartureContractView): string[] {
  return (r.contract_periods_text || '').split('；').filter(Boolean)
}

/** 合同格：份数 + 最后一份期限，下面逐份列起止（最多两行，多了展开行看全） */
function DepartureContractCell({ r }: { r: DepartureContractView }) {
  const lines = periodLines(r)
  return (
    <div className={styles.cellStack}>
      <div className={styles.cellLine}>
        <span className={styles.cellMain}>{countText(r)}</span>
        {r.term_label_last && <span className={styles.cellCode}>最后一份 {r.term_label_last}</span>}
      </div>
      {lines.length === 0 && <span className={styles.cellSub}>没有合同起止记录</span>}
      {lines.slice(0, 2).map((line) => (
        <span key={line} className={styles.cellSub} title={line}>{line}</span>
      ))}
      {lines.length > 2 && <span className={styles.cellNote}>还有 {lines.length - 2} 份，展开看全部</span>}
    </div>
  )
}

/** 材料与手续格：三样材料各占一列，标签在上、状态在下，一眼看出还差哪样 */
function MaterialsCell({ r }: { r: DepartureContractView }) {
  const items: { key: string; label: string; tone: Tone; text: string }[] = [
    { key: 'cert', label: '离职证明', tone: CERT_TONE[r.certificate_status], text: r.certificate_status_label },
    {
      key: 'original',
      label: '合同原件',
      tone: ORIGINAL_TONE[r.contract_original_status],
      text: r.contract_original_status_label,
    },
    // 离职台账只看离职人员，未归档就是还没结清的事（在职台账里未归档是常态，不上色）
    {
      key: 'archive',
      label: '扫描件',
      tone: r.archive_status === 'archived' ? 'done' : 'warning',
      text: r.archive_status_label,
    },
  ]
  return (
    <div className={styles.materials}>
      {items.map((m) => (
        <div key={m.key} className={styles.material}>
          <span className={styles.materialLabel}>{m.label}</span>
          <ToneTag tone={m.tone}>{m.text}</ToneTag>
        </div>
      ))}
    </div>
  )
}

function Fact({ label, value, full }: { label: string; value: ReactNode; full?: boolean }) {
  return (
    <div className={`${styles.fact} ${full ? styles.factFull : ''}`}>
      <dt className={styles.factLabel}>{label}</dt>
      <dd className={`${styles.factValue} m-0`}>{value}</dd>
    </div>
  )
}

/** 展开行：行上放不下的合同与离职依据 */
function ExpandedFacts({ r }: { r: DepartureContractView }) {
  const lines = periodLines(r)
  return (
    <div className={styles.expandBody}>
      <dl className={styles.facts}>
        <Fact label="员工性质" value={r.employee_category || '—'} />
        <Fact label="岗位" value={r.position || '—'} />
        <Fact label="最后一份期限" value={r.term_label_last || '—'} />
        <Fact
          label="历次合同起止"
          value={lines.length ? lines.map((line) => <span key={line} className="block">{line}</span>) : '无合同记录'}
          full
        />
        <Fact label="离职原因" value={reasonsText(r)} />
        <Fact label="审批依据" value={r.approval_refs.length ? r.approval_refs.join('；') : '—'} />
        <Fact
          label="离职流程单号"
          value={
            <span className={styles.cellLine}>
              <span>{r.separation_process_no || '—'}</span>
              {r.process_no_source === 'case' && <ToneTag tone="neutral">来自办结单</ToneTag>}
              {r.process_no_source === 'manual' && <ToneTag tone="progress">手工补录</ToneTag>}
            </span>
          }
        />
      </dl>
    </div>
  )
}

/** 人工项维护：终止方式更正 / 审批依据 / 流程单号 / 原件回收。
 *  自带表单实例、随目标行挂载：每次打开都是一份干净的表单，读的是这一行的值，不会带入上一次输了一半的内容 */
function ProcedureModal({ target, terminationTypes, originalStatuses, onClose, onSaved }: {
  target: DepartureContractView
  terminationTypes: NonNullable<DepartureContractFilterOptions['termination_types']>
  originalStatuses: NonNullable<DepartureContractFilterOptions['original_statuses']>
  onClose: () => void
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<ProcedureValues>()
  const [saving, setSaving] = useState(false)

  /** 已有办结单编号时不回填（那是办结单的，不是补录值） */
  const initialValues: ProcedureValues = {
    termination_type: target.termination_type_overridden ? target.termination_type : undefined,
    approval_ref: target.approval_ref || undefined,
    separation_process_no: target.process_no_source === 'manual' ? (target.separation_process_no ?? undefined) : undefined,
    contract_original_status: target.contract_original_status,
  }

  const submit = async (values: ProcedureValues) => {
    setSaving(true)
    try {
      const payload: DepartureContractProcedureInput = {
        termination_type: values.termination_type ?? '',
        approval_ref: values.approval_ref ?? '',
        separation_process_no: values.separation_process_no ?? '',
        contract_original_status: values.contract_original_status,
      }
      await updateDepartureContractProcedure(target.id, payload)
      message.success('已保存')
      onSaved()
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      title={`维护合同台账：${target.name}`}
      okText="保存"
      confirmLoading={saving}
      onCancel={onClose}
      onOk={() => { form.validateFields().then(submit, () => undefined) }}
    >
      <p className={styles.modalNote}>
        终止方式缺省按离职日期与离职类型自动判定，与实际不符时在这里更正。
      </p>
      <div className={styles.factStrip}>
        <Fact label="离职日期" value={target.offboarding_date || '—'} />
        <Fact label="离职类型" value={target.offboarding_type || '—'} />
        <Fact label="当前终止方式" value={target.termination_type_label} />
      </div>
      <Form<ProcedureValues> form={form} layout="vertical" initialValues={initialValues}>
        <Form.Item
          name="termination_type"
          label="合同终止 / 解除方式"
          extra={`留空 = 自动判定（当前：${target.termination_type_label}）`}
        >
          <Select
            allowClear
            placeholder="按离职日期与离职类型自动判定"
            options={terminationTypes.filter((o) => o.value !== 'none').map((o) => ({ value: o.value, label: o.label }))}
          />
        </Form.Item>
        <Form.Item name="approval_ref" label="审批依据" extra="审批实例 / 流程单号；有飞书审批实例时系统会自动带出">
          <Input maxLength={128} allowClear placeholder="如：离职审批单号" />
        </Form.Item>
        <Form.Item
          name="separation_process_no"
          label="离职流程单号"
          extra={
            target.process_no_source === 'case'
              ? `已有离职办结单 ${target.separation_process_no}，以办结单编号为准；这里只在没有办结单时补录`
              : '有离职办结单时以办结单编号为准'
          }
        >
          <Input maxLength={64} allowClear placeholder="历史流程单号可在此补录" />
        </Form.Item>
        <Form.Item
          name="contract_original_status"
          label="合同原件回收状态"
          rules={[{ required: true, message: '请选择原件回收状态' }]}
          className="mb-0"
        >
          <Select options={originalStatuses.map((o) => ({ value: o.value, label: o.label }))} />
        </Form.Item>
      </Form>
    </Modal>
  )
}

export default function DepartureContractLedger() {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:contract:manage')
  const [rows, setRows] = useState<DepartureContractView[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)
  const [department, setDepartment] = useState<string | undefined>()
  const [leaveRange, setLeaveRange] = useState<[Dayjs, Dayjs] | null>(null)
  const [terminationType, setTerminationType] = useState<string | undefined>()
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [departments, setDepartments] = useState<string[]>([])
  const [filterOptions, setFilterOptions] = useState<DepartureContractFilterOptions | null>(null)
  const [exporting, setExporting] = useState(false)
  // 刷新按钮：条件不变也要重拉
  const [refreshSeq, setRefreshSeq] = useState(0)
  const seqRef = useRef(0)
  const pageSize = 20

  // 合同详情抽屉（扫描件预览/下载/历次归档）
  const [detailId, setDetailId] = useState<string | null>(null)
  // 人工项维护（终止方式更正 / 审批依据 / 流程单号 / 原件回收）：有目标行才挂载弹窗
  const [procedureTarget, setProcedureTarget] = useState<DepartureContractView | null>(null)
  // 扫描件归档（无合同行时后端按离职记录合同信息建档）
  const [archiveTarget, setArchiveTarget] = useState<DepartureContractView | null>(null)

  /** 当前列表的筛选参数（不含分页） */
  const filterParams = useCallback(() => ({
    department,
    date_from: leaveRange?.[0]?.format('YYYY-MM-DD'),
    date_to: leaveRange?.[1]?.format('YYYY-MM-DD'),
    termination_type: terminationType as DepartureContractView['termination_type'] | undefined,
    keyword: keyword || undefined,
  }), [department, leaveRange, terminationType, keyword])

  // 事件驱动的刷新（翻页 / 维护或归档后）：可以直接进 loading
  const load = useCallback(
    async (targetPage = page) => {
      // 请求序号守卫：慢响应回来时若已有更新的查询，丢弃旧结果
      const seq = ++seqRef.current
      setLoading(true)
      try {
        const res = await fetchDepartureContracts({ ...filterParams(), page: targetPage, page_size: pageSize })
        if (seq !== seqRef.current) return
        setRows(res.data)
        setTotal(res.meta.total)
      } catch (err) {
        if (seq === seqRef.current) message.error(err instanceof Error ? err.message : '加载离职合同台账失败')
      } finally {
        if (seq === seqRef.current) setLoading(false)
      }
    },
    [filterParams, page, message],
  )

  // 筛选变化重新拉取第一页：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  // （回到第一页由筛选控件的 onChange 负责）
  useEffect(() => {
    const seq = ++seqRef.current
    let cancelled = false
    ;(async () => {
      try {
        const res = await fetchDepartureContracts({ ...filterParams(), page: 1, page_size: pageSize })
        if (cancelled || seq !== seqRef.current) return
        setRows(res.data)
        setTotal(res.meta.total)
      } catch (err) {
        if (!cancelled) message.error(err instanceof Error ? err.message : '加载离职合同台账失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterParams, refreshSeq])

  // 筛选字典 + 部门下拉（沿用离职台账的现有取值聚合，跟随飞书源表）
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      const [optionsRes, deptRes] = await Promise.allSettled([
        fetchDepartureContractFilterOptions(),
        fetchDepartureFilterOptionsAction(),
      ])
      if (cancelled) return
      setFilterOptions(optionsRes.status === 'fulfilled' ? optionsRes.value.data : null)
      setDepartments(deptRes.status === 'fulfilled' ? (deptRes.value.departments || []) : [])
    })()
    return () => { cancelled = true }
  }, [])

  const applyKeyword = (val: string) => {
    // 只更新筛选状态：拉取由上面的 effect 负责
    setKeyword(val.trim())
    setPage(1)
  }
  const { run: debouncedKeyword } = useDebouncedCallback(applyKeyword, 300)

  const handleExport = async () => {
    setExporting(true)
    try {
      const res = await exportDepartureContracts(filterParams())
      downloadBase64File(res.base64, res.filename || '离职人员合同情况说明.xlsx')
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出失败')
    } finally {
      setExporting(false)
    }
  }

  const latestContractId = (r: DepartureContractView) =>
    r.contracts.length ? r.contracts[r.contracts.length - 1].id : null

  // 筛选下拉的终止方式：不含「无合同记录」
  const terminationOptions = (filterOptions?.termination_types || []).filter((o) => o.value !== 'none')

  const columns: ColumnsType<DepartureContractView> = [
    {
      title: '离职员工', key: 'person', width: 200,
      render: (_, r) => {
        const contractId = latestContractId(r)
        return (
          <PersonCell
            name={r.name}
            avatarUrl={r.avatar_url}
            employeeNumber={r.employee_number || undefined}
            department={r.department}
            position={r.position}
            onOpen={contractId ? () => setDetailId(contractId) : undefined}
          />
        )
      },
    },
    // 列宽合计 1110 + 展开列 54：1440 宽度下不横向滚动
    { title: '合同', key: 'contract', width: 212, render: (_, r) => <DepartureContractCell r={r} /> },
    {
      title: '离职', key: 'leave', width: 116,
      render: (_, r) => (
        <div className={styles.cellStack}>
          <span className={styles.cellNum}>{r.offboarding_date || '—'}</span>
          <span className={styles.cellSub} title={r.offboarding_type}>{r.offboarding_type || '—'}</span>
        </div>
      ),
    },
    {
      title: '合同终止', key: 'termination', width: 170,
      render: (_, r) => (
        <Tooltip
          title={r.termination_type_overridden
            ? 'HR 人工更正过；在「维护」里清空后按离职日期与离职类型自动判定'
            : undefined}
        >
          <div className={styles.cellStack}>
            <span className={styles.cellLine}>
              <span className={styles.cellMain}>{r.termination_type_label}</span>
              {r.termination_type_overridden && <ToneTag tone="history">人工更正</ToneTag>}
            </span>
            <span className={styles.cellSub}>{r.termination_date ? `终止于 ${r.termination_date}` : '—'}</span>
          </div>
        </Tooltip>
      ),
    },
    { title: '材料与手续', key: 'materials', width: 240, render: (_, r) => <MaterialsCell r={r} /> },
    {
      title: '操作', key: 'actions', width: 172, fixed: 'right',
      render: (_, r) => {
        const contractId = latestContractId(r)
        const archived = r.archive_status === 'archived'
        return (
          <span className={styles.cellLine}>
            <Button type="link" size="small" className={styles.rowAction} onClick={() => setArchiveTarget(r)}>
              {archived ? '替换扫描件' : '上传扫描件'}
            </Button>
            <Tooltip title="更正终止方式、补录审批依据 / 流程单号、登记原件回收">
              <Button size="small" autoInsertSpace={false} className={styles.rowAction} onClick={() => setProcedureTarget(r)}>
                维护
              </Button>
            </Tooltip>
            <Tooltip title={contractId ? '合同详情（历次合同 / 历次归档的扫描件）' : '这个人不在合同表，上传扫描件后按离职记录建档'}>
              <Button size="small" autoInsertSpace={false} className={styles.rowAction} disabled={!contractId}
                onClick={() => setDetailId(contractId)}>
                详情
              </Button>
            </Tooltip>
          </span>
        )
      },
    },
  ]

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="离职合同台账"
        description="离职人员的合同档案、原件与材料单独管理，与在职档案分开；离职人员的合同不再提示到期"
        actions={
          <>
            <Button icon={<DownloadOutlined />} loading={exporting} onClick={() => void handleExport()}>
              导出合同情况说明
            </Button>
            <PageGuideButton />
          </>
        }
      />

      <div className={styles.toolbar}>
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
        <DatePicker.RangePicker
          prefix="离职时间"
          value={leaveRange}
          onChange={(range) => { setLeaveRange(range as [Dayjs, Dayjs] | null); setPage(1) }}
          allowClear
        />
        <Select
          allowClear
          prefix="终止方式"
          placeholder="全部"
          style={{ width: 196 }}
          value={terminationType}
          onChange={(v) => { setTerminationType(v); setPage(1) }}
          options={terminationOptions.map((o) => ({ value: o.value, label: o.label }))}
          aria-label="按合同终止方式筛选"
        />
        <Input
          allowClear
          prefix={<SearchOutlined style={{ color: 'var(--color-stone)' }} />}
          placeholder="姓名 / 工号"
          // 搜索框吃掉行内剩余宽度；行放不下时它先收窄，其它筛选保持原样
          style={{ flex: '1 1 150px', minWidth: 150, maxWidth: 220 }}
          value={keywordInput}
          onChange={(e) => { setKeywordInput(e.target.value); debouncedKeyword(e.target.value) }}
          onPressEnter={(e) => applyKeyword((e.target as HTMLInputElement).value)}
        />
        <Tooltip title="刷新">
          <Button aria-label="刷新" icon={<ReloadOutlined />} onClick={() => setRefreshSeq((n) => n + 1)} />
        </Tooltip>
      </div>

      <div className={styles.table}>
        <Table<DepartureContractView>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          dataSource={rows}
          columns={columns}
          scroll={{ x: 1164 }}
          expandable={{ expandedRowRender: (r) => <ExpandedFacts r={r} /> }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 人`,
            onChange: (p) => { setPage(p); void load(p) },
          }}
        />
      </div>

      <ContractDetailDrawer
        contractId={detailId}
        canManage={canManage}
        onClose={() => setDetailId(null)}
        onChanged={() => void load()}
      />

      {procedureTarget && (
        <ProcedureModal
          target={procedureTarget}
          terminationTypes={filterOptions?.termination_types || []}
          originalStatuses={filterOptions?.original_statuses || []}
          onClose={() => setProcedureTarget(null)}
          onSaved={() => { setProcedureTarget(null); void load() }}
        />
      )}

      {/* 扫描件归档：一份合同一个合并文件；无合同行时后端按离职记录合同信息建档 */}
      <ContractArchiveUploadModal
        open={!!archiveTarget}
        title={archiveTarget
          ? `${archiveTarget.archive_status === 'archived' ? '替换' : '上传'}合同扫描件：${archiveTarget.name}`
          : '上传合同扫描件'}
        replacing={archiveTarget?.archive_status === 'archived'}
        note={archiveTarget && !archiveTarget.has_contract_rows
          ? '这个人在劳动合同档案里还没有合同：上传后按离职记录上的合同起止日期建一份合同，并把扫描件归到它名下。'
          : undefined}
        onCancel={() => setArchiveTarget(null)}
        onSubmit={async (file, remark) => {
          if (!archiveTarget) return
          // fetchHrUpload 失败只 throw：不接住的话弹窗像「点了没反应」，用户会反复重传
          try {
            const res = await archiveDepartureContract(archiveTarget.id, file, remark)
            message.success(res.message || '已归档')
            setArchiveTarget(null)
            void load()
          } catch (err) {
            message.error(err instanceof Error ? err.message : '上传归档失败')
          }
        }}
      />
    </div>
  )
}
