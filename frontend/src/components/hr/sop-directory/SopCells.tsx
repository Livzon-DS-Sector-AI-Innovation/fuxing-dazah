'use client'

// SOP 目录界面里共用的小件：语义标签、文件名称格、部门芯片、带计数的筛选。
// 只负责「怎么画」，不取数、不持有业务状态。观感与 SOP 培训登记表的 cells.tsx 同一套。

import type { ReactNode } from 'react'
import { Tag } from 'antd'
import { InfoCircleOutlined } from '@ant-design/icons'
import type { SopFileType, SopItemSource, SopObsoleteSource } from '@/types/hr/sopDirectory'
import styles from './sopDirectory.module.css'

export type Tone = 'neutral' | 'progress' | 'warning' | 'risk' | 'done'

/** 各语义的取色：标签、筛选芯片的色点、表格行首色条同源，改颜色只改这里。
 *  颜色只表达「要不要关注」：类型、来源是事实，用中性色；要留意的用警示色 */
export const TONE_META: Record<Tone, { bg: string; text: string; dot: string }> = {
  neutral: { bg: 'var(--color-tint-gray)', text: 'var(--color-slate)', dot: '#a4a097' },
  progress: { bg: 'var(--color-tint-lavender)', text: 'var(--color-primary-deep)', dot: '#5645d4' },
  warning: {
    bg: 'var(--color-tint-peach)',
    text: 'color-mix(in srgb, var(--color-warning) 60%, var(--color-ink))',
    dot: '#dd5b00',
  },
  risk: {
    bg: 'var(--color-tint-rose)',
    text: 'color-mix(in srgb, var(--color-error) 65%, var(--color-ink))',
    dot: '#e03131',
  },
  done: {
    bg: 'var(--color-tint-mint)',
    text: 'color-mix(in srgb, var(--color-success-deep) 85%, var(--color-ink))',
    dot: '#1aae39',
  },
}

/** 软色胶囊标签：过渡色底 + 同色系深字；dot 加一个同色圆点 */
export function ToneTag({ tone = 'neutral', dot = false, children }: {
  tone?: Tone
  dot?: boolean
  children: ReactNode
}) {
  const meta = TONE_META[tone]
  return (
    <Tag className={styles.tag} variant="filled" style={{ background: meta.bg, color: meta.text }}>
      {dot && <i className={styles.tagDot} style={{ background: meta.dot }} />}
      {children}
    </Tag>
  )
}

/** 文件类型：标准文件 / 记录 */
export function FileTypeTag({ type }: { type: SopFileType | null }) {
  if (type === '标准文件') return <ToneTag tone="progress" dot>标准文件</ToneTag>
  if (type === '记录') return <ToneTag tone="neutral" dot>记录</ToneTag>
  return <span className={styles.cellMuted}>—</span>
}

/** 板块下文件的来源：上传目录带入是常态，用灰字；手工添加的少，用标签标出来 */
export function ItemSourceTag({ source }: { source: SopItemSource }) {
  return source === 'upload'
    ? <span className={styles.cellCode}>上传</span>
    : <ToneTag tone="neutral">手工添加</ToneTag>
}

/** 过时记录的来源：重新上传识别出的要留意（可能认错），手工登记的是常态 */
export function ObsoleteSourceTag({ source }: { source: SopObsoleteSource }) {
  return source === 'upload'
    ? <ToneTag tone="warning" dot>重新上传识别</ToneTag>
    : <ToneTag tone="neutral">手工登记</ToneTag>
}

/** 文件名称：中文 + 第二行英文，两行各自超长省略 */
export function DocumentNameCell({ name, nameEn }: {
  name: string | null
  nameEn?: string | null
}) {
  return (
    <div className={styles.cellStack}>
      <span className={styles.cellPrimary} title={name ?? undefined}>{name ?? '—'}</span>
      {nameEn && <span className={styles.cellSecondary} title={nameEn}>{nameEn}</span>}
    </div>
  )
}

/** 部门芯片；没有部门时显示灰字 */
export function DeptChip({ name, fallback = '—' }: { name: string | null; fallback?: ReactNode }) {
  return name ? (
    <span className={styles.deptChip} title={name}>{name}</span>
  ) : (
    <span className={styles.cellMuted}>{fallback}</span>
  )
}

/** 页签下的一句话说明：这一页是什么、能做什么 */
export function TabNote({ children }: { children: ReactNode }) {
  return (
    <p className={styles.tabNote}>
      <InfoCircleOutlined className={styles.tabNoteIcon} />
      <span>{children}</span>
    </p>
  )
}

/** 页签标签：名称 + 数量；数量还没取到时先占着位置，免得数字到了页签整体挪一下 */
export function TabLabel({ name, count }: { name: string; count?: number }) {
  return (
    <span className="inline-flex items-center gap-2">
      {name}
      <span className={count === undefined ? `${styles.tabCount} ${styles.tabCountPending}` : styles.tabCount}>
        {count ?? 0}
      </span>
    </span>
  )
}

/** 分段筛选选项的文字 + 计数（全部 12） */
export function withCount(text: string, count: number): ReactNode {
  return (
    <span>
      {text}
      <span className={styles.segCount}>{count}</span>
    </span>
  )
}

interface ChipFilterProps {
  /** 这组筛选的名字（读屏用） */
  label: string
  options: { value: string; label: string; tone: Tone }[]
  value: string | undefined
  onChange: (next: string | undefined) => void
}

/** 分类筛选芯片：单选、再点一次取消；色点与表格行首色条同源，兼作图例 */
export function ChipFilter({ label, options, value, onChange }: ChipFilterProps) {
  return (
    <div className={styles.chipGroup} role="group" aria-label={label}>
      {options.map((option) => {
        const meta = TONE_META[option.tone]
        const active = value === option.value
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={active}
            className={styles.chipBtn}
            style={active ? { background: meta.bg, borderColor: meta.text, color: meta.text } : undefined}
            onClick={() => onChange(active ? undefined : option.value)}
          >
            <i className={styles.chipDot} style={{ background: meta.dot }} />
            {option.label}
          </button>
        )
      })}
    </div>
  )
}
