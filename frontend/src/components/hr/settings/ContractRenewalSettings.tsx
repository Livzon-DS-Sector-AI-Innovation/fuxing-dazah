'use client'

// 系统配置 →「劳动合同续签」：合同进入公告期后如何通知部门负责人审批、续签通知里写什么。
// 部门审批默认在系统内完成，飞书原生审批为可选增强：
// 总开关 / 公告期提前天数 / 到期预警推送部门负责人 / 飞书审批定义编码 / HR 抄送 /
// 联系人与需携带材料 / 合同归档缺失周提醒。
// 配置存 hr.system_settings（hr_contract.*），后端定时任务与审批发起前读取；
// 审批定义为空时部门审批自动降级为站内台账勾选（无需定义即可上线）。
// 系统只部署在公司内网，员工在手机上打不开本系统的链接：没有线上签字，员工到人事办公室领取合同即签收。

import { useEffect, useState } from 'react'
import { App, Button, Form, Input, Spin, Switch } from 'antd'
import { CheckCircleOutlined, CloudOutlined, SaveOutlined } from '@ant-design/icons'
import { getSystemSettings, updateSystemSettings } from '@/actions/hr'
import { NumberField, SwitchRow } from './fields'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

interface ContractSettingsFormValues {
  renewal_pipeline_enabled: boolean
  announcement_days_ahead: number | null
  dept_head_notice_enabled: boolean
  renewal_approval_code: string
  hr_copy_open_ids: string
  contact_info: string
  contact_name: string
  required_materials: string
  archive_reminder_enabled: boolean
  archive_reminder_open_ids: string
}

const KEYS = {
  enabled: 'hr_contract.renewal_pipeline_enabled',
  days: 'hr_contract.announcement_days_ahead',
  deptHeadNotice: 'hr_contract.dept_head_notice_enabled',
  approvalCode: 'hr_contract.renewal_approval_code',
  hrCopy: 'hr_contract.hr_copy_open_ids',
  contact: 'hr_contract.contact_info',
  contactName: 'hr_contract.contact_name',
  requiredMaterials: 'hr_contract.required_materials',
  archiveEnabled: 'hr_contract.archive_reminder_enabled',
  archiveReceivers: 'hr_contract.archive_reminder_open_ids',
}

