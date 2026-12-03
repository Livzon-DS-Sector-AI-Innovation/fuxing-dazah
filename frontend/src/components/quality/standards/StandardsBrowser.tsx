'use client'

import { useState } from 'react'
import { App, Col, Row } from 'antd'
import { PageHeading } from '@/components/shared/PageHeading'
import { PageGuideButton } from '@/components/quality/shared/PageGuideButton'
import { createStandardDocument, createStandardItem, deleteStandardDocument, deleteStandardItem, fetchStandardDocuments, fetchStandardItems, importStandardDocConfirm, updateStandardDocument, updateStandardItem } from '@/actions/quality'
import { useHasPermission, useQualityMutation, useQualityQuery } from '@/hooks/quality'
import type { StandardDocument, StandardImportDraft, StandardItem } from '@/types/quality'
import { StandardsImportButton } from './StandardsImportButton'
import { StandardsProductList } from './StandardsProductList'
import { StandardsCodeList } from './StandardsCodeList'
import { StandardsDocPanel } from './StandardsDocPanel'
import { StandardDocModal } from './StandardDocModal'
import { StandardItemModal } from './StandardItemModal'
import { TemplateBindModal } from './TemplateBindModal'
import ImportConfirmModal, { type ImportDraftDocument, type ImportDraftItem } from './ImportConfirmModal'

const nameKey = (n: string) => n.replace(/\s+/g, '')
// 文档与项目行的查询 key 都以它为前缀：任一写操作后一起失效重取
const INVALIDATE = [['quality', 'standards']]

