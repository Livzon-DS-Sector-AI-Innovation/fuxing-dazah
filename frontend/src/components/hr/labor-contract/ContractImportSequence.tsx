'use client'

// 导入的「签订次数」核对：已确认的合同和系统里已有的合同排成时间线推算签订次数
// （已有的合同次数原样保留），推不准的（缺档、断档、与已有合同撞号）带提示；可以人工改次数。
// 已确认的内容一变（改了次数、回去改了日期）就重新推算。
// 版式：一行一份合同，提示是这里最要看的、句子也最长，所以只有它吃剩余宽度，其余几列定宽；
// 窄窗口下提示列也保得住两三行文字，不会把整行撑高。

import { useEffect, useRef, useState } from 'react'
import { Alert, App, Button, Input, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ExclamationCircleFilled, InfoCircleFilled } from '@ant-design/icons'
import { sequenceContractImport } from '@/actions/hr'
import { useDebounce } from '@/hooks/hr'
import { seqBlocked, seqLabel } from '@/lib/hr'
import type { ContractImportSequenceInput, ContractImportSequenceResult } from '@/types/hr'
import { ToneTag } from './ContractCells'
import type { ImportRow } from './contractImportTypes'
import styles from './laborContract.module.css'

interface Props {
  /** 已确认的行 */
  rows: ImportRow[]
  /** 推算结果回填到行上；null = 这次推算的请求没成功（行上不能留着上一次的旧结果） */
  onSequenced: (results: ContractImportSequenceResult[] | null) => void
  /** 人工指定次数（空 = 交回自动推算） */
  onManualSeq: (id: string, seqNo: number | null) => void
  importing: boolean
  onBack: () => void
  onImport: () => void
}

/** 起止写在一行；无固定期限的放不下时在「~」后面折行（起始日和「~」之间用不换行空格连着） */
function periodText(row: ImportRow): string {
  const { draft } = row
  return draft.term_kind === 'open'
    ? `${draft.start_date}\u00a0~ 无固定期限`
    : `${draft.start_date} ~ ${draft.end_date}`
}

/** 次数输入：本地文本跟随输入，回车 / 失焦才提交（避免每敲一位数字就触发一次推算）。
 *  浅底无边框：一眼看出这个数能改，又不像表单输入框那么重 */
function SeqInput({ value, invalid, onCommit, ariaLabel }: {
  value: number | null
  invalid: boolean
  onCommit: (seqNo: number | null) => void
  ariaLabel: string
}) {
  // null = 没在输入，显示当前值
  const [text, setText] = useState<string | null>(null)
  const commit = () => {
    const trimmed = (text ?? '').trim()
    // 清空 = 交回自动推算；不是正整数的一律按清空处理
    onCommit(/^\d{1,2}$/.test(trimmed) && Number(trimmed) >= 1 ? Number(trimmed) : null)
    setText(null)
  }
  return (
    <Input
      size="small"
      variant="filled"
      style={{ width: 56 }}
      inputMode="numeric"
      aria-label={ariaLabel}
      placeholder="自动"
      value={text ?? (value == null ? '' : String(value))}
      status={invalid ? 'error' : undefined}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onPressEnter={(e) => (e.target as HTMLInputElement).blur()}
    />
  )
}

