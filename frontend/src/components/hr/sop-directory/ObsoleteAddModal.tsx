'use client'

// 登记过时编号弹窗：粘贴或逐行填写文件编号 → 登记的同时从 SOP 目录和所有岗位上剔除。
// 提交后不直接关：留在弹窗里把结果说清楚（登记了几个、几个本来就在库里、几个目录里没找到）。
// 调用方每打开一次换一个 key，输入内容和结果不会带到下一次。

import { useState } from 'react'
import { App, Button, Input, Modal } from 'antd'
import { addSopObsolete } from '@/actions/hr'
import type { SopObsoleteAddResult, SopDocument } from '@/types/hr/sopDirectory'
import CatalogDocumentPickerModal from './CatalogDocumentPickerModal'
import { splitNumbers } from './helpers'
import styles from './sopDirectory.module.css'

interface Props {
  open: boolean
  onClose: () => void
  onAdded: () => void
}

function NumberList({ title, numbers }: { title: string; numbers: string[] }) {
  if (numbers.length === 0) return null
  return (
    <div>
      <p className={styles.sectionTitle}>{title}（{numbers.length}）</p>
      <ul className={`${styles.cellNum} m-0 pl-5`}>
        {numbers.slice(0, 100).map((number) => <li key={number}>{number}</li>)}
      </ul>
      {numbers.length > 100 && <p className={styles.hint}>其余 {numbers.length - 100} 个未列出</p>}
    </div>
  )
}

export default function ObsoleteAddModal({ open, onClose, onAdded }: Props) {
  const { message } = App.useApp()
  const [text, setText] = useState('')
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [result, setResult] = useState<SopObsoleteAddResult | null>(null)
  // 从目录池勾选：弹窗每打开一次换一个 key，搜索条件和勾选从头上
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerKey, setPickerKey] = useState(0)

  // 从目录池勾选的文件并入编号输入框（去重后追加；重复登记由后端按「已在库里」归类）
  const handlePicked = (documents: SopDocument[]) => {
    const existing = new Set(splitNumbers(text))
    const lines: string[] = []
    let added = 0
    for (const doc of documents) {
      const no = (doc.sop_number || '').trim()
      if (no && !existing.has(no)) {
        existing.add(no)
        lines.push(no)
        added += 1
      }
    }
    if (lines.length > 0) setText((prev) => (prev.trim() ? `${prev.trimEnd()}\n` : '') + lines.join('\n'))
    setPickerOpen(false)
    message.success(
      added ? `已从目录池加入 ${added} 个编号${documents.length - added ? `（${documents.length - added} 个已在输入框里）` : ''}` : '所选编号都已在输入框里',
    )
  }

  const handleAdd = async () => {
    const numbers = splitNumbers(text)
    if (numbers.length === 0) {
      message.warning('请先填写文件编号')
      return
    }
    setSubmitting(true)
    try {
      const res = await addSopObsolete(numbers, reason.trim())
      if (!res.ok) {
        message.error(res.error)
        return
      }
      setResult(res.data)
      if (res.data.registered > 0) onAdded()
    } catch (err) {
      // review 7：请求本身没跑成时不卡加载态
      message.error(err instanceof Error ? err.message : '请求失败，请重试')
    } finally {
      setSubmitting(false)
    }
  }

  const handleClose = () => {
    setResult(null)
    onClose()
  }

  return (
    <Modal
      open={open}
      title="登记过时编号"
      width={620}
      onCancel={handleClose}
      destroyOnHidden
      footer={result ? (
        <Button type="primary" onClick={handleClose}>完成</Button>
      ) : (
        <>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" danger loading={submitting} onClick={() => { void handleAdd() }}>
            登记并剔除
          </Button>
        </>
      )}
    >
      {result ? (
        <div className="flex flex-col gap-3">
          <p className={styles.summary}>
            {result.registered > 0
              ? `已登记 ${result.registered} 个过时编号，从 SOP 目录剔除 ${result.documents.length} 份文件、涉及岗位关联 ${result.items.length} 处。`
              : '没有新登记的编号。'}
          </p>
          <NumberList title="此前已在过时文件库里" numbers={result.already_obsolete} />
          <NumberList
            title="目录里没找到、照样登记（之后上传遇到照样剔除）"
            numbers={result.not_in_directory}
          />
          {result.errors.length > 0 && (
            <div>
              <p className={styles.sectionTitle}>认不出的写法（{result.errors.length}）</p>
              <ul className={`${styles.hint} m-0 pl-5`}>
                {result.errors.map((error) => <li key={error}>{error}</li>)}
              </ul>
            </div>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <div>
            <p className={styles.hint}>
              每行一个文件编号，也可以用逗号、空格分隔；可以带版本号（如 SOP.06.4701.003），按去掉版本号的编号登记；
              也可以点「从目录池勾选」按部门/板块/关键词从 SOP 目录里挑。
            </p>
            <Button size="small" onClick={() => { setPickerKey((n) => n + 1); setPickerOpen(true) }}>
              从目录池勾选
            </Button>
            <Input.TextArea
              aria-label="文件编号"
              rows={6}
              value={text}
              placeholder={'SOP.06.4701.003\nREC.06.4701.002'}
              onChange={(e) => setText(e.target.value)}
            />
          </div>
          <Input
            aria-label="过时说明"
            placeholder="过时说明（选填，如：工艺作废、被新版替代）"
            maxLength={256}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          <p className={styles.hint}>
            登记后，这些编号的文件会立刻从 SOP 目录和所有岗位上移除；之后上传的目录里再出现它们也会被剔除。
            登记错了可以在列表里「移出并恢复」。
          </p>
        </div>
      )}
      <CatalogDocumentPickerModal
        key={`obsolete-picker-${pickerKey}`}
        open={pickerOpen}
        existingDocumentIds={[]}
        onClose={() => setPickerOpen(false)}
        onConfirm={handlePicked}
      />
    </Modal>
  )
}
