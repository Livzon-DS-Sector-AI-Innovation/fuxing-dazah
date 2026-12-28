'use client'

// 培训人员名单「调整顺序」抽屉：整个部门的人员一屏拖拽排序（不受名单页 20 行分页、
// 搜索、列头筛选影响——调的是部门这个整体的顺序）。保存的是整部门快照，名单页、
// 下载名单、员工花名册、个人培训登记表导出同序；「恢复默认排序」回到职位自动序
//（报表用职级 → 小组聚拢 → 组长在前）。拖拽用原生 HTML5 DnD（与 HR 驾驶舱卡片
// 排序同款，不引新依赖）。父组件条件挂载（{open && <Drawer/>}），挂载即「打开
// 事件」、卸载即关闭，拖拽状态每次打开都是干净的。

import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, App, Button, Drawer, Popconfirm, Spin } from 'antd'
import { HolderOutlined } from '@ant-design/icons'
import { fetchAllTrainingRoster, reorderTrainingRoster } from '@/actions/hr'
import { useUnsavedConfirm } from '@/hooks/hr'
import type { TrainingRosterRow } from '@/actions/hr/employeeSync'

interface RosterOrderDrawerProps {
  /** 部门页签的体现部门（「未分类」页签传「未分类」） */
  department: string
  onClose: () => void
  /** 保存 / 恢复默认后刷新名单页表格（导出取的是同一条查询，不需要单独刷） */
  onChanged: () => void
}