/** 产品标准库：产品名称 › 产品代码 › 文件 › SOP 项目行四级浏览与维护。 */
export function StandardsBrowser() {
  const { message } = App.useApp()
  const canManage = useHasPermission('quality:standard:manage')
  const canBindTemplate = useHasPermission('quality:template:manage')
  const [activeProduct, setActiveProduct] = useState<string | undefined>()
  const [activeCode, setActiveCode] = useState<string | undefined>()
  const [activeDocId, setActiveDocId] = useState<string | undefined>()
  const [productSearch, setProductSearch] = useState('')
  const [docModal, setDocModal] = useState<{ open: boolean; doc: StandardDocument | null }>({ open: false, doc: null })
  const [itemModal, setItemModal] = useState<{ open: boolean; item: StandardItem | null }>({ open: false, item: null })
  const [bindDoc, setBindDoc] = useState<StandardDocument | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [importDraft, setImportDraft] = useState<StandardImportDraft | null>(null)
  const [importKey, setImportKey] = useState(0)

  const docsQuery = useQualityQuery(['quality', 'standards', 'documents'], () => fetchStandardDocuments())
  const docs = docsQuery.data?.data ?? []

  // 产品名称去重（忽略空白差异），按中文排序
  const seen = new Map<string, string>()
  for (const d of docs) {
    const k = nameKey(d.product_name)
    if (!seen.has(k)) seen.set(k, d.product_name)
  }
  const products = Array.from(seen.values()).sort((a, b) => a.localeCompare(b, 'zh-CN'))
  const docsOf = (product: string) => docs.filter((d) => nameKey(d.product_name) === nameKey(product))
  const kw = productSearch.trim().toLowerCase()
  const filteredProducts = !kw ? products : products.filter((p) =>
    nameKey(p).toLowerCase().includes(nameKey(kw)) ||
    docsOf(p).some((d) =>
      d.file_no.toLowerCase().includes(kw) ||
      (d.product_code || '').toLowerCase().includes(kw) ||
      (d.product_internal_code || '').toLowerCase().includes(kw),
    ),
  )
  const activeProductName = activeProduct && filteredProducts.includes(activeProduct) ? activeProduct : filteredProducts[0]

  const codeSet = new Set<string>()
  const codes: string[] = []
  for (const d of activeProductName ? docsOf(activeProductName) : []) {
    if (d.product_code && !codeSet.has(d.product_code)) {
      codeSet.add(d.product_code)
      codes.push(d.product_code)
    }
  }
  const codeDocs = activeProductName && activeCode
    ? docsOf(activeProductName).filter((d) => d.product_code === activeCode)
    : []
  const activeCodeName = activeCode && codes.includes(activeCode) ? activeCode : codes[0]
  const activeDoc = codeDocs.find((d) => d.id === activeDocId) || codeDocs[0]
  const activeDocKey = activeDoc?.id

  // key 带文档 id：切换文档时重新取数，不会把上一份文档的项目行显示在当前文档下
  const itemsQuery = useQualityQuery(
    ['quality', 'standards', 'items', activeDocKey],
    () => fetchStandardItems(activeDocKey ?? ''),
    { enabled: !!activeDocKey },
  )

  const createDoc = useQualityMutation((values: Partial<StandardDocument>) => createStandardDocument(values), { successMessage: '标准文档已创建', invalidate: INVALIDATE })
  const updateDoc = useQualityMutation((v: { id: string; values: Partial<StandardDocument> }) => updateStandardDocument(v.id, v.values), { successMessage: '标准文档已更新', invalidate: INVALIDATE })
  const deleteDoc = useQualityMutation((id: string) => deleteStandardDocument(id), { successMessage: '已删除', invalidate: INVALIDATE })
  const createItem = useQualityMutation((v: { docId: string; values: Partial<StandardItem> }) => createStandardItem(v.docId, v.values), { successMessage: '标准行已添加', invalidate: INVALIDATE })
  const updateItem = useQualityMutation((v: { id: string; values: Partial<StandardItem> }) => updateStandardItem(v.id, v.values), { successMessage: '标准行已更新', invalidate: INVALIDATE })
  const deleteItem = useQualityMutation((id: string) => deleteStandardItem(id), { successMessage: '已删除', invalidate: INVALIDATE })
  const confirmImport = useQualityMutation(
    (v: { document: ImportDraftDocument; items: ImportDraftItem[] }) => importStandardDocConfirm(v.document, v.items),
    { successMessage: false, invalidate: INVALIDATE },
  )

  // 搜索直达：命中产品代码/内部代码/文件编号时，直接跳到对应文档（产品只有一个时也能看到效果）
  const handleSearch = (v: string) => {
    setProductSearch(v)
    const k = v.trim().toLowerCase()
    if (!k) return
    for (const d of docs) {
      if ((d.product_code || '').toLowerCase().includes(k)
        || (d.product_internal_code || '').toLowerCase().includes(k)) {
        setActiveProduct(d.product_name)
        setActiveCode(d.product_code || undefined)
        setActiveDocId(d.id)
        return
      }
    }
    for (const d of docs) {
      if (d.file_no.toLowerCase().includes(k)) {
        setActiveProduct(d.product_name)
        setActiveCode(d.product_code || undefined)
        setActiveDocId(d.id)
        return
      }
    }
  }

  const selectProduct = (p: string) => {
    setActiveProduct(p)
    const ds = docsOf(p)
    setActiveCode(ds[0]?.product_code || undefined)
    setActiveDocId(ds[0]?.id)
  }

  const selectCode = (c: string) => {
    setActiveCode(c)
    setActiveDocId(codeDocs.find((d) => d.product_code === c)?.id)
  }

  const closeDocModal = () => setDocModal({ open: false, doc: null })
  const closeItemModal = () => setItemModal({ open: false, item: null })

  // 供弹窗 onSave 调用：成功才关弹窗，失败抛错由 mutation 弹提示、弹窗保持打开
  const handleDocSave = async (values: Partial<StandardDocument>) => {
    const editing = docModal.doc
    if (editing) {
      await updateDoc.mutateAsync({ id: editing.id, values })
    } else {
      const res = await createDoc.mutateAsync(values)
      setActiveCode(values.product_code || undefined)
      setActiveDocId(res.data.id)
    }
    closeDocModal()
  }

  const handleItemSave = async (values: Partial<StandardItem>) => {
    const editing = itemModal.item
    if (editing) {
      await updateItem.mutateAsync({ id: editing.id, values })
    } else {
      if (!activeDoc) return
      await createItem.mutateAsync({ docId: activeDoc.id, values })
    }
    closeItemModal()
  }

  const handleImportConfirm = async (document: ImportDraftDocument, draftItems: ImportDraftItem[]) => {
    const res = await confirmImport.mutateAsync({ document, items: draftItems })
    message.success(res.message || '导入完成')
    setImportOpen(false)
    setImportDraft(null)
    setActiveProduct(document.product_name)
    setActiveCode(document.product_code || undefined)
    // 等文档列表重取完再定位到新导入的文件
    const fresh = await docsQuery.refetch()
    setActiveDocId(fresh.data?.data?.find((d) => d.file_no === document.file_no)?.id)
  }

  const openImport = (draft: StandardImportDraft) => {
    setImportDraft(draft)
    setImportKey((k) => k + 1)
    setImportOpen(true)
  }

  return (
    // 「导入标准文档」要和下面的浏览区共享状态，所以这一页的页头在客户端组件里渲染（与 qa 模块同款）
    <div>
      <PageHeading
        title="产品标准"
        subtitle="产品名称 › 产品代码 › 文件 › SOP 项目行；支持导入标准文档并绑定 COA 模板。"
        actions={<><StandardsImportButton onDraft={openImport} /><PageGuideButton /></>}
      />
      <Row gutter={12}>
        <Col xs={24} lg={5}>
          <StandardsProductList
            products={filteredProducts}
            total={products.length}
            countOf={(p) => docsOf(p).length}
            active={activeProductName}
            search={productSearch}
            onSearchChange={setProductSearch}
            onSearch={handleSearch}
            onSelect={selectProduct}
          />
        </Col>
        <Col xs={24} lg={5}>
          <StandardsCodeList
            productName={activeProductName}
            codes={codes}
            countOf={(c) => docsOf(activeProductName ?? '').filter((d) => d.product_code === c).length}
            active={activeCodeName}
            onSelect={selectCode}
          />
        </Col>
        <Col xs={24} lg={14}>
          <StandardsDocPanel
            docs={codeDocs}
            activeDocId={activeDocId}
            onSelectDoc={setActiveDocId}
            doc={activeDoc}
            items={itemsQuery.data?.data ?? []}
            itemsLoading={itemsQuery.isLoading}
            canManage={canManage}
            canBindTemplate={canBindTemplate}
            onEditDoc={(d) => setDocModal({ open: true, doc: d })}
            onDeleteDoc={(id) => {
              deleteDoc.mutate(id, { onSuccess: () => { if (activeDocId === id) setActiveDocId(undefined) } })
            }}
            onBindTemplate={setBindDoc}
            onAddItem={() => setItemModal({ open: true, item: null })}
            onEditItem={(it) => setItemModal({ open: true, item: it })}
            onDeleteItem={(id) => { deleteItem.mutate(id) }}
          />
        </Col>
      </Row>

      <ImportConfirmModal
        key={importKey}
        open={importOpen}
        draft={importDraft}
        confirming={confirmImport.isPending}
        onCancel={() => { setImportOpen(false); setImportDraft(null) }}
        onConfirm={(document, items) => { void handleImportConfirm(document, items).catch(() => { /* 提示已由 mutation 弹出 */ }) }}
      />

      <StandardDocModal
        open={docModal.open}
        doc={docModal.doc}
        defaultProductName={activeProductName}
        defaultProductCode={activeCodeName}
        onCancel={closeDocModal}
        onSave={handleDocSave}
      />

      <StandardItemModal
        open={itemModal.open}
        item={itemModal.item}
        onCancel={closeItemModal}
        onSave={handleItemSave}
      />

      <TemplateBindModal key={bindDoc?.id ?? 'closed'} doc={bindDoc} onClose={() => setBindDoc(null)} />
    </div>
  )
}
