'use client'

// 系统配置 →「离职办理」：离职审批、清退交接走飞书审批还是站内登记，以及清退清单、发起时限与催办提醒。
// 配置存后端 system_settings KV，后端在发起审批、开具证明和定时任务运行前读取：
// - hr_offboarding.*                        审批定义编码（按职级分轨）/ 通知 / 提前天数 / 清退清单
// - hr_reminder.offboarding_lead.*          离职发起时限提醒（每天 09:20）
// - hr_reminder.offboarding_clearance_due.* 离职手续催办（每天 09:30）
// 全部可缺省：不配任何审批定义也能跑，审批环节走「站内登记办结」。
// 系统只部署在公司内网，员工在手机 / 外网打不开本系统的链接：没有签字页地址之类的配置，
// 员工签收到人事办公室在公司电脑上手写签名，或在纸质件上签字后登记。

import { useEffect, useState } from 'react'
import { CheckCircleOutlined, CloudOutlined } from '@ant-design/icons'
import { App, Button, Collapse, Form, Input, Spin, Switch } from 'antd'
import { getSystemSettings, updateSystemSettings } from '@/actions/hr'
import type { ClearanceCategory } from '@/types/hr'
import { NumberField } from './fields'
import ReceiverSelect from './ReceiverSelect'
import SettingsSection from './SettingsSection'
import { RulePanel, TestButton, useReminderTest } from './RulePanel'
import styles from './settings.module.css'

const KEYS = {
  resignStaff: 'hr_offboarding.resignation_approval_code_staff',
  resignDirector: 'hr_offboarding.resignation_approval_code_director',
  clearanceStaff: 'hr_offboarding.clearance_approval_code_staff',
  clearanceDirector: 'hr_offboarding.clearance_approval_code_director',
  directorLevels: 'hr_offboarding.director_levels',
  hrCopy: 'hr_offboarding.hr_copy_open_ids',
  contact: 'hr_offboarding.contact_info',
  leadResigned: 'hr_offboarding.lead_warn_days_resigned',
  leadProbation: 'hr_offboarding.lead_warn_days_probation',
  clearanceItems: 'hr_offboarding.clearance_items',
  leadEnabled: 'hr_reminder.offboarding_lead.enabled',
  leadReceivers: 'hr_reminder.offboarding_lead.open_ids',
  leadAhead: 'hr_reminder.offboarding_lead.days_ahead',
  clearanceEnabled: 'hr_reminder.offboarding_clearance_due.enabled',
  clearanceReceivers: 'hr_reminder.offboarding_clearance_due.open_ids',
} as const

const DEFAULTS = { resigned: 30, probation: 3, leadAhead: 7 }

const CLEARANCE_KEYS: ClearanceCategory[] = ['admin', 'finance', 'hr', 'work']
const CLEARANCE_LABELS: Record<ClearanceCategory, string> = {
  admin: '行政后勤部', finance: '财务部', hr: '人力资源部', work: '工作部门',
}
// 需求列明的默认清单；配置留空时后端就用这份
const CLEARANCE_DEFAULTS: Record<ClearanceCategory, string> = {
  admin: '宿舍钥匙\n寝室个人物品\n饭卡余额\n通信补贴\n车辆通行证\n办公室钥匙\n工本费',
  finance: '电脑等电子设备\nU盘\n个人欠款',
  hr: '社保医保公积金\n厂牌考勤卡\n培训费\n违约金\n工资结算至',
  work: '业务往来\n考勤统计\n劳保用品\n工作服\n岗位技术资料',
}

type ClearanceItemsText = Record<ClearanceCategory, string>

interface FormValues {
  resignation_approval_code_staff: string
  resignation_approval_code_director: string
  clearance_approval_code_staff: string
  clearance_approval_code_director: string
  director_levels: string
  hr_copy_open_ids: string[]
  contact_info: string
  lead_warn_days_resigned: number | null
  lead_warn_days_probation: number | null
  clearance_items: ClearanceItemsText
  lead_enabled: boolean
  lead_receivers: string[]
  lead_days_ahead: number | null
  clearance_enabled: boolean
  clearance_receivers: string[]
}

const splitReceivers = (value: unknown): string[] =>
  typeof value === 'string' ? value.split(',').map((s) => s.trim()).filter(Boolean) : []

/** 清退清单文本 → 事项数组：换行、逗号、顿号、分号都当分隔符 */
const itemLines = (text: string): string[] =>
  text.split(/[\n，,、;；]+/).map((s) => s.trim()).filter(Boolean)

