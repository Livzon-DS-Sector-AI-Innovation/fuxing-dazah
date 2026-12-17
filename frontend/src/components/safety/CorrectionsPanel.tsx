'use client'

/**
 * 档案详情里的「更正」操作区（后端 POST /archives/{id}/corrections 的界面）。
 *
 * 按后端能力逐项提供：档案字段（白名单）、级次培训记录、重置补考、重开考试、
 * 重置签字点。全部共用一个必填原因，一次提交、逐字段留痕；已归档后端一律拒绝。
 * 字段的当前值取自档案详情接口；白名单与本组件的常量和后端 schemas/_archive.py
 * 对齐（后端没有单独的「能力」接口，白名单本身拿不到，多传会被 422 拒绝）。
 */

import { useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Collapse,
  DatePicker,
  Input,
  InputNumber,
  Select,
  Space,
  Tag,
} from 'antd'
import type { Dayjs } from 'dayjs'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  LEVEL_NAMES,
  type LevelCode,
  type LevelProgress,
  type SafetyArchiveDetail,
  type SafetyCorrectionFieldKey,
  type SafetyCorrectionFields,
  type SafetyCorrectionPayload,
  type SignRecord,
} from '@/types/safety'
import { correctSafetyArchive, safetyArchiveKey } from '@/lib/api/safety'
import { fmtDate, fmtHours, fieldLabel } from './shared'

/** 可更正的档案字段（后端 CorrectionFieldsIn 白名单，逐项对齐） */
const CORRECTABLE_FIELDS: SafetyCorrectionFieldKey[] = [
  'company_trainer_name',
  'department_trainer_name',
  'team_trainer_name',
  'department_manager_name',
  'feishu_user_id',
]

const LEVEL_ORDER: LevelCode[] = ['company', 'department', 'team']

const SIGN_ROLE_LABELS: Record<string, string> = {
  educatee: '受教育人',
  educator: '教育人',
  manager: '部门经理',
}

const controlStyle = { width: '100%', minHeight: 44 } as const

function levelOf(detail: SafetyArchiveDetail, code: LevelCode): LevelProgress | undefined {
  return detail.levels.find((row) => row.level_code === code)
}

function latestSessionOf(detail: SafetyArchiveDetail, code: LevelCode) {
  const rows = detail.exam_sessions.filter((row) => row.level_code === code)
  return rows.length > 0 ? rows[rows.length - 1] : null
}

/** 「待成绩回流」的死局判定：最新一场停「待作答」且一直没取到分（token 已消耗） */
function canReopenExam(detail: SafetyArchiveDetail, code: LevelCode): boolean {
  if (levelOf(detail, code)?.level_status !== '待成绩回流') return false
  const latest = latestSessionOf(detail, code)
  return latest !== null && latest.status === '待作答' && latest.wjx_jid === null
}

function signPointLabel(record: Pick<SignRecord, 'level_code' | 'sign_role'>): string {
  const level =
    record.level_code === 'work_cert'
      ? '上岗证'
      : (LEVEL_NAMES[record.level_code as LevelCode] ?? record.level_code)
  return `${level}·${SIGN_ROLE_LABELS[record.sign_role] ?? record.sign_role}`
}

interface LevelDraft {
  level_code: LevelCode
  start?: Dayjs | null
  end?: Dayjs | null
  hours?: number | null
}

/** 级次草稿里真正填了的项目数（决定这项要不要进请求体） */
function filledLevelItems(draft: LevelDraft): string[] {
  const filled: string[] = []
  if (draft.start) filled.push('start')
  if (draft.end) filled.push('end')
  if (draft.hours !== undefined && draft.hours !== null) filled.push('hours')
  return filled
}

