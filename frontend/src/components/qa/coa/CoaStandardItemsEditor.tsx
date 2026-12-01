'use client'

import { useEffect, useState } from 'react'
import { App, Button } from 'antd'
import { EditOutlined, PlusOutlined } from '@ant-design/icons'
import type { CoaItemInput, CoaStandardItem } from '@/types/qa'
import {
  CoaItemsEditTable,
  standardItemsToRows,
  toItemRow,
  rowsToItemPayload,
  validateItemRows,
  type CoaItemRow,
} from './CoaItemsEditTable'
import styles from './CoaStandardItemsEditor.module.css'

/**
 * 标准项目编辑器：默认只读（一屏读完 32 项标准要求），点「编辑项目」才展开成表单。
 *
 * 读态与编辑态共用一张表：`editable` 决定单元格是文本还是输入框，
 * 所以两种形态的列宽、顺序、分组完全一致，切换时不会跳版。
 * 父组件用 key=standardId 重挂载来重置初始快照。
 */
export function CoaStandardItemsEditor({
  initialItems,
  saving,
  canManage,
  title,
  hint,
  onSave,
}: {
  initialItems: CoaStandardItem[]
  saving: boolean
  canManage: boolean
  /** 区块标题：与说明、「编辑项目」同一行，避免标题/说明/按钮各占一行 */
  title?: string
  /** 读态工具条里的区块说明（数量/顺序），点「编辑项目」前是唯一一行辅助文字 */
  hint?: string
  onSave: (items: CoaItemInput[]) => Promise<boolean>
}) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<CoaItemRow[]>(() => standardItemsToRows(initialItems))
  const [editing, setEditing] = useState(false)
  const [dirty, setDirty] = useState(false)
  // 最近一次新增的行：表格挂载该行时聚焦中文名输入框（聚焦即滚动定位，长列表不用手动找新行）
  const [focusRowKey, setFocusRowKey] = useState<string | null>(null)

  // 编辑中的改动只在本组件内存里：刷新/关页面先问一句，切模板由页面级 key 重挂载兜底
  useEffect(() => {
    if (!editing || !dirty) return
    const guard = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', guard)
    return () => window.removeEventListener('beforeunload', guard)
  }, [editing, dirty])

  const touch = (next: CoaItemRow[]) => {
    setRows(next)
    setDirty(true)
  }

  const startEditing = () => {
    setRows(standardItemsToRows(initialItems))
    setDirty(false)
    setEditing(true)
  }

  const cancelEditing = () => {
    setRows(standardItemsToRows(initialItems))
    setDirty(false)
    setEditing(false)
    setFocusRowKey(null)
  }

  const handleAddRow = () => {
    const row = toItemRow({ name_cn: '', value_type: 'text' })
    touch([...rows, row])
    setFocusRowKey(row.key)
  }

  const handleSave = async () => {
    const problem = validateItemRows(rows)
    if (problem) {
      message.warning(problem)
      return
    }
    if (await onSave(rowsToItemPayload(rows))) {
      setDirty(false)
      setEditing(false)
    }
  }

  return (
    // content-visibility 的 containment 边界：单元格输入突变只重排本区域，
    // 不引发整页 reflow（数据网格 INP 优化，不支持时优雅降级为普通渲染）
    <div
      style={{
        contentVisibility: 'auto',
        containIntrinsicSize: 'auto 1200px auto 520px',
      }}
    >
      <div className={styles.header}>
        {title && <h3 className={styles.title}>{title}</h3>}
        {editing ? (
          <>
            {dirty && <span className={styles.dirty}>有未保存的修改</span>}
            <div className={styles.actions}>
              <Button size="small" icon={<PlusOutlined />} onClick={handleAddRow}>
                新增项目
              </Button>
              <Button size="small" autoInsertSpace={false} onClick={cancelEditing} disabled={saving}>
                取消
              </Button>
              <Button
                size="small"
                type="primary"
                loading={saving}
                disabled={!dirty}
                onClick={() => void handleSave()}
              >
                保存项目
              </Button>
            </div>
          </>
        ) : (
          <>
            {hint && <span className={styles.hint}>{hint}</span>}
            {canManage && (
              <div className={styles.actions}>
                <Button size="small" icon={<EditOutlined />} onClick={startEditing}>
                  编辑项目
                </Button>
              </div>
            )}
          </>
        )}
      </div>
      <CoaItemsEditTable
        rows={rows}
        onChange={touch}
        editable={canManage && editing}
        // 读态交给页面单轴滚动（表头 sticky），编辑态才在自己体内滚，别让页面滚走工具条
        scrollY={canManage && editing ? 460 : false}
        focusRowKey={focusRowKey}
      />
    </div>
  )
}