/** 库里的清退清单 JSON → 四个部门的文本框内容；没配或配坏了都给空（= 用默认清单） */
function parseClearanceItems(raw: unknown): ClearanceItemsText {
  const empty: ClearanceItemsText = { admin: '', finance: '', hr: '', work: '' }
  if (typeof raw !== 'string' || !raw.trim()) return empty
  try {
    const obj = JSON.parse(raw) as Record<string, unknown> | null
    return Object.fromEntries(CLEARANCE_KEYS.map((key) => [
      key, Array.isArray(obj?.[key]) ? (obj[key] as unknown[]).join('\n') : '',
    ])) as ClearanceItemsText
  } catch {
    return empty
  }
}

/** 文本框内容 → 库里的 JSON；四个部门都没填就存空串（= 恢复默认清单） */
function serializeClearanceItems(value: ClearanceItemsText): string {
  const obj = Object.fromEntries(
    CLEARANCE_KEYS.map((key) => [key, itemLines(value[key] || '')]).filter(([, items]) => items.length),
  )
  return Object.keys(obj).length ? JSON.stringify(obj) : ''
}

function positiveInt(value: unknown, fallback: number): number {
  const parsed = parseInt(typeof value === 'string' ? value : '', 10)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback
}

/** 哪些审批环节接了飞书（按编码是否填写判断），决定页首的说明文案 */
function configuredStages(values: Pick<FormValues,
  'resignation_approval_code_staff' | 'resignation_approval_code_director'
  | 'clearance_approval_code_staff' | 'clearance_approval_code_director'>) {
  return {
    resignation: Boolean(values.resignation_approval_code_staff.trim() || values.resignation_approval_code_director.trim()),
    clearance: Boolean(values.clearance_approval_code_staff.trim() || values.clearance_approval_code_director.trim()),
  }
}

