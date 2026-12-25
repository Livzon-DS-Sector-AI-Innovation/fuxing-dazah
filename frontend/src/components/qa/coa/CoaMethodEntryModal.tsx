'use client'

import { useId, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { App, Button, Input, Modal, Spin, Table } from 'antd'
import type { InputRef } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ExclamationCircleFilled, InboxOutlined } from '@ant-design/icons'
import { fetchCoaMethodItems, submitCoaMethodValues } from '@/lib/api/qa'
import type { CoaMethodRow } from '@/types/qa'
import { useSettledInput } from './CoaLimitFlag'
import {
  CoaResultInput,
  draftToValueInput,
  emptyResultDraft,
  toResultDraft,
} from './CoaResultInput'
import type { CoaResultDraft } from './CoaResultInput'
import { checkSpecLimit, limitCountsText, specLimitOf } from './coaSpecLimit'
import pageStyles from './CoaIssuancePage.module.css'
import styles from './CoaMethodEntryModal.module.css'

/** 表里的一行：合并行 + 给越界判定用的标准要求（各模板的写法并列成一句）。 */
interface EntryRow extends CoaMethodRow {
  spec_text: string | null
}

/** 越界计数，口径同 coaSpecLimit.collectLimitHits：合并行按最严的限度判。 */
function limitCounts(rows: EntryRow[], draftOf: (row: EntryRow) => CoaResultDraft) {
  let overs = 0
  let possible = 0
  for (const row of rows) {
    const limit = specLimitOf(row)
    const draft = draftOf(row)
    const hit =
      limit && draft.raw.trim()
        ? checkSpecLimit(limit, { num: draft.num, text: draft.raw }, row.unit)
        : null
    if (!hit) continue
    if (hit.certainty === 'definite') overs += 1
    else possible += 1
  }
  return { overs, possible }
}

/**
 * 按检验方法录入结果：检验员给批号和检验方法 SOP 号，系统列出这个批次里按它检验的项目，
 * 填一次写进该批次所有含这些项目的登记记录。
 *
 * 检验员不知道结果会进哪份 COA，所以这里没有「选模板」这一步；取而代之的是一行去向
 * （将写入哪几个模板）。批号下没有挂这个方法的项目时，空态直接指出下一步该谁做什么。
 */
