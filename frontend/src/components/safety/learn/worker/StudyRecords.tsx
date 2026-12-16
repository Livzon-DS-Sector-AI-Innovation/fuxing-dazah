'use client'

import { Alert, Card, Spin } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { fetchWorkerRecords, formatStudySeconds, type WorkerRecordItem } from '@/lib/api/safety-learn-worker'

function RecordRow({ item }: { item: WorkerRecordItem }) {
  return (
    <div
      style={{
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        padding: '12px 0',
        borderBottom: '1px solid #f0eeec',
      }}
    >
      <div style={{ minWidth: 0 }}>
        <div style={{ fontWeight: 500 }}>{item.course_title}</div>
        <div style={{ color: '#787671', fontSize: 13, marginTop: 2 }}>
          {item.lesson_title} · {item.record_type === 'video' ? '视频' : '教材'}
          {item.completed ? ' · ✅ 已完成' : ''}
        </div>
      </div>
      <div style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
        <div style={{ fontWeight: 600 }}>{formatStudySeconds(item.recorded_seconds)}</div>
        <div style={{ color: '#787671', fontSize: 12 }}>{item.date}</div>
      </div>
    </div>
  )
}

/** 学习记录（模拟图⑥）：累计/分类汇总＋按日倒序明细。 */
export function StudyRecords() {
  const recordsQuery = useQuery({ queryKey: ['worker', 'records'], queryFn: fetchWorkerRecords })

  if (recordsQuery.isLoading) {
    return <Spin style={{ display: 'block', margin: '80px auto' }} />
  }
  if (recordsQuery.isError || recordsQuery.data === undefined) {
    return (
      <Alert
        type="error"
        showIcon
        title={`学习记录加载失败：${(recordsQuery.error as Error)?.message ?? '未知错误'}`}
        style={{ margin: 24 }}
      />
    )
  }
  const { summary, items } = recordsQuery.data
  const total = (summary.total?.video ?? 0) + (summary.total?.doc ?? 0)
  const stats = recordsQuery.data.challenge_stats
  const challengeNote =
    stats.issued > 0
      ? `随机验证 ${stats.issued} 次 · ${stats.all_responded ? '全部响应' : `有 ${stats.timeout} 次超时`}`
      : '还没有随机验证记录（学习期间由服务器随机发起）'

  return (
    <div style={{ padding: 16 }}>
      <h1 style={{ fontSize: 20, fontWeight: 600, margin: '0 0 12px' }}>学习记录</h1>
      <Card size="small" style={{ borderRadius: 12, marginBottom: 12 }}>
        <div style={{ fontSize: 22, fontWeight: 600 }}>{formatStudySeconds(total)}</div>
        <div style={{ color: '#787671', fontSize: 13, marginTop: 2 }}>累计学习</div>
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(3, 1fr)',
            gap: 8,
            marginTop: 12,
          }}
        >
          {(
            [
              ['本月', 'month'],
              ['本周', 'week'],
              ['今日', 'today'],
            ] as const
          ).map(([label, key]) => (
            <div key={key} style={{ textAlign: 'center' }}>
              <div style={{ fontSize: 14, fontWeight: 600 }}>
                {formatStudySeconds((summary[key]?.video ?? 0) + (summary[key]?.doc ?? 0))}
              </div>
              <div style={{ color: '#787671', fontSize: 12 }}>{label}</div>
            </div>
          ))}
        </div>
        <div style={{ color: '#787671', fontSize: 12, marginTop: 12 }}>
          视频 {formatStudySeconds(summary.total?.video ?? 0)} · 教材{' '}
          {formatStudySeconds(summary.total?.doc ?? 0)}
        </div>
      </Card>
      <Card size="small" style={{ borderRadius: 12, marginBottom: 12 }}>
        <div style={{ color: '#5d5b54', fontSize: 13 }}>{challengeNote}</div>
      </Card>
      <Card size="small" style={{ borderRadius: 12 }}>
        {items.length === 0 && (
          <div style={{ textAlign: 'center', color: '#787671', padding: 16 }}>还没有学习记录</div>
        )}
        {items.map((item: WorkerRecordItem, index: number) => (
          <RecordRow key={`${item.date}-${index}`} item={item} />
        ))}
      </Card>
    </div>
  )
}