export default function ContractRenewalSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<ContractSettingsFormValues>()
  // 配置取回后再挂载表单并用 initialValues 回填（加载期间就挂表单会让开关先显示成「关」再跳成「开」）
  const [initial, setInitial] = useState<ContractSettingsFormValues | null>(null)
  const [saving, setSaving] = useState(false)
  const [approvalCode, setApprovalCode] = useState('')

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const res = await getSystemSettings()
        if (cancelled) return
        const kv = (res.data || {}) as Record<string, unknown>
        const str = (k: string) => (typeof kv[k] === 'string' ? (kv[k] as string) : '')
        const days = parseInt(str(KEYS.days), 10)
        const code = str(KEYS.approvalCode)
        setInitial({
          renewal_pipeline_enabled: str(KEYS.enabled) !== 'false',
          announcement_days_ahead: Number.isFinite(days) && days > 0 ? days : 50,
          dept_head_notice_enabled: str(KEYS.deptHeadNotice) !== 'false',
          renewal_approval_code: code,
          hr_copy_open_ids: str(KEYS.hrCopy),
          contact_info: str(KEYS.contact),
          contact_name: str(KEYS.contactName),
          required_materials: str(KEYS.requiredMaterials),
          archive_reminder_enabled: str(KEYS.archiveEnabled) !== 'false',
          archive_reminder_open_ids: str(KEYS.archiveReceivers),
        })
        setApprovalCode(code)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载配置失败')
      }
    })()
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const save = async (values: ContractSettingsFormValues) => {
    setSaving(true)
    try {
      await updateSystemSettings({
        [KEYS.enabled]: String(values.renewal_pipeline_enabled),
        [KEYS.days]: String(values.announcement_days_ahead ?? 50),
        [KEYS.deptHeadNotice]: String(values.dept_head_notice_enabled),
        [KEYS.approvalCode]: values.renewal_approval_code?.trim() ?? '',
        [KEYS.hrCopy]: values.hr_copy_open_ids?.trim() ?? '',
        [KEYS.contact]: values.contact_info?.trim() ?? '',
        [KEYS.contactName]: values.contact_name?.trim() ?? '',
        [KEYS.requiredMaterials]: values.required_materials?.trim() ?? '',
        [KEYS.archiveEnabled]: String(values.archive_reminder_enabled),
        [KEYS.archiveReceivers]: values.archive_reminder_open_ids?.trim() ?? '',
      })
      setApprovalCode(values.renewal_approval_code?.trim() ?? '')
      message.success('已保存')
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <SettingsSection
      title="劳动合同续签"
      description="合同进入公告期后如何通知部门负责人审批，以及续签、领取通知里写什么。"
    >
      {!initial ? (
        <div className={`${styles.panel} ${styles.emptyHint}`}>
          <Spin size="small" /> 正在加载配置…
        </div>
      ) : (
        <Form<ContractSettingsFormValues> form={form} layout="vertical" initialValues={initial} onFinish={(v) => void save(v)}>
          <div className={`${styles.panel} ${styles.note}`} role="status">
            <span className={styles.noteIcon} aria-hidden="true">
              {approvalCode ? <CloudOutlined /> : <CheckCircleOutlined />}
            </span>
            <span>
              {approvalCode
                ? '已配置飞书审批：公告期将自动发起飞书原生审批，部门负责人在飞书中完成审批，结果自动回写台账（负责人收到的是审批待办，不再另发提醒卡片）。'
                : '部门审批当前在系统内完成（默认方式）：合同进入公告期时，系统给部门负责人发飞书卡片，负责人在「劳动合同」里登记「同意续签 / 不同意续签」。续签之前必须先有部门的「同意续签」意见。'}
            </span>
          </div>

          <div className={styles.panel}>
            <div className={styles.group}>
              <h3 className={styles.groupTitle}>续签流程</h3>
              <SwitchRow name="renewal_pipeline_enabled" label="续签流程总开关" />
              <div className={styles.formGrid}>
                <NumberField
                  name="announcement_days_ahead"
                  label="公告期提前天数"
                  unit="天"
                  ariaLabel="公告期提前天数"
                  min={1}
                  max={365}
                  extra="到期前多少天进入公告期，并通知部门负责人审批（需求默认 50 天）"
                />
                <Form.Item
                  name="dept_head_notice_enabled"
                  label="到期预警推送部门负责人"
                  tooltip="合同进入公告期时给部门负责人发飞书卡片，提醒其到合同台账审批。负责人取「部门管理」里的部门负责人，没有则取员工档案的直属上级；都填了才会通知到，通知不到的在 HR 抄送的摘要里列出。本地联调请关闭，避免给真人发卡片"
                  valuePropName="checked"
                >
                  <Switch checkedChildren="开" unCheckedChildren="关" aria-label="到期预警推送部门负责人" />
                </Form.Item>
              </div>
            </div>

            <div className={styles.group}>
              <h3 className={styles.groupTitle}>飞书审批（可选增强）</h3>
              <div className={styles.formGrid}>
                <Form.Item
                  name="renewal_approval_code"
                  className={styles.formSpan2}
                  label="飞书审批定义编码"
                  extra="留空 = 部门审批在系统台账内完成"
                  tooltip="填写定义编码后，公告期自动发起飞书原生审批。定义需在飞书审批后台创建：流程节点设「发起人自选审批人」，表单控件名：姓名、工号、部门、岗位、原合同到期日、本次签订类型、合同期限、合同起始日期、备注"
                >
                  <Input maxLength={64} placeholder="如 7C468A54-8745-2245-9675-08B7C63E7A85" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="hr_copy_open_ids"
                  className={styles.formSpan2}
                  label="HR 抄送"
                  extra="公告期扫描摘要（含负责人未通知到的合同）、到期未续签清单发送给这些接收人；填姓名或 open_id，逗号分隔"
                >
                  <Input maxLength={500} placeholder="如：张三, ou_xxx" allowClear autoComplete="off" />
                </Form.Item>
              </div>
              <p className="m-0 text-[13px] text-[var(--color-steel)]">
                部门负责人只需要「部门续签审批」这一个权限（在权限管理里配给对应角色，并限定其部门范围），就能登记意见而看不到 HR 的其它操作。
              </p>
            </div>

            <div className={styles.group}>
              <h3 className={styles.groupTitle}>通知内容</h3>
              <div className={styles.formGrid}>
                <Form.Item name="contact_info" label="办理部门" extra="员工通知里写找哪个部门办理">
                  <Input maxLength={64} placeholder="人力资源部" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item name="contact_name" label="联系人" extra="续签、领取通知里写找谁；留空只写部门">
                  <Input maxLength={64} placeholder="王琳" allowClear autoComplete="off" />
                </Form.Item>
                <Form.Item
                  name="required_materials"
                  className={styles.formSpan2}
                  label="续签需携带材料"
                  extra="写进续签通知；留空则通知里不提材料"
                >
                  <Input.TextArea rows={2} maxLength={200} placeholder="身份证原件" allowClear />
                </Form.Item>
              </div>
            </div>

            <div className={styles.group}>
              <h3 className={styles.groupTitle}>归档提醒</h3>
              <SwitchRow
                name="archive_reminder_enabled"
                label="合同归档缺失周提醒"
                desc="每周一汇总未归档的合同扫描件（在职 + 离职，按部门）发给 HR"
              />
              <Form.Item
                name="archive_reminder_open_ids"
                label="归档提醒接收人"
                extra="填姓名或 open_id，逗号分隔；留空则沿用上面的「HR 抄送」，两处都为空时不发送"
              >
                <Input maxLength={500} placeholder="留空沿用 HR 抄送" allowClear autoComplete="off" />
              </Form.Item>
            </div>
          </div>

          <div className={styles.footer}>
            <Button type="primary" icon={<SaveOutlined />} htmlType="submit" loading={saving}>保存配置</Button>
          </div>
        </Form>
      )}
    </SettingsSection>
  )
}