export function CoaMethodEntryModal({
  batchNo,
  productLabel,
  onClose,
  onSaved,
}: {
  /** 批号：这批结果的归属，也是找到登记记录的唯一线索 */
  batchNo: string
  /** 品种展示名（「HAF 盐酸万古霉素」），只作身份提示 */
  productLabel?: string
  onClose: () => void
  /** 保存成功后：检索结果与台账的结果进度都变了，要刷新 */
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const methodInputId = useId()
  const inputRef = useRef<InputRef>(null)
  const [draft, setDraft] = useState('')
  // 提交词与输入框分开：改输入不触发查询，回车/点查询才查
  const [submitted, setSubmitted] = useState('')
  // 结果编辑覆盖层：行的 code → 草稿（没改过的行由已有值派生，不镜像进 state）
  const [overrides, setOverrides] = useState<Record<string, CoaResultDraft>>({})
  const [saving, setSaving] = useState(false)
  const settling = useSettledInput()

  const itemsQuery = useQuery({
    queryKey: ['qa', 'coa', 'method-items', batchNo, submitted],
    queryFn: () => fetchCoaMethodItems(batchNo, submitted),
    enabled: submitted.length > 0,
  })
  const data = itemsQuery.data
  const rows = useMemo<EntryRow[]>(
    () =>
      (data?.rows ?? []).map((row) => ({
        ...row,
        spec_text: row.spec_texts.join(' / ') || null,
      })),
    [data],
  )

  const draftOf = (row: EntryRow): CoaResultDraft =>
    overrides[row.code] ??
    (row.current ? toResultDraft(row.current) : emptyResultDraft(row.value_type))
  const filled = rows.filter((row) => draftOf(row).raw.trim() !== '').length

  const runSearch = (value: string) => {
    const keyword = value.trim()
    if (keyword !== submitted) {
      setOverrides({})
      settling.settle()
    }
    setDraft(keyword)
    setSubmitted(keyword)
  }

  const handleSave = async () => {
    const values = rows.flatMap((row) => {
      const input = draftToValueInput(row.code, draftOf(row))
      return input
        ? [{ code: row.code, value_num: input.value_num, value_text: input.value_text }]
        : []
    })
    if (values.length === 0) {
      message.warning('还没有填写任何结果')
      return
    }
    // 越界只提醒不拦：存完了再点名有几项超出标准限度
    const tally = limitCountsText(limitCounts(rows, draftOf))
    setSaving(true)
    try {
      const result = await submitCoaMethodValues({
        batch_no: batchNo,
        method: submitted,
        values,
      })
      const done = `已写入 ${result.reports} 个模板的 ${values.length} 项结果`
      if (tally) message.warning(`${done}，${tally}`)
      else message.success(done)
      onSaved()
      onClose()
    } catch (error) {
      message.error(error instanceof Error ? error.message : '提交失败，请稍后重试')
    } finally {
      setSaving(false)
    }
  }

  const columns: ColumnsType<EntryRow> = [
    {
      title: '#',
      key: 'index',
      width: 44,
      render: (_value, _row, index) => (
        <span className={pageStyles.sheetIndex}>{index + 1}</span>
      ),
    },
    {
      title: '检测项目',
      key: 'item',
      render: (_value, row) => <span className={pageStyles.entryName}>{row.name_cn}</span>,
    },
    {
      title: '标准要求',
      key: 'spec',
      render: (_value, row) =>
        row.spec_text ? (
          <span className={pageStyles.entrySpec} title={row.spec_text}>
            {row.spec_text}
          </span>
        ) : (
          <span className={pageStyles.emptyCell}>—</span>
        ),
    },
    {
      title: '结果',
      key: 'value',
      width: 272,
      render: (_value, row) => (
        <CoaResultInput
          itemKey={row.code}
          label={row.name_cn}
          draft={draftOf(row)}
          unit={row.unit}
          limit={specLimitOf(row)}
          specText={row.spec_text}
          disabled={saving}
          settled={row.code !== settling.unsettledId}
          onBlur={settling.settle}
          onChange={(next) => {
            settling.markUnsettled(row.code)
            setOverrides((current) => ({ ...current, [row.code]: next }))
          }}
        />
      ),
    },
  ]

  const fetching = itemsQuery.isFetching && submitted.length > 0
  const failed = itemsQuery.isError && submitted.length > 0 && !data
  const templates = data?.reports.map((report) => report.standard?.code ?? '') ?? []
  const destinations = templates.filter(Boolean).join('、')

  return (
    <Modal
      title="录入检验结果"
      open
      width={760}
      centered
      className={pageStyles.entryModal}
      onCancel={onClose}
      afterOpenChange={(open) => {
        if (open) inputRef.current?.focus()
      }}
      footer={[
        <Button key="cancel" disabled={saving} onClick={onClose}>
          取消
        </Button>,
        <Button
          key="save"
          type="primary"
          loading={saving}
          disabled={rows.length === 0}
          onClick={() => void handleSave()}
        >
          保存
        </Button>,
      ]}
    >
      <div className={styles.body}>
        <p className={styles.identity}>
          批号 <b>{batchNo}</b>
          {productLabel && <span className={styles.product}>{productLabel}</span>}
        </p>

        <div className={styles.searchRow}>
          <label className={styles.label} htmlFor={methodInputId}>
            检验方法 SOP 号
          </label>
          <div className={styles.field}>
            <Input.Search
              id={methodInputId}
              ref={inputRef}
              value={draft}
              placeholder="如 5246 或 SOP.03.5246"
              maxLength={32}
              allowClear
              disabled={saving}
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              enterButton={
                <Button type="primary" autoInsertSpace={false} disabled={saving}>
                  查询
                </Button>
              }
              loading={fetching}
              onChange={(event) => setDraft(event.target.value)}
              onSearch={runSearch}
            />
          </div>
          <p className={styles.hint}>
            填这个方法测出来的结果，不用选模板：这个批次里按它检验的项目都会列在下面。
          </p>
        </div>

        {failed && (
          <div className={styles.stateRow} role="alert">
            <ExclamationCircleFilled className={styles.stateErrorIcon} />
            <span>
              {itemsQuery.error instanceof Error
                ? itemsQuery.error.message
                : '查找失败'}
            </span>
            <Button size="small" onClick={() => void itemsQuery.refetch()}>
              重试
            </Button>
          </div>
        )}

        {fetching && !data && (
          <div className={styles.stateRow}>
            <Spin size="small" />
            <span>正在查找按检验方法 {submitted} 检验的项目…</span>
          </div>
        )}

        {data && rows.length === 0 && (
          <div className={styles.empty}>
            <InboxOutlined className={styles.emptyIcon} />
            <div>
              <p className={styles.emptyTitle}>
                这个批次的模板里没有挂检验方法 {submitted} 的项目
              </p>
              <p className={styles.emptyHint}>
                多半是模板还没保存检验方法：请 QA 在客户标准配置的「检测项目」里点「AI
                填入」并保存，然后再来录入。
              </p>
            </div>
          </div>
        )}

        {data && rows.length > 0 && (
          <>
            <p className={styles.destination} role="status">
              将写入 <b>{data.reports.length}</b> 个模板{destinations && `：${destinations}`}
            </p>
            <div className={styles.sheetArea}>
              <section className={styles.sheet}>
                <div className={pageStyles.entryHead}>
                  <h3 className={pageStyles.entryTitle}>检验结果</h3>
                  <span className={pageStyles.sheetMeta}>
                    已填 {filled} / {rows.length}
                  </span>
                </div>
                <div
                  className={`${pageStyles.sheetScroll} ${styles.scroll}`}
                  data-coa-result-scope
                >
                  <Table<EntryRow>
                    rowKey="code"
                    size="small"
                    className={pageStyles.sheetTable}
                    dataSource={rows}
                    pagination={false}
                    tableLayout="fixed"
                    columns={columns}
                  />
                </div>
              </section>
            </div>
          </>
        )}
      </div>
    </Modal>
  )
}
