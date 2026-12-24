'use client'

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Select } from 'antd'
import { EditOutlined } from '@ant-design/icons'
import { actionError } from '@/components/qa/deviation/shared'
import { replaceCoaStandardItems, updateCoaStandard } from '@/actions/qa'
import {
  alignCoaStandardSpecMethods,
  fetchCoaSpecDocuments,
  fetchCoaStandardSpecMethods,
  saveCoaStandardSpecMethods,
} from '@/lib/api/qa'
import type { CoaItemInput, CoaSpecMethodsSave, CoaStandard } from '@/types/qa'
import type { CoaItemRow } from './CoaItemsEditTable'
import { CoaStandardItemsEditor } from './CoaStandardItemsEditor'
import { specNoMatchNotice } from './coaSpecMatchNotice'
import {
  alignSummary,
  changedCount,
  draftFromProposal,
  draftFromStored,
  filledCount,
  savePayload,
  type SpecMethodsDraft,
} from './coaSpecMethodsModel'
import tableStyles from './CoaDataTable.module.css'
import styles from './CoaStandardItemsSection.module.css'

/** 定到了质量标准、但拿不到检验项目时的一句话引导：告诉人下一步去哪里补，而不是只说「没有」。
 *  自动匹配没定到的情况见 coaSpecMatchNotice（按候选情况分几种说法）。 */
const REASON_TEXT = {
  manual_missing: '手工指定的质量标准已被删除，请重新选择。',
  no_current_version: '这份质量标准还没有设当前版本：先到标准文件台账里把现行版本设好。',
  no_structured_data:
    '这份质量标准的当前版本还没有检验项目：到标准文件台账用「AI 导入」导入它，才能在这里对齐检验方法。',
} as const

/**
 * 标准详情的「检测项目」区块：一张表读完全部项目，连同每个项目对应的检验方法 SOP 号。
 *
 * 检验方法存在每个项目上：点「AI 填入」按质量标准对齐一次（先按项目名对，对不上的交给模型），
 * 核对后保存；之后打开直接读，不再调模型。也可以不跑 AI，点「编辑方法」手填。
 * 填检验方法和「编辑项目」互斥：前者在编辑时后者藏起来，两份草稿不同时改。
 */
