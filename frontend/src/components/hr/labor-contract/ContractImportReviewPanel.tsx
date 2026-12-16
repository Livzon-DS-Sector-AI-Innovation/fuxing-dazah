'use client'

// 导入核对里的「一份文件」核对面：左边放大扫描件上识别时读的那两块（封面姓名 / 身份证号、
// 合同期限），右边是识别出来的字段，录入人员对着原件确认或改正后点「确认」。
// 只有员工和期限能改：身份证号只用于匹配员工、不落库，只读展示给人核对。
// 字段是受控输入（不是 antd Form）：值存在导入弹窗的行里，返回列表、切上一份下一份都不丢。

import { useEffect, useRef, useState } from 'react'
import { Button, DatePicker, Input, Radio, Select } from 'antd'
import { CloseCircleFilled, ExclamationCircleFilled, InfoCircleFilled } from '@ant-design/icons'
import dayjs from 'dayjs'
import { fetchContractImportOptions } from '@/actions/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import { draftProblems, idCardChecksumOk } from '@/lib/hr'
import type { ContractImportFlag, ContractImportPerson } from '@/types/hr'
import ContractScanPreview from './ContractScanPreview'
import type { ImportRow } from './contractImportTypes'
import styles from './laborContract.module.css'

export interface ReviewPatch {
  draft?: Partial<ImportRow['draft']>
  employee?: ContractImportPerson | null
  /** 改了员工 / 期限：撤掉与它相关的旧提示（身份证号只读，不会有它的改动） */
  dropFlags?: 'employee' | 'term'
}

interface Props {
  row: ImportRow
  /** 在待核对文件里的位置（从 1 起） */
  position: { index: number; total: number }
  hasPrev: boolean
  hasNext: boolean
  remaining: number
  onBack: () => void
  onPrev: () => void
  onNext: () => void
  onPatch: (patch: ReviewPatch) => void
  onConfirm: () => void
  onRemove: () => void
  /** 识别没做成时可以重试（会盖掉这里已经填的内容） */
  onRetry?: () => void
  retrying: boolean
}

const TERM_OPTIONS = [
  { value: 'fixed', label: '固定期限' },
  { value: 'open', label: '无固定期限' },
]