export function CorrectionsPanel({ detail }: { detail: SafetyArchiveDetail }) {
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()

  const [reason, setReason] = useState('')
  const [personDraft, setPersonDraft] = useState<Partial<Record<SafetyCorrectionFieldKey, string>>>({})
  const [levelDraft, setLevelDraft] = useState<LevelDraft>({ level_code: 'company' })
  const [retakeLevel, setRetakeLevel] = useState<LevelCode | undefined>(undefined)
  const [reopenLevel, setReopenLevel] = useState<LevelCode | undefined>(undefined)
  const [signPoint, setSignPoint] = useState<string | undefined>(undefined)

  const archived = detail.overall_status === '已归档'

  const selectedLevel = levelOf(detail, levelDraft.level_code)

  const retakeOptions = useMemo(
    () =>
      LEVEL_ORDER.filter((code) => levelOf(detail, code)?.level_status === '待补考').map(
        (code) => ({ value: code, label: LEVEL_NAMES[code] }),
      ),
    [detail],
  )
  const reopenOptions = useMemo(
    () => LEVEL_ORDER.filter((code) => canReopenExam(detail, code)).map((code) => ({ value: code, label: LEVEL_NAMES[code] })),
    [detail],
  )
  const signOptions = useMemo(
    () =>
      detail.sign_records
        .filter((record) => record.status !== '已作废')
        .map((record) => ({
          value: `${record.level_code}/${record.sign_role}`,
          label: `${signPointLabel(record)}（${record.signee_name ?? '应签人未定'}·${record.status}）`,
        })),
    [detail],
  )

  const submit = useMutation({
    mutationFn: (payload: SafetyCorrectionPayload) => correctSafetyArchive(detail.id, payload),
    onSuccess: () => {
      message.success('更正已保存，原值、新值、原因都在下方变更记录里')
      setPersonDraft({})
      setLevelDraft({ level_code: levelDraft.level_code })
      setRetakeLevel(undefined)
      setReopenLevel(undefined)
      setSignPoint(undefined)
      setReason('')
      return queryClient.invalidateQueries({ queryKey: safetyArchiveKey(detail.id) })
    },
    onError: (error: Error) => message.error(error.message),
  })

  if (archived) {
    return (
      <Alert
        type="info"
        showIcon
        title="档案已归档，不能再更正（入档即固定；一期没有撤销归档）"
      />
    )
  }

  /** 动过且与当前值不同的字段（'' 表示清空；后端把 null 收作清空） */
  const changedFieldKeys = (): SafetyCorrectionFieldKey[] =>
    CORRECTABLE_FIELDS.filter((key) => {
      if (!(key in personDraft)) return false
      return (personDraft[key]?.trim() ?? '') !== (detail[key] ?? '')
    })

  const buildPayload = (): SafetyCorrectionPayload | null => {
    const trimmedReason = reason.trim()
    if (!trimmedReason) {
      message.warning('更正原因必填：请写明为什么改')
      return null
    }
    const payload: SafetyCorrectionPayload = { reason: trimmedReason }

    const keys = changedFieldKeys()
    if (keys.length > 0) {
      const fields: SafetyCorrectionFields = {}
      for (const key of keys) {
        const next = personDraft[key]?.trim() ?? ''
        fields[key] = next === '' ? null : next
      }
      payload.fields = fields
    }

    const levelItems = filledLevelItems(levelDraft)
    if (levelItems.length > 0) {
      payload.levels = [
        {
          level_code: levelDraft.level_code,
          ...(levelDraft.start ? { training_start_date: levelDraft.start.format('YYYY-MM-DD') } : {}),
          ...(levelDraft.end ? { training_end_date: levelDraft.end.format('YYYY-MM-DD') } : {}),
          ...(levelItems.includes('hours') ? { actual_hours: levelDraft.hours ?? undefined } : {}),
        },
      ]
    }
    if (retakeLevel) payload.exam_resets = [{ level_code: retakeLevel }]
    if (reopenLevel) payload.exam_reopens = [{ level_code: reopenLevel }]
    if (signPoint) {
      const [level_code, sign_role] = signPoint.split('/')
      payload.sign_resets = [{ level_code, sign_role }]
    }

    if (!payload.fields && !payload.levels && !payload.exam_resets && !payload.exam_reopens && !payload.sign_resets) {
      message.warning('先填至少一项要更正的内容')
      return null
    }
    return payload
  }

  const consequences = (): string[] => {
    const lines: string[] = []
    const changed = changedFieldKeys()
    const personKeys = changed.filter((key) => key !== 'feishu_user_id')
    if (personKeys.length > 0) {
      lines.push(
        `更换${personKeys.map((key) => fieldLabel(key)).join('、')}：发给原人的卡作废、给新人补发；相关签字点作废重签`,
      )
    }
    if (changed.includes('feishu_user_id')) lines.push('员工飞书账号变更（含清空）：触达与签字解析都按新状态走')
    if (filledLevelItems(levelDraft).length > 0) {
      lines.push(
        `更正${LEVEL_NAMES[levelDraft.level_code]}培训记录：改了日期时，后续未确认级的预选日期会级联顺延`,
      )
    }
    if (retakeLevel) {
      lines.push(`重置${LEVEL_NAMES[retakeLevel]}补考：清除「次数用完」异常，立即新开一场并发邀请卡`)
    }
    if (reopenLevel) {
      lines.push(
        `重开${LEVEL_NAMES[reopenLevel]}考试：作废旧场次（旧链接失效），新开一场并发新链接邀请卡`,
      )
    }
    if (signPoint) {
      lines.push('重置签字点：删行重建，已取证的签字一并作废（证据留存），该级回「待签字」')
    }
    return lines
  }

  const handleSubmit = () => {
    const payload = buildPayload()
    if (payload === null) return
    const lines = consequences()
    modal.confirm({
      title: '确认提交这批更正？',
      content: (
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      ),
      okText: '确认更正',
      cancelText: '再看看',
      okButtonProps: { danger: Boolean(payload.exam_resets || payload.exam_reopens || payload.sign_resets) },
      onOk: () => submit.mutateAsync(payload),
    })
  }

  const collapseItems = [
    {
      key: 'person',
      label: '人员与账号（换人自动补卡、重签）',
      children: (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 12 }}>
          {CORRECTABLE_FIELDS.map((key) => {
            const current = detail[key]
            const changed = changedFieldKeys().includes(key)
            return (
              <div key={key}>
                <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>
                  {fieldLabel(key)}
                  <span style={{ marginLeft: 8 }}>当前：{current || '未填写'}</span>
                </div>
                <Input
                  allowClear
                  placeholder={current ? `改为（清空输入框＝置空）` : '填写'}
                  value={personDraft[key] ?? ''}
                  style={controlStyle}
                  onChange={(event) => setPersonDraft((draft) => ({ ...draft, [key]: event.target.value }))}
                  suffix={changed ? <Tag color="processing">改</Tag> : null}
                />
              </div>
            )
          })}
          <Alert
            type="warning"
            showIcon
            title="培训师或部门经理换人时：已发给原人的卡作废，给新人补发；其名下的签字点作废重签"
            style={{ gridColumn: '1 / -1' }}
          />
        </div>
      ),
    },
    {
      key: 'level',
      label: '培训记录（培训日期与实际学时）',
      children: (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>级次</div>
            <Select
              options={LEVEL_ORDER.map((code) => ({ value: code, label: LEVEL_NAMES[code] }))}
              value={levelDraft.level_code}
              onChange={(value: LevelCode) => setLevelDraft({ level_code: value })}
              style={controlStyle}
            />
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>
              培训开始日期（当前：{fmtDate(selectedLevel?.training_start_date)}）
            </div>
            <DatePicker
              value={levelDraft.start ?? null}
              onChange={(value) => setLevelDraft((draft) => ({ ...draft, start: value }))}
              style={controlStyle}
            />
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>
              培训结束日期（当前：{fmtDate(selectedLevel?.training_end_date)}）
            </div>
            <DatePicker
              value={levelDraft.end ?? null}
              onChange={(value) => setLevelDraft((draft) => ({ ...draft, end: value }))}
              style={controlStyle}
            />
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>
              实际学时（当前：{fmtHours(selectedLevel?.actual_hours)}；应修 {selectedLevel?.required_hours ?? '—'}）
            </div>
            <InputNumber
              min={0}
              step={0.5}
              value={levelDraft.hours ?? null}
              onChange={(value) => setLevelDraft((draft) => ({ ...draft, hours: value }))}
              style={controlStyle}
            />
          </div>
          <Alert
            type="info"
            showIcon
            title="培训日期要等培训师确认之后才能更正；实际学时要等该级完成且不少于应修学时（后端校验）"
            style={{ gridColumn: '1 / -1' }}
          />
        </div>
      ),
    },
    {
      key: 'exam',
      label: '考试处置（重置补考／重开考试）',
      children: (
        <div style={{ display: 'grid', gap: 12 }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>
              重置补考（级次须停在「待补考」、次数已用完、最新一场已取分不合格）
            </div>
            {retakeOptions.length > 0 ? (
              <Select
                allowClear
                placeholder="选择要重置补考的级次"
                options={retakeOptions}
                value={retakeLevel}
                onChange={(value: LevelCode | undefined) => setRetakeLevel(value)}
                style={controlStyle}
              />
            ) : (
              <Alert type="info" showIcon title="没有停在「待补考」的级次，不用重置" />
            )}
          </div>
          <div>
            <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>
              重开考试（级次停「待成绩回流」、最新一场「待作答」却一直没取到分：链接已作废，另开一场）
            </div>
            {reopenOptions.length > 0 ? (
              <Select
                allowClear
                placeholder="选择要重开考试的级次"
                options={reopenOptions}
                value={reopenLevel}
                onChange={(value: LevelCode | undefined) => setReopenLevel(value)}
                style={controlStyle}
              />
            ) : (
              <Alert type="info" showIcon title="没有卡在「待成绩回流」且取不到分的级次，不用重开" />
            )}
          </div>
        </div>
      ),
    },
    {
      key: 'sign',
      label: '签字点重置（删行重建、重发签字卡）',
      children: signOptions.length > 0 ? (
        <Select
          allowClear
          placeholder="选择要重置的签字点"
          options={signOptions}
          value={signPoint}
          onChange={(value: string | undefined) => setSignPoint(value)}
          style={controlStyle}
        />
      ) : (
        <Alert type="info" showIcon title="没有可重置的签字点" />
      ),
    },
  ]

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Alert
        type="warning"
        showIcon
        title="更正不改历史：原值、新值、操作人、时间、原因全部留痕；签字与考试记录是合规存证，作废重建会留证据"
      />
      <Collapse defaultActiveKey={['person']} items={collapseItems} />
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div>
          <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 2 }}>更正原因（必填，进变更记录）</div>
          <Input.TextArea
            rows={2}
            maxLength={256}
            showCount
            placeholder="例如：部门补配了安全员／培训日期填错了／员工链接被用掉但取不到分"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
          />
        </div>
        <Button
          type="primary"
          onClick={handleSubmit}
          loading={submit.isPending}
          disabled={archived}
          style={{ minHeight: 44, alignSelf: 'flex-start', minWidth: 160 }}
        >
          提交更正
        </Button>
      </div>
    </Space>
  )
}
