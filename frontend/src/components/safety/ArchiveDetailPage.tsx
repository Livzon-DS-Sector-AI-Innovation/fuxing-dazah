'use client'

import { useRouter } from 'next/navigation'
import { Alert, App, Button, Card, Space, Spin, Table, Tag } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, DownloadOutlined, ReloadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { usePermission } from '@/hooks/usePermission'
import {
  downloadBlob,
  exportSafetyArchivePdf,
  fetchSafetyArchive,
  retrySafetyArchiveAccess,
  safetyArchiveKey,
} from '@/lib/api/safety'
import { LEVEL_NAMES, type ChangeLog, type LevelProgress, type SafetyArchiveDetail, type TrainerCandidate } from '@/types/safety'
import { CardDeliveryTable } from './CardDeliveryTable'
import { CorrectionsPanel } from './CorrectionsPanel'
import { ExamSessionTable } from './ExamSessionTable'
import { SignatureTable } from './SignatureTable'
import { TrainingRecordsCard } from './TrainingRecords'
import {
  AccessPill,
  ArchiveStatusPill,
  Field,
  LevelStatusPill,
  PILL,
  TransitPill,
  fieldGrid,
  fieldLabel,
  fmtDate,
  fmtDateTime,
  fmtHours,
  pageStyle,
} from './shared'

const LEVEL_ORDER = ['company', 'department', 'team']
const cardStyle = { marginBottom: 16, borderRadius: 12 }
const sectionStyles = { header: { padding: '8px 20px', minHeight: 52 }, body: { padding: 20 } }

/** 员工对进度总表本人那一行的查看权限；没开通时，有管理权限的可以点「重试」。 */
function EmployeeAccessField({ archive }: { archive: SafetyArchiveDetail }) {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const queryClient = useQueryClient()
  const retry = useMutation({
    mutationFn: () => retrySafetyArchiveAccess(archive.id),
    onSuccess: () => {
      message.success('已安排重试，稍后刷新看结果')
      return queryClient.invalidateQueries({ queryKey: safetyArchiveKey(archive.id) })
    },
    onError: (error: Error) => message.error(error.message),
  })

  return (
    <Field label="员工查看权限">
      <Space size={6} wrap>
        <AccessPill access={archive.access} />
        {hasPermission('safety:archive:manage') && !archive.access.granted_to ? (
          <Button type="link" size="small" loading={retry.isPending} onClick={() => retry.mutate()}>
            重试
          </Button>
        ) : null}
      </Space>
    </Field>
  )
}

function AccountState({ userId }: { userId: string | null }) {
  return userId ? <span style={PILL.success}>账号已解析</span> : <span style={PILL.error}>账号未解析</span>
}

function TrainerField({ label, name, userId }: { label: string; name: string | null; userId: string | null }) {
  return (
    <Field label={label}>
      <Space size={6} wrap>
        <span>{name ?? '未定'}</span>
        {name ? <AccountState userId={userId} /> : null}
      </Space>
    </Field>
  )
}

function Candidates({ candidates }: { candidates: TrainerCandidate[] }) {
  if (candidates.length === 0) return <span style={{ color: 'var(--color-steel)' }}>没有候选</span>
  return (
    <Space size={[8, 8]} wrap>
      {candidates.map((candidate, index) => (
        <Tag key={`${candidate.employee_number ?? candidate.name}-${index}`}>
          {candidate.name}
          {candidate.position ? `（${candidate.position}）` : ''} · {candidate.source_rule}
        </Tag>
      ))}
    </Space>
  )
}

const levelColumns: ColumnsType<LevelProgress> = [
  { title: '级次', dataIndex: 'level_code', width: 100, render: (value: string) => LEVEL_NAMES[value as keyof typeof LEVEL_NAMES] ?? value },
  { title: '状态', dataIndex: 'level_status', width: 120, render: (value: string) => <LevelStatusPill status={value} /> },
  { title: '应修学时', dataIndex: 'required_hours', width: 100, align: 'right' },
  { title: '实际学时', dataIndex: 'actual_hours', width: 100, align: 'right', render: (value: string | number | null) => fmtHours(value) },
  { title: '选中培训日', dataIndex: 'scheduled_dates', width: 220, render: (value: string[] | null) => (value?.length ? value.join('、') : '—') },
  { title: '确认培训师', dataIndex: 'trainer_confirmed_name', width: 140, render: (value: string | null) => value ?? '—' },
  { title: '本级完成日', dataIndex: 'level_completed_date', width: 130, render: (value: string | null) => fmtDate(value) },
  { title: '内容版本', dataIndex: 'training_content_version', width: 120, render: (value: string | null) => value ?? '—' },
]