function errText(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

export default function RosterOrderDrawer({ department, onClose, onChanged }: RosterOrderDrawerProps) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<TrainingRosterRow[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [resetting, setResetting] = useState(false)
  const [dragIndex, setDragIndex] = useState<number | null>(null)
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null)
  const [dirty, setDirty] = useState(false)
  const loadSeqRef = useRef(0)

  const loadRows = useCallback(async (): Promise<void> => {
    const seq = ++loadSeqRef.current
    const { data } = await fetchAllTrainingRoster({ department })
    if (seq !== loadSeqRef.current) return // 过期响应：抽屉已在重新加载（恢复默认后）
    setRows(data)
    setDirty(false)
  }, [department])

  // 打开（挂载）时取整部门名单；「恢复默认排序」复用同一加载器刷新抽屉内容
  useEffect(() => {
    let cancelled = false
    loadRows().catch((err: unknown) => {
      if (!cancelled) setLoadError(errText(err, '加载名单失败'))
    })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 挂载时取一次；department 随挂载确定
  }, [])

  const guardClose = useUnsavedConfirm(dirty, onClose, {
    content: '拖好的顺序还没保存，关闭后本次调整会丢失。',
  })

  const onDragOver = (e: React.DragEvent, idx: number) => {
    e.preventDefault()
    setDragOverIndex(idx)
  }
  const onDrop = (e: React.DragEvent, dropIdx: number) => {
    e.preventDefault()
    setDragIndex(null)
    setDragOverIndex(null)
    if (dragIndex === null || dragIndex === dropIdx) return
    setRows(prev => {
      if (!prev) return prev
      const next = [...prev]
      const [moved] = next.splice(dragIndex, 1)
      next.splice(dropIdx, 0, moved)
      return next
    })
    setDirty(true)
  }
  const onDragEnd = () => {
    setDragIndex(null)
    setDragOverIndex(null)
  }

  const handleSave = async () => {
    if (!rows || saving) return
    setSaving(true)
    try {
      const res = await reorderTrainingRoster({
        department,
        employeeNumbers: rows.map(r => r.employee_number),
      })
      if (res.ok) {
        message.success(res.message)
        onChanged()
        onClose()
      } else {
        message.error(res.error)
      }
    } catch (err) {
      message.error(errText(err, '保存顺序失败'))
    } finally {
      setSaving(false)
    }
  }

  const handleReset = async () => {
    if (resetting) return
    setResetting(true)
    try {
      const res = await reorderTrainingRoster({ department, reset: true })
      if (res.ok) {
        message.success(res.message)
        await loadRows()
        onChanged()
      } else {
        message.error(res.error)
      }
    } catch (err) {
      message.error(errText(err, '恢复默认排序失败'))
    } finally {
      setResetting(false)
    }
  }

  return (
    <Drawer
      title={`调整顺序 · ${department}`}
      size={560}
      open
      onClose={guardClose}
      destroyOnHidden
      styles={{ wrapper: { maxWidth: '100vw' } }}
      footer={
        <div className="flex items-center justify-between">
          <Popconfirm
            title="恢复默认排序"
            description="丢弃手动顺序，回到按职位自动排序？"
            okText="恢复"
            cancelText="再想想"
            onConfirm={() => void handleReset()}
          >
            <Button danger type="text" loading={resetting} disabled={!rows?.length}>
              恢复默认排序
            </Button>
          </Popconfirm>
          <div className="flex gap-2">
            <Button onClick={guardClose}>关闭</Button>
            <Button
              type="primary"
              loading={saving}
              disabled={!rows?.length || !dirty}
              onClick={() => void handleSave()}
            >
              保存顺序
            </Button>
          </div>
        </div>
      }
    >
      <Alert
        type="info"
        showIcon
        className="!mb-3"
        message="拖动人员调整顺序"
        description="这里调整的是整个部门的顺序（不受搜索、筛选影响）；保存后名单页、下载名单、员工花名册、个人培训登记表都按这个顺序排。"
      />
      {loadError && (
        <Alert
          type="error"
          showIcon
          className="!mb-3"
          message={loadError}
          description="请关闭抽屉后重试；问题持续请联系管理员。"
        />
      )}
      {!rows && !loadError && (
        <div className="py-16 text-center">
          <Spin tip="正在加载名单…" />
        </div>
      )}
      {rows && rows.length === 0 && !loadError && (
        <p className="py-10 text-center text-[13px] text-[var(--color-steel)]">
          这个部门在名单里还没有人员。
        </p>
      )}
      {rows && rows.length > 0 && (
        <ul className="m-0 flex list-none flex-col gap-1 p-0">
          {rows.map((row, idx) => {
            const isDragging = dragIndex === idx
            const isOver = dragOverIndex === idx && dragIndex !== null && dragIndex !== idx
            const away = row.work_status && row.work_status !== '在岗'
            return (
              <li
                key={row.employee_number}
                draggable
                onDragStart={() => setDragIndex(idx)}
                onDragOver={e => onDragOver(e, idx)}
                onDrop={e => onDrop(e, idx)}
                onDragEnd={onDragEnd}
                className="relative flex items-center gap-2.5 rounded-lg border border-[var(--color-hairline)] bg-white px-3 py-2 select-none transition-all duration-200"
                style={{
                  cursor: dragIndex !== null ? 'grabbing' : 'grab',
                  ...(isDragging ? { opacity: 0.35 } : {}),
                  ...(isOver ? { borderColor: 'var(--color-primary)', boxShadow: '0 2px 8px rgba(0,0,0,0.06)' } : {}),
                }}
              >
                {/* 拖拽落点指示线 */}
                {isOver && (
                  <span
                    className="absolute -top-[1px] left-2 right-2 z-10 rounded-full"
                    style={{ height: 3, background: 'var(--color-primary)' }}
                  />
                )}
                <HolderOutlined className="shrink-0 text-[var(--color-steel)]" />
                <span className="w-8 shrink-0 text-right text-[12px] tabular-nums text-[var(--color-steel)]">
                  {idx + 1}
                </span>
                <span className="w-20 shrink-0 text-[12px] text-[var(--color-steel)]">
                  {row.employee_number}
                </span>
                <span className="shrink-0 font-medium">{row.name}</span>
                <span className="truncate text-[12px] text-[var(--color-steel)]">
                  {[row.position, row.job_category].filter(Boolean).join(' · ') || '—'}
                </span>
                {away && (
                  <span className="ml-auto shrink-0 text-[12px] text-orange-500">
                    {row.work_status}
                  </span>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </Drawer>
  )
}
