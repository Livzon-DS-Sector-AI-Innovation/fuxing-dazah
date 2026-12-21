'use client'

import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Input, InputNumber, Select, Space, Switch, Tabs, Tag, Tooltip, Typography } from 'antd'
import { fetchSafetySettings, updateSafetySettings } from '@/lib/api/safety-settings'
import { usePermission } from '@/hooks/usePermission'
import type { SafetySettingsMetaField } from '@/types/safety'
import { DeptOfficersTab } from './DeptOfficersTab'
import { ManualOpsTab } from './ManualOpsTab'
import { TrainingContentsTab } from './TrainingContentsTab'

const GROUP_LABELS: Record<string, string> = {
  archive: '建档',
  exam: '考试',
  sign: '签字',
  followup: '跟进',
  learn: '在线学习',
  resp: '责任书',
}
const GROUP_ORDER = ['archive', 'exam', 'sign', 'followup', 'learn', 'resp']

/** 腾讯云一次完整核验（静态活体＋比对）的单价（元/次）。
 * 出处：D:\Agent Work\l4-dev\face-service-verification.md（L4-00 记录，2026-12-15）：
 * DetectLiveFaceAccurate 0.15 ＋ CompareFace 0.0032 ≈ 0.153，取整 0.15；
 * 腾讯云刊例价待凭证到位后核对。 */
const FACE_PRICE_PER_CHECK = 0.15
/** 每月按 22 个工作日估（提示词口径）。 */
const WORKDAYS_PER_MONTH = 22

/** 模块设置（L4-06，safety 的第一个设置页）：完全由 GET /safety/settings 的 meta 驱动；
 * 只提交改动项；后端逐键留痕。 */