export function CoaStandardItemsSection({
  standard,
  canManage,
  onSaved,
}: {
  standard: CoaStandard
  canManage: boolean
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const items = standard.items ?? []
  const [savingItems, setSavingItems] = useState(false)
  // 「编辑项目」开着：检验方法这边的入口收起来，两份草稿不同时改
  const [itemsEditing, setItemsEditing] = useState(false)
  // null = 没在编辑检验方法，表格显示已保存的值
  const [draft, setDraft] = useState<SpecMethodsDraft | null>(null)

  const methodsQuery = useQuery({
    queryKey: ['qa', 'coa', 'spec-methods', standard.id],
    queryFn: () => fetchCoaStandardSpecMethods(standard.id),
  })
  const documentsQuery = useQuery({
    queryKey: ['qa', 'coa', 'spec-documents'],
    queryFn: fetchCoaSpecDocuments,
    enabled: canManage,
  })
  const [savingLink, setSavingLink] = useState(false)

  const saveItems = async (next: CoaItemInput[]) => {
    setSavingItems(true)
    try {
      const result = await replaceCoaStandardItems(standard.id, next)
      if (!result.success) {
        message.error(actionError(result))
        return false
      }
      message.success(`已保存 ${next.length} 个项目`)
      onSaved()
      return true
    } finally {
      setSavingItems(false)
    }
  }

  const pick = async (documentId: string | null) => {
    setSavingLink(true)
    try {
      const result = await updateCoaStandard(standard.id, { spec_document_id: documentId })
      if (!result.success) {
        message.error(actionError(result))
        return
      }
      message.success(documentId ? '已指定质量标准' : '已清除手工指定，改回按编号自动匹配')
      await queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
      onSaved()
    } finally {
      setSavingLink(false)
    }
  }

  const alignMutation = useMutation({
    mutationFn: () => alignCoaStandardSpecMethods(standard.id),
    onSuccess: (proposal) => {
      setDraft(draftFromProposal(proposal))
      message.success(`${alignSummary(proposal)}。核对后点「保存」`)
    },
    onError: (error: Error) => {
      message.error(error.message)
    },
  })
  const saveMutation = useMutation({
    mutationFn: (payload: CoaSpecMethodsSave) =>
      saveCoaStandardSpecMethods(standard.id, payload),
    onSuccess: async () => {
      // 等详情重新取回再退出编辑：否则表格会先闪一下保存前的旧编号
      await queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
      message.success('检验方法已保存')
      setDraft(null)
      onSaved()
    },
    onError: (error: Error) => {
      message.error(error.message)
    },
  })

  const methods = methodsQuery.data
  const specDocument = methods?.spec_document
  const manual = Boolean(standard.spec_document_id)
  const autoMatched = !manual && specDocument?.matched_by === 'auto'
  const reasonText = methods?.reason
    ? methods.reason === 'no_match'
      ? specNoMatchNotice(standard.code, methods.candidates.map((candidate) => candidate.document_no))
      : REASON_TEXT[methods.reason]
    : null
  // 有 reason = 没有可对齐的质量标准（没定到 / 没现行版本 / 没检验项目）
  const noSpec = Boolean(methods?.reason)
  // 读态的编号按 id 查详情里的实时值：表格里的行是挂载时拍的快照，保存检验方法不会重挂载
  const savedCodes = new Map(items.map((item) => [item.id, item.method_codes]))
  const savedCount = filledCount(
    Object.fromEntries(items.map((item) => [item.id, item.method_codes ?? []])),
  )
  // 编辑检验方法时，表头和这一列显示的是草稿里的数，不是已保存的
  const filled = draft ? filledCount(draft.codes) : savedCount
  const codeOptions = (methods?.method_codes ?? []).map((code) => ({ value: code, label: code }))
  const changes = draft ? changedCount(draft, items) : 0
  const saving = alignMutation.isPending || saveMutation.isPending || savingLink
  // AI 填入的草稿整批提交；手工编辑的要有改动才能保存
  const canSave = draft !== null && (draft.whole || changes > 0)

  const documents = documentsQuery.data ?? []
  const specOptions = documents.map((document) => ({
    value: document.id,
    label: `${document.document_no} · ${document.title} · ${document.current_version_label ?? '无当前版本'}${document.has_structured_data ? '' : '（未导入结构）'}`,
  }))
  const startEdit = () =>
    setDraft(draftFromStored(items, methods?.method_spec_version_id ?? null))
  const setCodes = (itemId: string, codes: string[]) =>
    setDraft((current) =>
      current ? { ...current, codes: { ...current.codes, [itemId]: codes } } : current,
    )

  const renderMethod = (row: CoaItemRow) => {
    const itemId = row.id
    if (draft && itemId) {
      const note = draft.notes?.[itemId]
      return (
        <div className={styles.stack}>
          <Select<string[]>
            mode="tags"
            size="small"
            aria-label={`${row.name_cn} 的检验方法 SOP 号`}
            style={{ width: '100%' }}
            value={draft.codes[itemId] ?? []}
            options={codeOptions}
            tokenSeparators={[',', '，', ';', '；', ' ']}
            onChange={(codes) => setCodes(itemId, codes)}
          />
          {note && (
            // 说清这个编号是按什么对出来的，核对方便
            <div className={styles.note}>
              {note.source === 'name' ? '按项目名对上' : 'AI 对上'}：
              {note.spec_names.join('、') || '质量标准里这几行没有编号'}
            </div>
          )}
        </div>
      )
    }
    const codes = itemId ? savedCodes.get(itemId) : undefined
    if (!codes) return <span className={tableStyles.empty}>—</span>
    if (codes.length === 0) return <span className={styles.none}>质量标准里没有</span>
    return (
      <div className={styles.codes}>
        {codes.map((code) => (
          <span key={code} className={styles.method}>
            {code}
          </span>
        ))}
      </div>
    )
  }

  const specLabel = specDocument
    ? `${specDocument.document_no} 现行版本 ${specDocument.version_label ?? '—'}`
    : null
  const draftText = draft?.whole
    ? 'AI 填入的结果还没保存'
    : changes > 0
      ? `${changes} 项的检验方法改了还没保存`
      : '还没有改动'
  const lead =
    canManage || (specLabel && !noSpec) ? (
      <div className={styles.lead}>
        {methodsQuery.isError && (
          <Alert
            type="error"
            showIcon
            className={styles.notice}
            title="检验方法加载失败"
            action={
              <Button size="small" onClick={() => void methodsQuery.refetch()}>
                重试
              </Button>
            }
          />
        )}
        {reasonText && <Alert type="info" showIcon className={styles.notice} title={reasonText} />}
        {methods?.stale && (
          <Alert
            type="warning"
            showIcon
            className={styles.notice}
            title={`质量标准的现行版本已更新：这批检验方法是按版本 ${methods.method_spec_version_label} 填的，需要的话重新点「AI 填入」`}
          />
        )}
        <div className={`${styles.methodsBar}${draft ? ` ${styles.methodsBarEditing}` : ''}`}>
          <span className={styles.label}>检验方法依据</span>
          {draft ? (
            <>
              {specLabel && <span className={styles.spec}>{specLabel}</span>}
              <span className={styles.dirty}>{draftText}</span>
              <div className={styles.actions}>
                <Button
                  size="small"
                  autoInsertSpace={false}
                  disabled={saveMutation.isPending}
                  onClick={() => setDraft(null)}
                >
                  放弃
                </Button>
                <Button
                  size="small"
                  type="primary"
                  loading={saveMutation.isPending}
                  disabled={!canSave}
                  onClick={() => draft && saveMutation.mutate(savePayload(draft, items))}
                >
                  保存
                </Button>
              </div>
            </>
          ) : canManage ? (
            <>
              <Select
                aria-label="检验方法依据的质量标准"
                size="small"
                className={styles.picker}
                showSearch={{ optionFilterProp: 'label' }}
                allowClear={manual}
                loading={documentsQuery.isLoading}
                disabled={saving || itemsEditing}
                value={standard.spec_document_id ?? (autoMatched ? specDocument.id : undefined)}
                placeholder={noSpec ? '未对上质量标准，点此选择' : '选择质量标准'}
                options={specOptions}
                // 选中后只显示编号和版本（下拉列表里才是全名），这一行放得下
                labelRender={({ value }) =>
                  documents.find((document) => document.id === value)?.document_no ?? String(value)
                }
                onChange={(value) => void pick(value ?? null)}
              />
              {autoMatched && <span className={styles.autoMatched}>按编号自动匹配</span>}
              {savingLink && <span className={styles.autoMatched}>保存中…</span>}
              <div className={styles.actions}>
                <Button
                  size="small"
                  icon={<EditOutlined />}
                  disabled={
                    saving || !methodsQuery.isSuccess || itemsEditing || items.length === 0
                  }
                  onClick={startEdit}
                >
                  编辑方法
                </Button>
                <Button
                  size="small"
                  loading={alignMutation.isPending}
                  disabled={
                    noSpec ||
                    saveMutation.isPending ||
                    savingLink ||
                    itemsEditing ||
                    items.length === 0
                  }
                  onClick={() => alignMutation.mutate()}
                >
                  {alignMutation.isPending ? 'AI 填入中…' : savedCount > 0 ? '重新 AI 填入' : 'AI 填入'}
                </Button>
              </div>
            </>
          ) : (
            specLabel && <span className={styles.spec}>{specLabel}</span>
          )}
        </div>
      </div>
    ) : null

  return (
    <CoaStandardItemsEditor
      initialItems={items}
      canManage={canManage}
      saving={savingItems}
      title="检测项目"
      hint={`共 ${items.length} 项，顺序即 COA 报告顺序 · ${filled} 项有检验方法`}
      onSave={saveItems}
      onEditingChange={setItemsEditing}
      lead={lead}
      lockEditing={draft !== null}
      editDisabled={saving}
      extraColumn={{
        title: '检验方法 SOP 号',
        // 读态放得下一个编号就好（再宽会让「编辑项目」态在 1440 宽屏下出横向滚动）；
        // 填入时格子里是带删除键的下拉框，窄了编号会被截成「SOP.03…」
        width: draft ? 176 : 150,
        render: renderMethod,
      }}
    />
  )
}
