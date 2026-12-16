'use client'

import { Alert, Card, Spin, Tag } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { fetchSafetyTrainingRecords, safetyTrainingRecordsKey } from '@/lib/api/safety'
import {
  LEVEL_NAMES,
  type LevelCode,
  type LevelTrainingRecords,
  type OfflineDay,
  type OnlineEntry,
} from '@/types/safety'

const LEVEL_ORDER: LevelCode[] = ['company', 'department', 'team']

function minutesOf(seconds: number | null | undefined): number {
  if (!seconds || seconds <= 0) return 0
  return Math.max(1, Math.round(seconds / 60))
}

function hoursText(hours: number | null | undefined): string {
  if (hours == null) return ''
  return `${hours} 学时`
}

type MixedEntry =
  | { kind: 'offline'; date: string; day: OfflineDay }
  | { kind: 'online'; date: string; entry: OnlineEntry }

/** 线下日与线上条目按日期混排（同日线下在前）。 */
function mixedEntries(level: LevelTrainingRecords): MixedEntry[] {
  const items: MixedEntry[] = [
    ...level.offline_days.map((day) => ({ kind: 'offline' as const, date: day.date, day })),
    ...level.online_entries.map((entry) => ({ kind: 'online' as const, date: entry.date, entry })),
  ]
  return items.sort((a, b) => (a.date === b.date ? (a.kind === 'offline' ? -1 : 1) : a.date < b.date ? -1 : 1))
}

function OfflineRow({ levelName, day }: { levelName: string; day: OfflineDay }) {
  return (
    <div
      style={{
        display: 'flex',
        gap: 8,
        alignItems: 'baseline',
        padding: '6px 0',
        borderBottom: '1px solid #f0eeec',
        flexWrap: 'wrap',
      }}
    >
      <span style={{ color: '#787671', fontSize: 13, minWidth: 88 }}>{day.date}</span>
      <span style={{ fontWeight: 500 }}>线下培训 · {levelName}</span>
      <Tag>{day.is_scheduled ? '预选' : '培训'}</Tag>
      <span style={{ color: '#5d5b54', fontSize: 13 }}>
        {[
          hoursText(day.actual_hours),
          day.trainer ? `培训师 ${day.trainer}` : '',
        ]
          .filter(Boolean)
          .join(' · ')}
      </span>
    </div>
  )
}

function OnlineRow({ entry }: { entry: OnlineEntry }) {
  return (
    <div
      style={{
        display: 'flex',
        gap: 8,
        alignItems: 'baseline',
        padding: '6px 0',
        borderBottom: '1px solid #f0eeec',
        flexWrap: 'wrap',
      }}
    >
      <span style={{ color: '#787671', fontSize: 13, minWidth: 88 }}>{entry.date}</span>
      <span style={{ fontWeight: 500 }}>线上 · {entry.course_title}</span>
      <span style={{ color: '#5d5b54', fontSize: 13 }}>
        {entry.lesson_title} · {entry.record_type === 'doc' ? '教材' : '视频'}
      </span>
      <Tag color={entry.course_completed ? 'green' : 'orange'}>
        {entry.course_completed ? '本节已学完' : '未学完'}
      </Tag>
      <Tag color={entry.verification_method === 'face' ? 'purple' : 'default'}>
        {entry.verification_method === 'face' ? '人脸核验' : '点按验证'}
      </Tag>
      <span style={{ color: '#5d5b54', fontSize: 13 }}>
        {[
          `${minutesOf(entry.studied_seconds)} 分钟`,
          entry.challenge_issued > 0
            ? `验证 ${entry.challenge_issued} 次${entry.challenge_timeout > 0 ? `（超时 ${entry.challenge_timeout}）` : '· 全部响应'}`
            : '',
        ]
          .filter(Boolean)
          .join(' · ')}
      </span>
    </div>
  )
}

/** 培训记录（L3-03）：每一级 = 线下培训日＋线上学习条目；总览显示线上累计。 */
export function TrainingRecordsCard({ archiveId }: { archiveId: string }) {
  const recordsQuery = useQuery({
    queryKey: safetyTrainingRecordsKey(archiveId),
    queryFn: () => fetchSafetyTrainingRecords(archiveId),
  })

  if (recordsQuery.isLoading) {
    return (
      <Card size="small" title="培训记录" style={{ marginBottom: 16, borderRadius: 12 }}>
        <Spin style={{ display: 'block', margin: '24px auto' }} />
      </Card>
    )
  }
  if (recordsQuery.error || recordsQuery.data === undefined) {
    return (
      <Card size="small" title="培训记录" style={{ marginBottom: 16, borderRadius: 12 }}>
        <Alert
          type="warning"
          showIcon
          title={`培训记录加载失败：${(recordsQuery.error as Error | null)?.message ?? '无数据'}`}
        />
      </Card>
    )
  }
  const records = recordsQuery.data
  const totalMinutes = minutesOf(records.online_total_seconds)
  const pendingCount = records.required_pending_count ?? 0

  return (
    <Card
      size="small"
      title="培训记录"
      style={{ marginBottom: 16, borderRadius: 12 }}
      styles={{ header: { padding: '8px 20px', minHeight: 52 }, body: { padding: 20 } }}
      extra={
        <span style={{ fontSize: 12, color: 'var(--color-steel)' }}>
          线上累计 {totalMinutes} 分钟
          {pendingCount > 0 ? ` · 必修未完成 ${pendingCount} 门` : ''}
        </span>
      }
    >
      {LEVEL_ORDER.map((code) => {
        const level = records.levels.find((item) => item.level_code === code)
        if (!level) return null
        const levelName = LEVEL_NAMES[code]
        const entries = mixedEntries(level)
        return (
          <div key={code} style={entries.length > 0 ? { marginBottom: 16 } : undefined}>
            <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
              {levelName}
              {level.online_total_seconds > 0 ? (
                <span style={{ fontWeight: 400, color: '#5d5b54', marginLeft: 8 }}>
                  线上 {minutesOf(level.online_total_seconds)} 分钟
                </span>
              ) : null}
            </div>
            {entries.length === 0 ? (
              <div style={{ color: 'var(--color-steel)', fontSize: 13, padding: '4px 0' }}>
                这一级还没有培训记录
              </div>
            ) : (
              entries.map((item, index) =>
                item.kind === 'offline' ? (
                  <OfflineRow key={`o-${item.date}-${index}`} levelName={levelName} day={item.day} />
                ) : (
                  <OnlineRow key={`n-${item.date}-${index}`} entry={item.entry} />
                ),
              )
            )}
          </div>
        )
      })}
    </Card>
  )
}