export function SettingsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const { hasPermission } = usePermission()
  const canManage = hasPermission('safety:config:manage')
  // 手动操作（扫描／调度／跟进）走的是档案管理权限，与设置项的 config 权限无关
  const canManageArchive = hasPermission('safety:archive:manage')
  const view = useQuery({ queryKey: ['safety', 'settings'], queryFn: fetchSafetySettings })
  // 本轮编辑中的改动：field → 新值（只在保存时提交）
  const [draft, setDraft] = useState<Record<string, unknown>>({})

  const runtime = view.data?.runtime
  const values = view.data?.values
  const meta = view.data?.meta

  const groups = useMemo(() => {
    if (!meta) return []
    const byGroup: Record<string, SafetySettingsMetaField[]> = {}
    for (const field of Object.values(meta)) {
      byGroup[field.group] = byGroup[field.group] ?? []
      byGroup[field.group].push(field)
    }
    for (const fields of Object.values(byGroup)) {
      fields.sort((a, b) => a.field.localeCompare(b.field))
    }
    return GROUP_ORDER.filter((group) => byGroup[group] !== undefined).map((group) => ({
      group,
      label: GROUP_LABELS[group] ?? group,
      fields: byGroup[group] ?? [],
    }))
  }, [meta])

  const changedCount = Object.keys(draft).length

  const save = () => {
    if (changedCount === 0) return
    updateSafetySettings(draft)
      .then(() => {
        message.success(`已保存 ${changedCount} 项`)
        setDraft({})
        void queryClient.invalidateQueries({ queryKey: ['safety', 'settings'] })
      })
      .catch((error: Error) => message.error(error.message))
  }

  if (view.isLoading || values === undefined || meta === undefined) {
    return <Alert type="info" showIcon title="设置加载中…" />
  }
  if (view.error) {
    return <Alert type="error" showIcon title={`设置加载失败：${(view.error as Error).message}`} />
  }

  const band = (
    <Alert
      type={runtime && runtime.face_warning ? 'warning' : runtime && runtime.face_credentials_configured ? 'success' : 'info'}
      showIcon
      title={
        runtime && runtime.face_warning
          ? runtime.face_warning
          : [
              runtime?.face_credentials_configured ? '核验凭证已配置' : '核验凭证未配置（人脸核验将自动降级为点按）',
              runtime?.transcoder_ready ? '转码工具已就绪' : '转码工具未就绪（视频标「未转码」仍可发布）',
            ].join(' · ')
      }
      style={{ marginBottom: 16, borderRadius: 12 }}
    />
  )

  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'flex-start',
          gap: 12,
          flexWrap: 'wrap',
          marginBottom: 12,
        }}
      >
        <div>
          <div style={{ fontSize: 18, fontWeight: 600 }}>模块设置</div>
          <div style={{ fontSize: 12, color: 'var(--color-steel)' }}>
            只改要改的项；每次保存逐项留痕
          </div>
        </div>
        {canManage ? (
          <Space>
            <Button style={{ height: 40 }} disabled={changedCount === 0} onClick={() => setDraft({})}>
              重置
            </Button>
            <Button type="primary" style={{ height: 40 }} disabled={changedCount === 0} onClick={save}>
              保存{changedCount > 0 ? `（${changedCount} 项改动）` : ''}
            </Button>
          </Space>
        ) : (
          <Tag color="default">只读（没有 manage 权限）</Tag>
        )}
      </div>
      {band}
      <FaceCostEstimator
        activeLearners={runtime?.active_learners ?? 0}
        intervalMinutes={Number(values.learn_face_interval_minutes ?? 30)}
      />
      <Tabs
        defaultActiveKey="learn"
        items={[
          ...groups.map(({ group, label, fields }) => ({
            key: group,
            label,
            children: (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))',
                  gap: 16,
                }}
              >
                <Card size="small" title={`${label}设置`} style={{ borderRadius: 12 }}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    {fields.map((field) => (
                      <SettingsField
                        key={field.field}
                        field={field}
                        value={draft[field.field] !== undefined ? draft[field.field] : values[field.field]}
                        changed={draft[field.field] !== undefined}
                        readOnly={!canManage || field.read_only}
                        onChange={(next) =>
                          setDraft((prev) => {
                            const nextDraft = { ...prev }
                            if (JSON.stringify(next) === JSON.stringify(values[field.field])) {
                              nextDraft[field.field] = undefined
                            } else {
                              nextDraft[field.field] = next
                            }
                            if (nextDraft[field.field] === undefined) delete nextDraft[field.field]
                            return nextDraft
                          })
                        }
                      />
                    ))}
                  </div>
                </Card>
              </div>
            ),
          })),
          // 页面本身已被 config:read 守卫；部门安全员的修改在页签内再按 config:manage 控制
          { key: 'dept-officers', label: '部门安全员', children: <DeptOfficersTab /> },
          { key: 'training-contents', label: '培训内容', children: <TrainingContentsTab /> },
          ...(canManageArchive
            ? [{ key: 'manual-ops', label: '手动操作', children: <ManualOpsTab /> }]
            : []),
        ]}
      />
    </div>
  )
}