const logColumns: ColumnsType<ChangeLog> = [
  { title: '时间', dataIndex: 'changed_at', width: 160, render: (value: string) => fmtDateTime(value) },
  { title: '字段', dataIndex: 'field_name', width: 180, render: (value: string) => fieldLabel(value) },
  { title: '原值', dataIndex: 'old_value', render: (value: string | null) => value ?? '—' },
  { title: '新值', dataIndex: 'new_value', render: (value: string | null) => value ?? '—' },
  { title: '操作人', dataIndex: 'operator_name', width: 120 },
  { title: '原因', dataIndex: 'reason', width: 180, render: (value: string | null) => value ?? '—' },
]

export function ArchiveDetailPage({ id }: { id: string }) {
  const router = useRouter()
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const detailQuery = useQuery({ queryKey: safetyArchiveKey(id), queryFn: () => fetchSafetyArchive(id) })
  const detail = detailQuery.data
  const exportPdf = useMutation({
    mutationFn: () => exportSafetyArchivePdf(id),
    onSuccess: (blob) => {
      const name = detail ? `三级培训档案_${detail.name}_${detail.archive_no}.pdf` : '三级培训档案.pdf'
      downloadBlob(blob, name)
      message.success('已导出（未归档的档案每页带「未归档·预览」标记）')
    },
    onError: (error: Error) => message.error(error.message),
  })

  if (detailQuery.error) {
    return (
      <Alert
        type="error"
        showIcon
        title="档案加载失败"
        description={detailQuery.error.message}
        action={
          <Button icon={<ArrowLeftOutlined />} onClick={() => router.push('/safety')}>
            返回列表
          </Button>
        }
        style={{ maxWidth: 720, margin: '48px auto' }}
      />
    )
  }
  if (!detail) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', padding: 96 }}>
        <Spin />
      </div>
    )
  }

  const issues = detail.issues ?? []
  const levels = [...detail.levels].sort((a, b) => LEVEL_ORDER.indexOf(a.level_code) - LEVEL_ORDER.indexOf(b.level_code))

  return (
    <div style={pageStyle}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 16, flexWrap: 'wrap' }}>
        <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => router.push('/safety')}>
          培训档案
        </Button>
        <span style={{ fontSize: 18, fontWeight: 600 }}>{detail.archive_no}</span>
        <span style={{ fontSize: 16 }}>{detail.name}</span>
        <ArchiveStatusPill status={detail.overall_status} />
        <span style={{ flex: 1 }} />
        {hasPermission('safety:archive:manage') && (
          <Button
            icon={<DownloadOutlined />}
            onClick={() => exportPdf.mutate()}
            loading={exportPdf.isPending}
          >
            导出档案
          </Button>
        )}
        <Button icon={<ReloadOutlined />} onClick={() => detailQuery.refetch()} loading={detailQuery.isFetching}>
          刷新
        </Button>
      </div>

      {issues.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`${issues.length} 项待补正`}
          description={
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {issues.map((issue) => (
                <li key={issue.code}>
                  {issue.message}
                  {issue.field ? <span style={{ color: 'var(--color-steel)' }}>（{fieldLabel(issue.field)}）</span> : null}
                </li>
              ))}
            </ul>
          }
          style={{ marginBottom: 16, borderRadius: 12 }}
        />
      )}

      <Card size="small" title="员工信息" style={cardStyle} styles={sectionStyles}>
        <div style={fieldGrid(4)}>
          <Field label="姓名">{detail.name}</Field>
          <Field label="工号">{detail.employee_number}</Field>
          <Field label="部门">{detail.department}</Field>
          <Field label="班组">{detail.team}</Field>
          <Field label="岗位">{detail.position}</Field>
          <Field label="用工性质">{detail.employment_type}</Field>
          <Field label="入职日期">{fmtDate(detail.hire_date)}</Field>
          <Field label="员工飞书账号">
            <AccountState userId={detail.feishu_user_id} />
          </Field>
        </div>
      </Card>

      <Card size="small" title="培训师与部门经理" style={cardStyle} styles={sectionStyles}>
        <div style={fieldGrid(2)}>
          <TrainerField label="公司级培训师" name={detail.company_trainer_name} userId={detail.company_trainer_feishu_user_id} />
          <TrainerField label="部门级培训师" name={detail.department_trainer_name} userId={detail.department_trainer_feishu_user_id} />
          <TrainerField label="部门经理" name={detail.department_manager_name} userId={detail.department_manager_feishu_user_id} />
          <TrainerField label="班组级培训师（拟定，待确认）" name={detail.team_trainer_name} userId={detail.team_trainer_feishu_user_id} />
        </div>
      </Card>

      <Card
        size="small"
        title="三级培训进度"
        style={cardStyle}
        styles={sectionStyles}
        extra={<span style={{ fontSize: 12, color: 'var(--color-steel)' }}>点开一级查看培训内容清单与班组级候选</span>}
      >
        <Table<LevelProgress>
          rowKey="id"
          size="small"
          pagination={false}
          columns={levelColumns}
          dataSource={levels}
          scroll={{ x: 1030 }}
          expandable={{
            expandedRowRender: (row) => (
              <div style={{ display: 'grid', gridTemplateColumns: '3fr 2fr', gap: 20 }}>
                <div>
                  <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 4 }}>
                    培训内容清单（版本 {row.training_content_version ?? '—'}，入档时的快照）
                  </div>
                  <ol style={{ margin: 0, paddingLeft: 20 }}>
                    {(row.training_content_snapshot ?? []).map((item) => (
                      <li key={item.item_no}>{item.text}</li>
                    ))}
                  </ol>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: 'var(--color-steel)', marginBottom: 4 }}>班组级培训师候选</div>
                  <Candidates candidates={row.trainer_candidates ?? []} />
                </div>
              </div>
            ),
          }}
        />
      </Card>

      <TrainingRecordsCard archiveId={detail.id} />

      <Card
        size="small"
        title="考试记录"
        style={cardStyle}
        styles={sectionStyles}
        extra={<span style={{ fontSize: 12, color: 'var(--color-steel)' }}>每次尝试一行；取到分自动判合格与否，合格即放行下一级</span>}
      >
        <ExamSessionTable archiveId={detail.id} sessions={detail.exam_sessions ?? []} />
      </Card>

      <Card
        size="small"
        title="签字存证"
        style={cardStyle}
        styles={sectionStyles}
        extra={<span style={{ fontSize: 12, color: 'var(--color-steel)' }}>七个签字点：本人手写签名，平台取证后本级才完成</span>}
      >
        <SignatureTable archiveId={detail.id} records={detail.sign_records ?? []} />
      </Card>

      <Card
        size="small"
        title="上岗证与归档"
        style={cardStyle}
        styles={sectionStyles}
      >
        <div style={fieldGrid(3)}>
          <Field label="批准上岗日期">{detail.approved_work_date ?? '—'}</Field>
          <Field label="归档时间">{fmtDateTime(detail.archived_at)}</Field>
          <Field label="归档操作人">{detail.archived_by_name ?? '—'}</Field>
        </div>
      </Card>

      <Card size="small" title="中转表与查看权限" style={cardStyle} styles={sectionStyles}>
        <div style={fieldGrid(3)}>
          <Field label="同步状态"><TransitPill archive={detail} /></Field>
          <Field label="同步时间">{fmtDateTime(detail.transit_synced_at)}</Field>
          {/* 进度总表里还没有这一行时谈不上授权，不显示 */}
          {detail.transit_progress_record_id ? <EmployeeAccessField archive={detail} /> : null}
          <Field label="同步出错信息" span={3}>
            {detail.transit_sync_error}
          </Field>
          {detail.access.error ? (
            <Field label="授权出错信息" span={3}>
              {detail.access.error}
            </Field>
          ) : null}
        </div>
      </Card>

      <Card
        size="small"
        title="卡片投递"
        style={cardStyle}
        styles={sectionStyles}
        extra={<span style={{ fontSize: 12, color: 'var(--color-steel)' }}>飞书里说没收到卡，就在这里看发给谁了、重发一张</span>}
      >
        <CardDeliveryTable archiveId={detail.id} cards={detail.cards} />
      </Card>

      {hasPermission('safety:archive:manage') && (
        <Card
          size="small"
          title="档案更正"
          style={cardStyle}
          styles={sectionStyles}
          extra={<span style={{ fontSize: 12, color: 'var(--color-steel)' }}>更正必填原因、逐条留痕；入档即固定，归档后不可更正</span>}
        >
          <CorrectionsPanel detail={detail} />
        </Card>
      )}

      <Card size="small" title="变更记录" style={cardStyle} styles={sectionStyles}>
        <Table<ChangeLog>
          rowKey="id"
          size="small"
          pagination={false}
          columns={logColumns}
          dataSource={detail.change_logs}
          scroll={{ x: 900 }}
          locale={{ emptyText: '入档后没有修改过' }}
        />
      </Card>
    </div>
  )
}
