'use client'

import type { CSSProperties, ReactNode } from 'react'
import { Tooltip } from 'antd'
import dayjs from 'dayjs'
import type { ArchiveStatus, LevelStatus, SafetyArchive } from '@/types/safety'

// DESIGN.md：状态 pill 用语义色 + 对应 pastel tint；卡片 12px 圆角、1px hairline 边框。

export const pill = (color: string, bg: string): CSSProperties => ({
  display: 'inline-flex',
  alignItems: 'center',
  gap: 4,
  padding: '2px 10px',
  borderRadius: 4,
  fontSize: 12,
  fontWeight: 600,
  lineHeight: '20px',
  color,
  background: bg,
  whiteSpace: 'nowrap',
})

export const PILL = {
  success: pill('var(--color-success)', 'var(--color-tint-mint)'),
  warning: pill('var(--color-warning)', 'var(--color-tint-peach)'),
  error: pill('var(--color-error)', 'var(--color-tint-rose)'),
  info: pill('var(--color-link-blue)', 'var(--color-tint-sky)'),
  purple: pill('var(--color-primary)', 'var(--color-tint-lavender)'),
  neutral: pill('var(--color-slate)', 'var(--color-tint-gray)'),
  muted: pill('var(--color-stone)', 'var(--color-tint-gray)'),
}

export const cardStyle: CSSProperties = { borderRadius: 12, border: '1px solid var(--color-hairline)' }

/** 安全模块页面画布：外层 main 已给内衬，这里只限最大宽度并留底部空白。 */
export const pageStyle: CSSProperties = { maxWidth: 1480, margin: '0 auto', paddingBottom: 36 }

/** 卡片内筛选条：横向 12px 与表头对齐，纵向 10px 让 44px 控件不显得松散。 */
export const filterBarStyle: CSSProperties = {
  background: 'var(--color-canvas)',
  padding: '10px 12px',
  display: 'flex',
  gap: 12,
  flexWrap: 'wrap',
  alignItems: 'center',
}

const ARCHIVE_STATUS_PILL: Record<ArchiveStatus, CSSProperties> = {
  待建档: PILL.muted,
  待启动: PILL.neutral,
  引导中: PILL.purple,
  待签上岗证: PILL.warning,
  已归档: PILL.success,
  触达失败: PILL.error,
  停滞: PILL.warning,
  已终止: PILL.muted,
}

const LEVEL_STATUS_PILL: Record<LevelStatus, CSSProperties> = {
  待启动: PILL.neutral,
  待约课: PILL.info,
  培训中: PILL.purple,
  待考试: PILL.info,
  待成绩回流: PILL.info,
  待补考: PILL.warning,
  待签字: PILL.warning,
  已完成: PILL.success,
}

function statusPill(table: Record<string, CSSProperties>, status: string): CSSProperties {
  return table[status] ?? PILL.neutral
}

export function ArchiveStatusPill({ status }: { status: string }) {
  return <span style={statusPill(ARCHIVE_STATUS_PILL, status)}>{status}</span>
}

export function LevelStatusPill({ status }: { status: string }) {
  return <span style={statusPill(LEVEL_STATUS_PILL, status)}>{status}</span>
}

export function fmtDate(value?: string | null): string {
  return value ? dayjs(value).format('YYYY-MM-DD') : '—'
}

export function fmtDateTime(value?: string | null): string {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'
}

export function fmtHours(value?: string | number | null): string {
  return value === null || value === undefined || value === '' ? '—' : String(value)
}

/** 中转表同步状态：同步失败优先显示（出错信息放在悬浮提示里），其次已同步，否则待同步。 */
export function TransitPill({ archive }: { archive: Pick<SafetyArchive, 'transit_synced_at' | 'transit_sync_error'> }) {
  if (archive.transit_sync_error) {
    return (
      <Tooltip title={archive.transit_sync_error}>
        <span style={PILL.error}>同步失败</span>
      </Tooltip>
    )
  }
  if (archive.transit_synced_at) {
    return (
      <Tooltip title={`同步于 ${fmtDateTime(archive.transit_synced_at)}`}>
        <span style={PILL.success}>已同步</span>
      </Tooltip>
    )
  }
  return <span style={PILL.neutral}>待同步</span>
}

export function Field({ label, children, span = 1 }: { label: ReactNode; children: ReactNode; span?: 1 | 2 | 3 }) {
  const empty = children === null || children === undefined || children === ''
  return (
    <div style={{ gridColumn: `span ${span}` }}>
      <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>{label}</div>
      <div style={{ fontSize: 14, color: empty ? 'var(--color-stone)' : 'var(--color-ink)', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
        {empty ? '未填写' : children}
      </div>
    </div>
  )
}

export const fieldGrid = (columns: number): CSSProperties => ({
  display: 'grid',
  gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
  gap: '12px 20px',
})

/** 变更记录里的字段名 → 中文名（没收录的原样显示） */
export const FIELD_LABELS: Record<string, string> = {
  archive_enabled_date: '自动建档启用日期',
  archive_gray_departments: '灰度部门名单',
  exam_pass_score: '考试合格线',
  exam_pass_score_version: '合格线版本',
  followup_remind_days: '催办天数',
  push_enabled: '推送开关',
  trainer_company_name: '公司级培训师',
  bitable_app_token: '中转表 Base',
  'bitable.progress_table_id': '进度总表 table_id',
  'bitable.level_table_id': '进度级次表 table_id',
  'bitable.sign_table_id': '签字表 table_id',
  'bitable.progress_field_ids': '进度总表 field_id',
  'bitable.level_field_ids': '进度级次表 field_id',
  'bitable.sign_field_ids': '签字表 field_id',
  bitable_progress_table_id: '进度总表 table_id',
  bitable_level_table_id: '进度级次表 table_id',
  bitable_sign_table_id: '签字表 table_id',
  bitable_progress_field_ids: '进度总表 field_id',
  bitable_level_field_ids: '进度级次表 field_id',
  bitable_sign_field_ids: '签字表 field_id',
  company_trainer_name: '公司级培训师',
  company_trainer_feishu_user_id: '公司级培训师飞书账号',
  department_trainer_name: '部门级培训师',
  department_trainer_feishu_user_id: '部门级培训师飞书账号',
  team_trainer_name: '班组级培训师',
  team_trainer_feishu_user_id: '班组级培训师飞书账号',
  department_manager_name: '部门经理',
  department_manager_feishu_user_id: '部门经理飞书账号',
  feishu_user_id: '员工飞书账号',
  issues: '异常标记',
  leader_name: '部门负责人',
  supervising_leader_name: '分管领导',
  safety_officer_name: '分管安全员',
}

export function fieldLabel(name: string): string {
  return FIELD_LABELS[name] ?? name
}