function SettingsField({
  field,
  value,
  changed,
  readOnly,
  onChange,
}: {
  field: SafetySettingsMetaField
  value: unknown
  changed: boolean
  readOnly: boolean
  onChange: (next: unknown) => void
}) {
  const label = (
    <Space size={4}>
      <span style={{ fontWeight: 500 }}>{field.label}</span>
      {changed ? <Tag color="processing">未保存</Tag> : null}
    </Space>
  )
  const withDescription = (control: React.ReactNode) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 16, alignItems: 'flex-start' }}>
      <div style={{ minWidth: 0 }}>
        {label}
        {field.description ? (
          <div style={{ fontSize: 12, color: 'var(--color-steel)', marginTop: 2 }}>{field.description}</div>
        ) : null}
      </div>
      <div style={{ flexShrink: 0 }}>{control}</div>
    </div>
  )

  if (field.read_only) {
    const text = value === null || value === undefined || value === '' ? '（空＝正常）' : String(value)
    return withDescription(
      <Tooltip title="系统写入的只读字段">
        <Input style={{ width: 260 }} size="small" value={text} disabled />
      </Tooltip>,
    )
  }
  if (field.type === 'bool') {
    return withDescription(
      <Switch checked={Boolean(value)} disabled={readOnly} onChange={(checked) => onChange(checked)} />,
    )
  }
  if (field.type === 'enum') {
    return withDescription(
      <Select
        style={{ width: 200 }}
        disabled={readOnly}
        value={String(value ?? '')}
        options={(field.options ?? []).map((option) => ({
          value: option,
          label: FACE_MODE_LABELS[option] ?? option,
        }))}
        onChange={(next) => onChange(next)}
      />,
    )
  }
  if (field.type === 'int') {
    return withDescription(
      <Space size={4}>
        <InputNumber
          style={{ width: 120 }}
          min={field.min}
          max={field.max}
          disabled={readOnly}
          value={typeof value === 'number' ? value : Number(value ?? 0)}
          onChange={(next) => onChange(next)}
        />
        {field.unit ? <span style={{ color: 'var(--color-steel)', fontSize: 12 }}>{field.unit}</span> : null}
      </Space>,
    )
  }
  // 复杂值（JSON 数组/对象）以 JSON 文本编辑；普通串直接输入
  const isComplex = value !== null && typeof value === 'object'
  const textValue = isComplex ? JSON.stringify(value) : String(value ?? '')
  return withDescription(
    <Input.TextArea
      style={{ width: 260 }}
      rows={isComplex ? 2 : 1}
      disabled={readOnly}
      value={textValue}
      onChange={(event) => {
        const raw = event.target.value
        if (isComplex) {
          try {
            onChange(JSON.parse(raw))
          } catch {
            onChange(raw) // 中间态先存文本，保存时后端校验
          }
        } else {
          onChange(raw)
        }
      }}
    />,
  )
}

const FACE_MODE_LABELS: Record<string, string> = {
  required: '必做',
  optional: '可拒绝',
  off: '关闭',
}

/** 人脸费用估算（模拟图⑨顶部的一条）：学员数 ×（1＋每天核验次数）×22 天 × 单价。
 * 核验间隔取「在线学习」页签的当前值（未保存的草稿也算，所见即所估）。 */
function FaceCostEstimator({
  activeLearners,
  intervalMinutes,
}: {
  activeLearners: number
  intervalMinutes: number
}) {
  const [learners, setLearners] = useState<number | null>(null)
  const [minutesPerDay, setMinutesPerDay] = useState<number>(30)
  const count = learners ?? activeLearners
  const interval = intervalMinutes > 0 ? intervalMinutes : 30
  const checksPerDay = Math.ceil(minutesPerDay / interval)
  const monthly = count * (1 + checksPerDay) * WORKDAYS_PER_MONTH * FACE_PRICE_PER_CHECK
  return (
    <Card size="small" style={{ borderRadius: 12, marginBottom: 16 }}>
      <Space size={12} wrap>
        <span style={{ fontWeight: 500 }}>人脸费用估算</span>
        <span style={{ fontSize: 12, color: 'var(--color-steel)' }}>
          当前学员数
          <InputNumber
            size="small"
            style={{ width: 90, marginLeft: 6 }}
            min={0}
            value={count}
            onChange={setLearners}
          />
        </span>
        <span style={{ fontSize: 12, color: 'var(--color-steel)' }}>
          每人每天学习
          <InputNumber
            size="small"
            style={{ width: 80, marginLeft: 6 }}
            min={1}
            max={480}
            value={minutesPerDay}
            onChange={(next) => setMinutesPerDay(next ?? 30)}
          />
          分钟
        </span>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          按 {FACE_PRICE_PER_CHECK} 元/次（活体＋比对）× {WORKDAYS_PER_MONTH} 工作日估算
        </Typography.Text>
        <Tag color="purple">约 {monthly.toFixed(0)} 元 / 月</Tag>
      </Space>
      <div style={{ fontSize: 12, color: 'var(--color-steel)', marginTop: 6 }}>
        核验间隔＝「在线学习」页签当前值（{interval} 分钟）；单价出处见开发报告 L4-00。
      </div>
    </Card>
  )
}