export default function ContractImportReviewPanel({
  row, position, hasPrev, hasNext, remaining, onBack, onPrev, onNext, onPatch, onConfirm, onRemove,
  onRetry, retrying,
}: Props) {
  // 这一块整体接住焦点：从列表进来、或「确认，下一份」之后换了文件，键盘从核对面里接着走
  //（原来那个按钮已经卸载，不接的话 Tab 会从弹窗最开头重新数）
  const rootRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    rootRef.current?.focus()
  }, [])

  const { draft, recognized } = row
  const problems = draftProblems(draft)
  const blocked = problems.length > 0 || row.flags.some((f) => f.level === 'error')

  // 员工下拉的候选池：先放对上的人和候选人，搜索结果再并进来
  const [pool, setPool] = useState<Record<string, ContractImportPerson>>(() => {
    const initial: Record<string, ContractImportPerson> = {}
    if (row.employee) initial[row.employee.employee_number] = row.employee
    for (const person of row.candidates) initial[person.employee_number] = person
    return initial
  })
  const [searching, setSearching] = useState(false)
  const searchSeq = useRef(0)

  const search = async (keyword: string) => {
    const seq = ++searchSeq.current
    setSearching(true)
    try {
      const r = await fetchContractImportOptions(keyword.trim())
      if (seq !== searchSeq.current) return
      const found = r.data || []
      setPool((prev) => {
        const next = { ...prev }
        for (const person of found) next[person.employee_number] = person
        return next
      })
    } catch {
      // 搜索失败保留下拉里已有的人；不弹提示打断核对
    } finally {
      if (seq === searchSeq.current) setSearching(false)
    }
  }
  const { run: debouncedSearch } = useDebouncedCallback((keyword: string) => void search(keyword), 300)

  // 候选池只在下拉打开时补全（不在这里自动搜）：组件按 row.id 重建，换一份时候选池回到这个人

  const pickEmployee = (employeeNumber: string) => {
    onPatch({ employee: pool[employeeNumber] ?? null, draft: { employee_number: employeeNumber }, dropFlags: 'employee' })
  }

  const nameText = recognized?.name || ''
  const sourceShifted = !!recognized?.sources && Object.values(recognized.sources).some((source) => source !== 'region')

  return (
    <div className={styles.reviewLayout} ref={rootRef} tabIndex={-1}>
      <header className={styles.reviewHead}>
        <Button type="link" className={styles.rowAction} onClick={onBack}>‹ 返回列表</Button>
        <span className={styles.reviewFile} title={row.filename}>{row.filename}</span>
        <span className={styles.sectionMeta}>第 {position.index} / {position.total} 份</span>
      </header>

      <div className={styles.reviewBody}>
        <div className={styles.reviewPreview}>
          <ContractScanPreview
            storageKey={row.storage_key!}
            pageCount={row.page_count}
            regions={recognized?.regions}
          />
        </div>

        <div className={styles.reviewFields}>
          {row.error && (
            <p className={styles.reviewAlert} role="alert">
              <ExclamationCircleFilled /> 识别没做成：{row.error}。请对照左侧扫描件手工填写。
            </p>
          )}
          {row.error && onRetry && (
            <div>
              <Button size="small" loading={retrying} onClick={onRetry}>重新识别</Button>
              <span className={styles.fieldHint}>再识别一次，会盖掉右边已经填的内容</span>
            </div>
          )}

          <label className={styles.fieldLabel} htmlFor={`import-employee-${row.id}`}>员工</label>
          <Select
            id={`import-employee-${row.id}`}
            showSearch
            allowClear
            filterOption={false}
            loading={searching}
            placeholder="搜索姓名 / 工号选择在职员工"
            status={problems.includes('还没有对上员工') ? 'error' : undefined}
            value={draft.employee_number ?? undefined}
            onChange={(v) => { if (v) pickEmployee(v); else onPatch({ employee: null, draft: { employee_number: null }, dropFlags: 'employee' }) }}
            onSearch={debouncedSearch}
            onOpenChange={(open) => { if (open && Object.keys(pool).length <= 1) void search('') }}
            // 下拉打开时才去搜全部在职员工；输入时按关键词搜
            options={Object.values(pool).map((person) => ({
              value: person.employee_number,
              label: `${person.name}（${person.employee_number}，${person.department}）`,
            }))}
            notFoundContent={searching ? '搜索中…' : undefined}
          />
          {nameText && (
            <p className={styles.fieldHint}>
              手写姓名辨认成「{nameText}」，仅供参考；是不是本人以身份证号和这里的员工为准。
            </p>
          )}

          <label className={styles.fieldLabel} htmlFor={`import-id-${row.id}`}>身份证号</label>
          <Input
            id={`import-id-${row.id}`}
            value={row.id_card}
            readOnly
            placeholder="没有识别出身份证号"
            aria-describedby={`import-id-hint-${row.id}`}
          />
          <p id={`import-id-hint-${row.id}`} className={styles.fieldHint}>
            身份证号只用来在员工档案里匹配本人，不写进合同档案，这里不需要修改；
            是不是本人以上边选的员工为准。
          </p>
          {row.id_card && !idCardChecksumOk(row.id_card) && (
            <p className={styles.fieldWarn} role="status">
              <CloseCircleFilled /> 识别出的号码校验位不对，请对照左侧核对是不是本人
            </p>
          )}

          <span className={styles.fieldLabel}>合同期限</span>
          <Radio.Group
            aria-label="合同期限"
            options={TERM_OPTIONS}
            optionType="button"
            buttonStyle="solid"
            value={draft.term_kind}
            onChange={(e) => onPatch({ draft: { term_kind: e.target.value }, dropFlags: 'term' })}
          />
          <div className={styles.inlineFields}>
            <div className={`${styles.field} ${styles.fieldGrow}`}>
              <label className={styles.fieldLabel} htmlFor={`import-start-${row.id}`}>起始日</label>
              <DatePicker
                id={`import-start-${row.id}`}
                style={{ width: '100%' }}
                value={draft.start_date ? dayjs(draft.start_date) : null}
                status={problems.some((p) => p.includes('起始日')) ? 'error' : undefined}
                onChange={(value) => onPatch({
                  draft: { start_date: value ? value.format('YYYY-MM-DD') : null },
                  dropFlags: 'term',
                })}
              />
            </div>
            <div className={`${styles.field} ${styles.fieldGrow}`}>
              <label className={styles.fieldLabel} htmlFor={`import-end-${row.id}`}>到期日</label>
              <DatePicker
                id={`import-end-${row.id}`}
                style={{ width: '100%' }}
                disabled={draft.term_kind === 'open'}
                placeholder={draft.term_kind === 'open' ? '无固定期限' : '按合同上写的填'}
                value={draft.term_kind === 'open' || !draft.end_date ? null : dayjs(draft.end_date)}
                status={draft.term_kind === 'fixed' && problems.some((p) => p.includes('到期日')) ? 'error' : undefined}
                onChange={(value) => onPatch({
                  draft: { end_date: value ? value.format('YYYY-MM-DD') : null },
                  dropFlags: 'term',
                })}
              />
            </div>
          </div>
          {recognized?.years_text && (
            <p className={styles.fieldHint}>合同上写的年限：{recognized.years_text} 年</p>
          )}
          {sourceShifted && (
            <p className={styles.fieldHint}>这份扫描件版式有偏移，识别把握比一般的低，请逐项核对。</p>
          )}

          {problems.map((problem) => (
            <p key={problem} className={styles.reviewAlert} role="alert"><ExclamationCircleFilled /> {problem}</p>
          ))}
          <FlagList flags={row.flags} />

          {!!recognized?.notes?.length && (
            <div className={styles.fieldNotes}>
              <span className={styles.fieldLabel}>识别时拿不准的地方</span>
              <ul className={styles.fieldNoteList}>
                {recognized.notes.map((note) => <li key={note}>{note}</li>)}
              </ul>
            </div>
          )}

          <p className={styles.reviewRemaining}>
            {remaining > 0 ? `确认后还有 ${remaining} 份待核对` : '这是最后一份待核对的文件'}
          </p>
        </div>
      </div>

      <footer className={styles.reviewFoot}>
        <Button danger onClick={onRemove}>移除这份文件</Button>
        <div className={styles.toolbarActions}>
          <Button disabled={!hasPrev} onClick={onPrev}>上一份</Button>
          <Button type="primary" disabled={blocked} onClick={onConfirm}>
            {hasNext ? '确认，下一份' : '确认'}
          </Button>
          <Button type="primary" ghost disabled={!hasNext || blocked} onClick={onNext}>下一份（暂不确认）</Button>
        </div>
      </footer>
    </div>
  )
}

/** 后端给的提示：必须处理的排前面（红），请人确认的在后（橙）；说明文字照原文 */
function FlagList({ flags }: { flags: ContractImportFlag[] }) {
  if (flags.length === 0) return null
  const ordered = [...flags].sort((a, b) => (a.level === b.level ? 0 : a.level === 'error' ? -1 : 1))
  return (
    <ul className={styles.flagList}>
      {ordered.map((flag, index) => (
        <li key={`${flag.code}-${index}`} className={flag.level === 'error' ? styles.flagError : styles.flagHint}>
          {flag.level === 'error' ? <ExclamationCircleFilled /> : <InfoCircleFilled />}
          <span>{flag.text}</span>
        </li>
      ))}
    </ul>
  )
}
