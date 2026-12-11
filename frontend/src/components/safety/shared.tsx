'use client'

import type { CSSProperties, ReactNode } from 'react'
import { Tooltip } from 'antd'
import dayjs from 'dayjs'
import {
  CARD_NAMES,
  LEVEL_NAMES,
  type AccessStatus,
  type ArchiveStatus,
  type CardDelivery,
  type CardDeliveryStatus,
  type LevelCode,
  type LevelStatus,
  type SafetyArchive,
} from '@/types/safety'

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
  待确认时间: PILL.info,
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

const DELIVERY_STATUS_PILL: Record<CardDeliveryStatus, CSSProperties> = {
  pending: PILL.neutral,
  sending: PILL.info,
  sent: PILL.success,
  unreachable: PILL.error,
  failed: PILL.error,
  lost: PILL.warning,
  superseded: PILL.muted,
}

const DELIVERY_STATUS_NAMES: Record<CardDeliveryStatus, string> = {
  pending: '排队中',
  sending: '发送中',
  sent: '已发送',
  unreachable: '无法触达',
  failed: '发送失败',
  lost: '结果不明',
  superseded: '已作废',
}

/** 卡片的受众（后端 constants.AUDIENCE_*） */
export const AUDIENCE_NAMES: Record<string, string> = {
  employee: '员工',
  company_trainer: '公司级培训师',
  dept_trainer: '部门级培训师',
  team_trainer: '班组级培训师',
  safety_office: '安环科',
  result: '点按钮的人',
}

/** 卡片名：类型＋级次，如「任务卡（公司级）」 */
export function cardTitle(card: Pick<CardDelivery, 'card_type' | 'level_code'>): string {
  const name = CARD_NAMES[card.card_type] ?? card.card_type
  const level = card.level_code ? (LEVEL_NAMES[card.level_code as LevelCode] ?? card.level_code) : null
  return level ? `${name}（${level}）` : name
}

/** 卡片投递状态。排队中又没定下次时间的（比如在等中转表建好那一行），说明调度会自动发。 */
export function DeliveryPill({ card }: { card: Pick<CardDelivery, 'status' | 'next_attempt_at'> }) {
  const style = statusPill(DELIVERY_STATUS_PILL, card.status)
  const label = DELIVERY_STATUS_NAMES[card.status] ?? card.status
  if (card.status === 'pending' && !card.next_attempt_at) {
    return (
      <Tooltip title="还没发出，调度会自动发（约每两分钟一轮）">
        <span style={style}>{label}</span>
      </Tooltip>
    )
  }
  return <span style={style}>{label}</span>
}

/** 员工对进度总表「本人那一行」的查看权限：开通了、出错了、还在重试、还没轮到。 */
export function AccessPill({ access }: { access: AccessStatus }) {
  if (access.granted_to) {
    return (
      <Tooltip title={`已给 ${access.granted_to} 开通只读`}>
        <span style={PILL.success}>已开通</span>
      </Tooltip>
    )
  }
  if (access.error) {
    return (
      <Tooltip title={access.error}>
        <span style={PILL.error}>授权出错</span>
      </Tooltip>
    )
  }
  if (access.attempts > 0) {
    return (
      <Tooltip title={`已试 ${access.attempts} 次，下一轮调度再试；满 5 次标为异常`}>
        <span style={PILL.warning}>重试中</span>
      </Tooltip>
    )
  }
  return <span style={PILL.neutral}>未开通</span>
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
  // 逐级推进、补正与更正会改到的档案／级次字段
  overall_status: '档案状态',
  current_level: '当前级次',
  level_status: '级次状态',
  scheduled_dates: '选中培训日',
  training_start_date: '培训开始日期',
  training_end_date: '培训结束日期',
  actual_hours: '实际学时',
  level_started_date: '本级开始日期',
  level_completed_date: '本级完成日期',
  trainer_confirmed_name: '确认培训师',
  trainer_confirmed_feishu_user_id: '确认培训师飞书账号',
  trainer_confirmed_at: '培训师确认时间',
  // 考试（M3）：场次表实体与重发动作在变更记录里的字段名
  session: '考试场次',
  score: '考试成绩',
  resend: '手动重发',
  // 设置项（变更记录里记的是设置键）
  'archive.enabled_date': '自动建档启用日期',
  'archive.gray_departments': '灰度部门名单',
  'push.enabled': '推送开关（发卡总开关）',
  'push.quiet_start': '静默时段开始',
  'push.quiet_end': '静默时段结束',
  'trainer.company_name': '公司级培训师',
  'dept_officer.default_name': '默认分管安全员',
  'correction.recipient_name': '待补正卡收件人',
  'bitable.app_token': '中转表 Base',
  'bitable.employee_role_id': '「员工」角色 ID',
  'exam.pass_score': '考试合格线',
  'exam.pass_score_version': '合格线版本',
  'followup.remind_days': '催办天数',
  'exam.company_enabled': '公司级考试开关',
  'exam.department_enabled': '部门级考试开关',
  'exam.team_enabled': '班组级考试开关',
  'exam.company_paper': '公司级试卷',
  'exam.department_paper': '部门级试卷',
  'exam.team_paper': '班组级试卷',
  'exam.retake_limit': '补考次数上限',
  'exam.retake_cooldown_hours': '补考冷却时长',
  'exam.check_warning': '试卷核对提示',
}

export function fieldLabel(name: string): string {
  return FIELD_LABELS[name] ?? name
}
