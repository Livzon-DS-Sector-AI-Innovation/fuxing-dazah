'use client'

// 系统配置 →「多维表格同步」：员工档案、定编数、离职台账的数据来源。
// 绑定飞书多维表格后，员工档案以该表为唯一数据源单向同步（每天 16:00 自动对账，可随时「立即同步」），
// 员工档案页转为只读展示。保存 / 立即同步由后端按系统配置权限把关。
// 初始配置由页面在服务端取好传入，避免进页面再多一次请求。

import { useCallback, useState } from 'react'
import { Alert, App, Button, Collapse, Form, Input, Switch, Tag } from 'antd'
import { CloudSyncOutlined, InfoCircleOutlined, ReloadOutlined, SaveOutlined, SyncOutlined } from '@ant-design/icons'
import { fetchEmployeeSyncConfig, saveEmployeeSyncConfig, triggerEmployeeSync } from '@/actions/hr'
import { formatDateTime } from '@/lib/hr'
import type { EmployeeSyncConfig } from '@/types/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

/** 从 unknown 错误中提取可展示文案 */
function errMsg(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

const stripEmojiPrefix = (name: string) => name.replace(/^[\p{Extended_Pictographic}\u200d\ufe0f\s]+/u, '')

interface EmployeeSyncSettingsProps {
  /** 服务端直取的初始配置 */
  initialConfig: EmployeeSyncConfig | null
}

export default function EmployeeSyncSettings({ initialConfig }: EmployeeSyncSettingsProps) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  const [cfg, setCfg] = useState<EmployeeSyncConfig | null>(initialConfig)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [syncResult, setSyncResult] = useState<string | null>(null)

  // 刷新状态只更新状态条，不动表单里还没保存的输入
  const loadConfig = useCallback(async () => {
    setLoading(true)
    try {
      const d = await fetchEmployeeSyncConfig()
      setCfg(d.data)
    } catch (err) {
      message.error(errMsg(err, '加载同步配置失败'))
    } finally {
      setLoading(false)
    }
  }, [message])

  const handleSave = async () => {
    let values
    try {
      values = await form.validateFields()
    } catch {
      return // 校验失败只走表单行内提示
    }
    setSaving(true)
    try {
      const d = await saveEmployeeSyncConfig(values)
      setCfg(d.data)
      message.success('同步配置已保存')
      if (!d.data?.column_report?.has_employee_number) {
        message.warning('源表中未识别到「工号」列，同步将无法写入，请检查列名', 8)
      }
    } catch (err) {
      message.error(errMsg(err, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  /** 手动对账一次：结果是本次新增 / 更新 / 删除的条数，就地显示在状态条上 */
  const handleSyncNow = async () => {
    setSyncing(true)
    setSyncResult(null)
    try {
      const d = await triggerEmployeeSync()
      const s = d.data || {}
      setSyncResult(`本次同步：新增 ${s.created ?? 0}，更新 ${s.updated ?? 0}，删除 ${s.deleted ?? 0}，共 ${s.total ?? 0} 条`)
      void loadConfig()
    } catch (err) {
      message.error(errMsg(err, '同步失败'))
    } finally {
      setSyncing(false)
    }
  }

  const stats = cfg?.last_stats
  const report = cfg?.column_report
  const sourceName = cfg?.source_table_name ? stripEmojiPrefix(cfg.source_table_name) : ''
  const syncErrors = stats?.errors && stats.errors.length > 0 ? stats.errors : []

  return (
    <SettingsSection
      title="多维表格同步"
      description={(
        <>
          员工档案、定编数与离职台账的数据来源，绑定后每天 16:00 自动对账一次。
          启用后员工档案在飞书多维表格里维护；培训用的脱敏名单在「培训管理 → 培训人员名单」查看。
        </>
      )}
    >
      <div className={styles.statusStrip}>
        <div className={styles.statusRow}>
          <span className={styles.statusText}>
            <span className={cfg?.enabled ? `${styles.statusDot} ${styles.statusDotOn}` : styles.statusDot} aria-hidden="true" />
            {cfg?.enabled ? '已启用' : '未启用'}
          </span>
          <span className={styles.statusMeta}>
            {cfg?.enabled
              ? <>源表{sourceName ? `「${sourceName}」` : ''} · {cfg.last_sync_at ? `上次同步 ${formatDateTime(cfg.last_sync_at)}` : '尚未同步'}</>
              : '启用后员工档案页转为只读展示'}
          </span>
          <div className={styles.statusActions}>
            <Button icon={<ReloadOutlined />} aria-label="刷新同步状态" title="刷新状态" onClick={() => void loadConfig()} loading={loading} />
            <Button icon={<SyncOutlined />} loading={syncing} disabled={!cfg?.enabled} onClick={() => void handleSyncNow()}>
              立即同步
            </Button>
          </div>
        </div>
        {syncResult && <div className={styles.syncResult} role="status">{syncResult}</div>}
      </div>

      {stats?.headcount?.error && (
        <Alert type="error" showIcon style={{ marginBottom: 16 }} title="上次同步未能拉取定编数表" description={stats.headcount.error} />
      )}
      {stats?.departures?.error && (
        <Alert type="error" showIcon style={{ marginBottom: 16 }} title="上次同步未能拉取离职人员管理表" description={stats.departures.error} />
      )}
      {syncErrors.length > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          title={`上次同步有 ${syncErrors.length} 条记录出错`}
          description={<ul className="m-0 max-h-32 list-disc overflow-auto pl-4">{syncErrors.slice(0, 20).map((e, i) => <li key={i}>{e}</li>)}</ul>}
        />
      )}

      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>绑定数据表</h3>
            <p className={styles.panelMeta}>
              直接粘贴飞书多维表格里对应数据表的链接，系统自动提取。
              {cfg && (
                <>
                  {' '}
                  当前绑定：定编数表 {cfg.headcount_table_id ? (cfg.headcount_table_name || cfg.headcount_table_id) : '未绑定'}，
                  离职人员管理表 {cfg.departure_table_id ? (cfg.departure_table_name || cfg.departure_table_id) : '未绑定'}。
                </>
              )}
            </p>
          </div>
        </div>
        <Form
          form={form}
          layout="vertical"
          className={styles.formGrid}
          initialValues={{
            enabled: initialConfig?.enabled ?? false,
            app_token: initialConfig?.app_token ?? '',
            source_table_id: initialConfig?.source_table_id ?? '',
            headcount_table_id: initialConfig?.headcount_table_id ?? '',
            departure_table_id: initialConfig?.departure_table_id ?? '',
          }}
        >
          <Form.Item
            name="app_token"
            className={styles.formSpan2}
            label="多维表格链接"
            tooltip="支持直接粘贴飞书多维表格完整链接，自动提取 app_token"
            rules={[{ required: true, message: '请填写多维表格链接或 app_token' }]}
          >
            <Input placeholder="粘贴多维表格链接或 app_token，如 Bic6bL8HH..." autoComplete="off" allowClear />
          </Form.Item>
          <Form.Item
            name="source_table_id"
            className={styles.formSpan2}
            label="员工档案源数据表"
            tooltip="支持直接粘贴表格完整链接（自动提取 table= 参数）或 tbl 开头的 table_id"
            rules={[{ required: true, message: '请填写员工档案源数据表' }]}
          >
            <Input placeholder="粘贴数据表链接或 table_id，如 tbl18mDH..." autoComplete="off" allowClear />
          </Form.Item>
          <Form.Item
            name="headcount_table_id"
            label="定编数数据表（可选）"
            tooltip="同一 Base 中的定编数表（需含「部门」「部门定编」列）；绑定后每次同步顺带拉取，留空即不同步"
          >
            <Input placeholder="粘贴定编数表链接或 table_id" autoComplete="off" allowClear />
          </Form.Item>
          <Form.Item
            name="departure_table_id"
            label="离职人员管理表（可选）"
            tooltip="同一 Base 中的离职人员管理表（需含「工号」「姓名」「离职日期」列）；绑定后同步至离职台账，留空即不同步"
          >
            <Input placeholder="粘贴离职人员管理表链接或 table_id" autoComplete="off" allowClear />
          </Form.Item>
          <Form.Item className={styles.formSpan2}>
            <div className={styles.switchRow}>
              <Form.Item name="enabled" valuePropName="checked" noStyle>
                <Switch checkedChildren="启用" unCheckedChildren="停用" aria-label="启用同步" />
              </Form.Item>
              <div className={styles.switchRowText}>
                <div className={styles.switchRowTitle}>启用同步</div>
                <div className={styles.switchRowDesc}>启用后系统内员工档案不再支持新建 / 编辑 / Excel 上传，请在飞书表中维护。</div>
              </div>
            </div>
          </Form.Item>
        </Form>

        <div className={`${styles.footer} ${styles.footerFlush}`}>
          <span className={styles.footerHint}>保存时会读取源表表头，校验字段能否识别。</span>
          <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={() => void handleSave()}>
            保存并校验
          </Button>
        </div>
      </div>

      {cfg && (report?.mapped_count || 0) > 0 && report && (
        <Collapse
          className={styles.collapse}
          items={[{
            key: 'columns',
            label: (
              <span className="inline-flex items-center gap-2">
                <CloudSyncOutlined className="text-[var(--color-steel)]" />
                源表字段识别（{report.mapped_count} 列已识别）
              </span>
            ),
            children: (
              <>
                <p className="m-0 mb-1 text-[13px] text-[var(--color-steel)]">已识别（同步进员工档案）</p>
                <div className={styles.tagFlow}>
                  {report.mapped.map((c) => <Tag key={c} color="blue">{c}</Tag>)}
                </div>
                {report.ignored.length > 0 && (
                  <>
                    <p className="m-0 mb-1 text-[13px] text-[var(--color-steel)]">忽略的列（与系统字段无对应）</p>
                    <div className={styles.tagFlow}>
                      {report.ignored.map((c) => <Tag key={c}>{c}</Tag>)}
                    </div>
                  </>
                )}
                <p className="m-0 flex items-start gap-1.5 text-[13px] text-[var(--color-slate)]">
                  <InfoCircleOutlined className="mt-0.5 text-[var(--color-steel)]" />
                  台账、Word 打印等系统功能读取本地全量档案，不受脱敏名单影响。
                </p>
              </>
            ),
          }]}
        />
      )}
    </SettingsSection>
  )
}
