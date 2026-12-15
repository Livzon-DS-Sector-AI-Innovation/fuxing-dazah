'use client'

// SOP 目录界面里共用的小件：语义标签、文件名称格。

import type { ReactNode } from 'react'
import { Tag } from 'antd'
import type { SopFileType, SopItemSource, SopObsoleteSource } from '@/types/hr/sopDirectory'
import styles from './sopDirectory.module.css'

export type Tone = 'neutral' | 'progress' | 'warning' | 'risk' | 'done'

const TONE_CLASS: Record<Tone, string> = {
  neutral: styles.tagNeutral,
  progress: styles.tagProgress,
  warning: styles.tagWarning,
  risk: styles.tagRisk,
  done: styles.tagDone,
}

export function ToneTag({ tone = 'neutral', children }: {
  tone?: Tone
  children: ReactNode
}) {
  return <Tag className={[styles.tag, TONE_CLASS[tone]].join(' ')}>{children}</Tag>
}

/** 文件类型：标准文件 / 记录 */
export function FileTypeTag({ type }: { type: SopFileType | null }) {
  if (type === '标准文件') return <ToneTag tone="progress">标准文件</ToneTag>
  if (type === '记录') return <ToneTag tone="neutral">记录</ToneTag>
  return <span className={styles.cellMuted}>—</span>
}

/** 岗位下文件的来源：上传目录带入 / 手工添加 */
export function ItemSourceTag({ source }: { source: SopItemSource }) {
  return source === 'upload'
    ? <span className={styles.cellCode}>上传</span>
    : <ToneTag tone="neutral">手工添加</ToneTag>
}

/** 过时记录的来源：重新上传识别出的要留意，手工登记的是常态 */
export function ObsoleteSourceTag({ source }: { source: SopObsoleteSource }) {
  return source === 'upload'
    ? <ToneTag tone="warning">重新上传识别</ToneTag>
    : <ToneTag tone="neutral">手工登记</ToneTag>
}

/** 文件名称：中文 + 第二行英文 */
export function DocumentNameCell({ name, nameEn }: {
  name: string | null
  nameEn?: string | null
}) {
  return (
    <div className={styles.cellStack}>
      <span className={styles.cellMain} title={name ?? undefined}>{name ?? '—'}</span>
      {nameEn && <span className={styles.cellSub} title={nameEn}>{nameEn}</span>}
    </div>
  )
}