export default function ContractImportSequence({ rows, onSequenced, onManualSeq, importing, onBack, onImport }: Props) {
  const { message } = App.useApp()
  const inputs: ContractImportSequenceInput[] = rows.map((row) => ({
    key: row.id,
    employee_number: row.draft.employee_number!,
    start_date: row.draft.start_date!,
    end_date: row.draft.term_kind === 'open' ? null : row.draft.end_date,
    seq_no: row.seq_manual,
  }))
  // 「重新推算」自增这个数：输入没变也能再请求一次
  const [retryToken, setRetryToken] = useState(0)
  const signature = JSON.stringify([inputs, retryToken])
  const debouncedSignature = useDebounce(signature, 300)
  // 推算完成过的那一次输入；和当前输入不一致 = 正在推算（派生，不在 effect 里同步置 loading）。
  // 按未防抖的输入比：一改动就置灰导入按钮，不等防抖
  const [doneSignature, setDoneSignature] = useState<string | null>(null)
  const loading = doneSignature !== signature
  const requestSeq = useRef(0)

  useEffect(() => {
    const [parsed] = JSON.parse(debouncedSignature) as [ContractImportSequenceInput[], number]
    if (parsed.length === 0) return
    const seq = ++requestSeq.current
    let cancelled = false
    ;(async () => {
      try {
        const r = await sequenceContractImport(parsed)
        if (cancelled || seq !== requestSeq.current) return
        onSequenced(r.data || [])
      } catch (e) {
        if (cancelled || seq !== requestSeq.current) return
        onSequenced(null)
        message.error(e instanceof Error ? e.message : '推算签订次数失败')
      } finally {
        if (!cancelled && seq === requestSeq.current) setDoneSignature(debouncedSignature)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedSignature, onSequenced])

  const failed = rows.some((row) => row.seq_flags.some((flag) => flag.code === 'sequence_failed'))
  const importable = rows.filter((row) => !seqBlocked(row)).length
  const blockedCount = rows.length - importable

  const columns: ColumnsType<ImportRow> = [
    // 员工和合同都是两行（姓名 / 工号、期限 / 文件名）：行高本来就被两行撑开，定宽只按最长的那一行给，
    // 省下的宽度都留给提示。这里认一份合同主要靠人和起止日期，文件名只用来对上是哪个 PDF
    {
      title: '员工', key: 'employee', width: 104,
      render: (_, row) => (
        <div className={styles.cellStack}>
          <span className={styles.cellMain}>{row.employee?.name || '—'}</span>
          <span className={styles.cellCode}>{row.draft.employee_number}</span>
        </div>
      ),
    },
    {
      title: '合同', key: 'contract', width: 196,
      render: (_, row) => (
        <div className={styles.cellStack}>
          <span className={styles.cellPeriod}>{periodText(row)}</span>
          <span className={styles.cellWrap} title={row.filename}>{row.filename}</span>
        </div>
      ),
    },
    {
      title: (
        <Tooltip title="留空 = 按时间线自动推算；带红色提示的在这里直接填数字">
          签订次数
        </Tooltip>
      ),
      key: 'seq', width: 212,
      render: (_, row) => {
        const blocked = seqBlocked(row)
        return (
          <span className={styles.cellLine}>
            <SeqInput
              value={row.seq_manual ?? row.seq_no}
              invalid={blocked}
              ariaLabel={`${row.filename} 的签订次数`}
              onCommit={(seqNo) => onManualSeq(row.id, seqNo)}
            />
            <span className={blocked ? styles.flagErrorText : undefined}>
              {row.seq_no == null ? '不能导入' : blocked ? '待处理' : seqLabel(row.seq_no)}
            </span>
            {row.seq_manual != null && <ToneTag tone="neutral">人工</ToneTag>}
          </span>
        )
      },
    },
    {
      title: '提示', key: 'flags',
      render: (_, row) => (row.seq_flags.length
        ? <ul className={styles.flagList}>{[...row.seq_flags]
            .sort((a, b) => (a.level === b.level ? 0 : a.level === 'error' ? -1 : 1))
            .map((flag, index) => (
              <li
                key={`${flag.code}-${index}`}
                className={`${styles.flagText} ${flag.level === 'error' ? styles.flagErrorText : styles.flagHintText}`}
              >
                {flag.level === 'error' ? <ExclamationCircleFilled /> : <InfoCircleFilled />}
                <span>{flag.text}</span>
              </li>
            ))}
          </ul>
        : <span className={styles.cellMuted}>—</span>),
    },
    {
      title: '导入为', key: 'target', width: 160,
      render: (_, row) => (row.existing_contract ? (
        <div className={styles.cellStack}>
          <span className={styles.cellMain}>
            挂到已有合同
          </span>
          <span className={styles.cellSub}>
            {seqLabel(row.existing_contract.seq_no)} · {row.existing_contract.archive_status === 'archived' ? '替换现有扫描件' : '补上扫描件'}
          </span>
        </div>
      ) : (
        '新建合同'
      )),
    },
  ]

  return (
    <div className="flex flex-col gap-3">
      <Alert
        type="info"
        showIcon
        title="按时间线推算，系统里已有的合同原样保留。橙色提示可照推算结果导入；红色提示要先处理：直接填次数，或返回改员工 / 期限。"
      />
      <Table<ImportRow>
        rowKey="id"
        size="small"
        loading={loading}
        pagination={false}
        columns={columns}
        dataSource={rows}
        tableLayout="fixed"
        // 表格最窄 900：定宽的三列共 668，提示列在任何宽度下都留得住两三行字；再窄才横向滚动
        scroll={{ x: 900, y: 'calc(100vh - 340px)' }}
      />
      <footer className={styles.reviewFoot}>
        <div className="flex gap-2">
          <Button onClick={onBack}>返回核对列表</Button>
          {failed && <Button onClick={() => setRetryToken((token) => token + 1)}>重新推算</Button>}
        </div>
        <div className={styles.toolbarActions}>
          {blockedCount > 0 && (
            <span className={styles.sectionMeta}>另有 {blockedCount} 份处理提示后才能导入</span>
          )}
          <Button type="primary" loading={importing} disabled={loading || importable === 0} onClick={onImport}>
            导入 {importable} 份
          </Button>
        </div>
      </footer>
    </div>
  )
}