export default function OffboardingSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()
  // 配置取回后再挂载表单并用 initialValues 回填
  const [initial, setInitial] = useState<FormValues | null>(null)
  const [saving, setSaving] = useState(false)
  const [stages, setStages] = useState({ resignation: false, clearance: false })
  const { testingKind, test } = useReminderTest()

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const res = await getSystemSettings()
        if (cancelled) return
        const kv = (res.data || {}) as Record<string, unknown>
        const text = (key: string) => (typeof kv[key] === 'string' ? (kv[key] as string) : '')
        const values: FormValues = {
          resignation_approval_code_staff: text(KEYS.resignStaff),
          resignation_approval_code_director: text(KEYS.resignDirector),
          clearance_approval_code_staff: text(KEYS.clearanceStaff),
          clearance_approval_code_director: text(KEYS.clearanceDirector),
          director_levels: text(KEYS.directorLevels),
          hr_copy_open_ids: splitReceivers(kv[KEYS.hrCopy]),
          contact_info: text(KEYS.contact),
          lead_warn_days_resigned: positiveInt(kv[KEYS.leadResigned], DEFAULTS.resigned),
          lead_warn_days_probation: positiveInt(kv[KEYS.leadProbation], DEFAULTS.probation),
          clearance_items: parseClearanceItems(kv[KEYS.clearanceItems]),
          lead_enabled: text(KEYS.leadEnabled) !== 'false',
          lead_receivers: splitReceivers(kv[KEYS.leadReceivers]),
          lead_days_ahead: positiveInt(kv[KEYS.leadAhead], DEFAULTS.leadAhead),
          clearance_enabled: text(KEYS.clearanceEnabled) !== 'false',
          clearance_receivers: splitReceivers(kv[KEYS.clearanceReceivers]),
        }
        setStages(configuredStages(values))
        setInitial(values)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载离职管理配置失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const save = async (values: FormValues) => {
    setSaving(true)
    try {
      await updateSystemSettings({
        [KEYS.resignStaff]: values.resignation_approval_code_staff.trim(),
        [KEYS.resignDirector]: values.resignation_approval_code_director.trim(),
        [KEYS.clearanceStaff]: values.clearance_approval_code_staff.trim(),
        [KEYS.clearanceDirector]: values.clearance_approval_code_director.trim(),
        [KEYS.directorLevels]: values.director_levels.trim(),
        [KEYS.hrCopy]: values.hr_copy_open_ids.join(','),
        [KEYS.contact]: values.contact_info.trim(),
        [KEYS.leadResigned]: String(values.lead_warn_days_resigned ?? DEFAULTS.resigned),
        [KEYS.leadProbation]: String(values.lead_warn_days_probation ?? DEFAULTS.probation),
        [KEYS.clearanceItems]: serializeClearanceItems(values.clearance_items),
        [KEYS.leadEnabled]: values.lead_enabled ? 'true' : 'false',
        [KEYS.leadReceivers]: values.lead_receivers.join(','),
        [KEYS.leadAhead]: String(values.lead_days_ahead ?? DEFAULTS.leadAhead),
        [KEYS.clearanceEnabled]: values.clearance_enabled ? 'true' : 'false',
        [KEYS.clearanceReceivers]: values.clearance_receivers.join(','),
      })
      setStages(configuredStages(values))
      message.success('已保存')
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const someStage = stages.resignation || stages.clearance

  return (
    <SettingsSection
      title="离职办理"
      description="离职审批与清退交接走飞书审批还是站内登记，以及各部门的清退清单、发起时限和催办提醒。"
    >
      {!initial ? (
        <div className={`${styles.panel} ${styles.emptyHint}`}>
          <Spin size="small" /> 正在加载配置…
        </div>
      ) : (
        <Form<FormValues> form={form} layout="vertical" initialValues={initial} onFinish={(values) => void save(values)}>
          <div className={`${styles.panel} ${styles.note}`} role="status">
            <span className={styles.noteIcon} aria-hidden="true">
              {someStage ? <CloudOutlined /> : <CheckCircleOutlined />}
            </span>
            <span>
              <b className="font-semibold text-[var(--color-ink)]">
                {stages.resignation && stages.clearance
                  ? '离职审批与清退会签均已接飞书审批'
                  : someStage
                    ? `已接飞书审批：${[stages.resignation && '离职审批', stages.clearance && '清退会签'].filter(Boolean).join('、')}；其余环节走站内登记`
                    : '审批当前在系统内办理（默认方式），无需额外配置'}
              </b>
              <br />
              {someStage
                ? '填了编码的环节在发起后自动创建飞书审批，办结后约 15 分钟内自动推进；没填的环节由 HR 在办理抽屉里「登记办结」。'
                : 'HR 发起后，部门负责人线下审批，审批通过后在办理抽屉里「登记办结」即可推进。'}
            </span>
          </div>

          <div className={styles.panel}>
            <div className={styles.group}>
              <h3 className={styles.groupTitle}>飞书审批（可选）</h3>
              <p className="m-0 mb-3 text-[13px] text-[var(--color-steel)]">
                填了审批定义编码的环节走飞书审批；留空的环节由 HR 在办理抽屉里「登记办结」。
              </p>
              <div className={styles.formGrid}>
                <Form.Item
                  name="resignation_approval_code_staff"
                  label="离职审批 · 一般员工至 M4"
                >
                  <Input maxLength={64} placeholder="飞书审批定义编码" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="resignation_approval_code_director"
                  label="离职审批 · M5 及以上（总监级）"
                >
                  <Input maxLength={64} placeholder="飞书审批定义编码" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="clearance_approval_code_staff"
                  label="清退交接 · 一般员工至 M4"
                  tooltip="部门审批办结后，到建议发起日（离职日前 2 天）自动发起；留空 = 站内登记各部门清退情况"
                >
                  <Input maxLength={64} placeholder="飞书审批定义编码" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="clearance_approval_code_director"
                  label="清退交接 · M5 及以上（总监级）"
                  tooltip="留空 = 该职级也走站内登记"
                >
                  <Input maxLength={64} placeholder="飞书审批定义编码" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="director_levels"
                  className={styles.formSpan2}
                  label="总监级职级前缀"
                  extra="职级以这些前缀开头的员工走「M5 及以上」那一套审批，其余走一般员工那一套；逗号分隔"
                >
                  <Input maxLength={128} placeholder="M5,M6,M7,M8" allowClear autoComplete="off" />
                </Form.Item>
              </div>
              <Collapse
                ghost
                size="small"
                items={[{
                  key: 'fields',
                  label: <span className="text-[13px] text-[var(--color-slate)]">审批定义的控件名约定（人事在飞书审批后台按名称创建）</span>,
                  children: (
                    <ul className={`${styles.guideList} ${styles.guideListBulleted}`}>
                      <li>流程节点须设为「发起人自选审批人」。</li>
                      <li>离职审批表单控件：姓名、工号、部门、岗位、职级、离职日期、离职类型、离职原因、备注。</li>
                      <li>清退交接表单控件：姓名、工号、部门、岗位、离职日期、备注，另加各部门的多行文本「行政后勤清退事项」「财务清退事项」「人力资源清退事项」「工作部门清退事项」——每行一条：事项名称｜状态｜扣款｜补发｜备注；会签办结后自动回读成清退明细。</li>
                      <li>控件缺失不会报错，缺的部分由 HR 在平台手工登记。</li>
                    </ul>
                  ),
                }]}
              />
            </div>

            <div className={styles.group}>
              <h3 className={styles.groupTitle}>清退事项清单</h3>
              <p className="m-0 mb-3 text-[13px] text-[var(--color-steel)]">
                进入清退会签时，每个部门自带这里的清单，HR 逐项确认。一项一行；留空 = 用需求列明的默认清单。
              </p>
              <div className={styles.formGrid}>
                {CLEARANCE_KEYS.map((key) => (
                  <Form.Item key={key} name={['clearance_items', key]} label={CLEARANCE_LABELS[key]}>
                    <Input.TextArea
                      rows={5}
                      placeholder={CLEARANCE_DEFAULTS[key]}
                      aria-label={`${CLEARANCE_LABELS[key]}清退事项`}
                    />
                  </Form.Item>
                ))}
              </div>
            </div>

            <div className={styles.group}>
              <h3 className={styles.groupTitle}>证明与送达</h3>
              <div className={styles.formGrid}>
                <Form.Item
                  name="contact_info"
                  label="联系人"
                  extra="写在员工通知里，填具体的人名；留空只显示「人力资源部」"
                >
                  <Input maxLength={64} placeholder="王琳" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="hr_copy_open_ids"
                  label="流程通知接收人"
                  extra="阶段推进、飞书审批发起失败等通知发给这些 HR；留空则不推送"
                >
                  <ReceiverSelect />
                </Form.Item>
              </div>
            </div>

            <div className={styles.group}>
              <h3 className={styles.groupTitle}>发起时限</h3>
              <div className={styles.formGrid}>
                <NumberField
                  name="lead_warn_days_probation"
                  label="试用期员工须提前"
                  unit="天"
                  ariaLabel="试用期员工须提前天数"
                  min={1}
                  max={365}
                  tooltip="发起审批时距离职日不足这个天数会给出提示（不拦截，协商离职等情形可继续）"
                />
                <NumberField
                  name="lead_warn_days_resigned"
                  label="转正员工须提前"
                  unit="天"
                  ariaLabel="转正员工须提前天数"
                  min={1}
                  max={365}
                  tooltip="发起审批时距离职日不足这个天数会给出提示（不拦截，协商离职等情形可继续）"
                />
              </div>
            </div>
          </div>

          <RulePanel
            title="离职发起时限提醒"
            meta="每天 09:20 · 提醒 HR 及时为员工发起离职办理"
            extra={(
              <Form.Item name="lead_enabled" valuePropName="checked" noStyle>
                <Switch checkedChildren="启用" unCheckedChildren="停用" aria-label="启用离职发起时限提醒" />
              </Form.Item>
            )}
          >
            <div className={styles.formGrid}>
              <NumberField
                name="lead_days_ahead"
                label="距应发起日不足多少天开始提醒"
                unit="天"
                ariaLabel="开始提醒的天数"
                min={1}
                max={60}
                extra="档案已定离职日、但还没发起离职办理的员工，临近应发起日时提醒；已超期的持续提醒"
              />
              <Form.Item name="lead_receivers" label="接收人" extra="部门负责人会一并收到">
                <ReceiverSelect />
              </Form.Item>
            </div>
            <TestButton
              loading={testingKind === 'offboarding_lead'}
              onClick={() => void test('offboarding_lead', '离职发起时限提醒', form.getFieldValue('lead_receivers') || [])}
            />
          </RulePanel>

          <RulePanel
            title="离职手续催办"
            meta="每天 09:30 · 催办临近离职日还没办结的手续"
            extra={(
              <Form.Item name="clearance_enabled" valuePropName="checked" noStyle>
                <Switch checkedChildren="启用" unCheckedChildren="停用" aria-label="启用离职手续催办" />
              </Form.Item>
            )}
          >
            <Form.Item
              name="clearance_receivers"
              label="接收人"
              extra="距离职日已不足 2 天、仍停在离职审批或清退会签的办结单会被催办；部门负责人会一并收到"
            >
              <ReceiverSelect />
            </Form.Item>
            <TestButton
              loading={testingKind === 'offboarding_clearance_due'}
              onClick={() => void test('offboarding_clearance_due', '离职手续催办', form.getFieldValue('clearance_receivers') || [])}
            />
          </RulePanel>

          <div className={styles.footer}>
            <Button type="primary" htmlType="submit" loading={saving}>保存配置</Button>
          </div>
        </Form>
      )}
    </SettingsSection>
  )
}
