'use client'

// 系统配置 →「部门数据权限」：为培训管理员等用户授予指定部门的数据范围。
// 每条授权可以选「可管理内容」：不选 = 全部内容；选了则这个部门只在所选内容里生效。
// 每条授权还可以选「品种限定」：不选 = 不限定；选了则这个部门里只能看到/操作这些品种
// 关联的人员（品种 ∪ 兼任品种匹配，没填品种的人也看不到——见后端 variety_scope）。
// 每条授权还可以选「指定人员」：这些人在这个部门下恒可见，不受品种限定、也不限部门
// （兼任在别处体现的人，部门规则带不进来——规则见后端 deps.named_person_condition）。
// 培训人员名单是基础项，授权了部门就能看能改（资料下载、培训台账、培训通知、厂级培训选人都走名单）。
// 无档案读取权限的用户仍看不到档案。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { App, Button, Form, Modal, Popconfirm, Select, Space, Spin, Table, Tag } from 'antd'
import type { TableColumnsType } from 'antd'
import {
  createUserDeptAccess,
  deleteUserDeptAccess,
  fetchHrDepartments,
  fetchTrainingAdmins,
  fetchUserDeptAccess,
  updateUserDeptAccess,
} from '@/actions/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import { fetchGrantPersonOptions } from '@/lib/api/hr'
import type { GrantPerson } from '@/types/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

interface UserDeptAccessRecord {
  id: string
  user_id: string
  user_name: string
  department: string
  scopes: string[] // 可管理内容；空数组 = 全部内容
  varieties: string[] // 品种限定；空数组 = 不限定
  employee_numbers: string[] // 指定人员（工号）；空数组 = 没有
  people: GrantPerson[] // 指定人员的姓名 / 部门（后端按培训人员名单解析，工号不在名单上的只剩工号）
  created_at: string | null
}

interface GrantScopeOption {
  key: string
  label: string
  description: string
}

interface TrainingAdmin {
  id: string
  name: string
  employee_no: string | null
}

interface GrantFormValues {
  user_id: string
  department: string
  scopes?: string[]
  varieties?: string[]
  employee_numbers?: string[]
}

const SCOPE_HINT = '不选 = 全部内容。选了之后，这个部门只在所选内容里生效；培训人员名单不受这里限制，授权了就能看能改。授权的部门就是这个人的本部门时，这里选什么都不影响。'
const VARIETY_HINT = '不选 = 不限定。选了之后，这个部门里只能看到/操作所选品种关联的人员（含兼任品种）；没填品种的人也看不到。选「——」= 把没填品种的人也放进来，但只在培训人员名单页生效（在那里改这些人的品种/体现部门）；SOP 培训、厂级培训、花名册等场景仍按品种取人，没填品种的人照样选不中。不在培训人员名单上的人按员工档案的部门算：档案部门落在带品种限定的授权部门里才隐藏，落在其它（不受限的）授权部门里照常可见。要放行个别的人用「指定人员」。授权的部门就是这个人的本部门时同样生效，不受「可管理内容」影响。'
const PEOPLE_HINT = '不选 = 不额外指定。选了的人，这位管理员就能管理：不受品种限定和部门限制，体现部门在别的部门的兼任人员也能选。他们同时算这个部门的成员，名单的部门页签、按部门下载的名单 / 花名册和培训材料里都会带上（部门一栏照实写他自己的体现部门）。'

// 列表「指定人员」一格最多放几个名字，其余折叠成「+N」（鼠标悬停看全）
const PEOPLE_CELL_MAX = 3

interface NamedPeopleSelectProps {
  id?: string
  value?: string[]
  onChange?: (value: string[]) => void
  // 已经选着的人：不在当前候选里也要有 label（修改弹窗一打开就靠它回显姓名）
  selected: GrantPerson[]
  options: GrantPerson[]
  searching: boolean
  onSearch: (value: string) => void
  onOpenChange: (open: boolean) => void
}

// 「指定人员」多选框：候选是全名单的远程搜索（不按部门限制），添加表单与修改弹窗共用同一份候选。
function NamedPeopleSelect({
  id, value, onChange, selected, options, searching, onSearch, onOpenChange,
}: NamedPeopleSelectProps) {
  const selectOptions = useMemo(() => {
    const merged = [...options]
    const seen = new Set(options.map((person) => person.employee_number))
    for (const person of selected) {
      if (!seen.has(person.employee_number)) {
        seen.add(person.employee_number)
        merged.push(person)
      }
    }
    return merged.map((person) => ({
      value: person.employee_number,
      // 选中后的标签：姓名（工号）；工号不在名单上的只剩工号
      label: person.name ? `${person.name}（${person.employee_number}）` : person.employee_number,
      person,
    }))
  }, [options, selected])

  return (
    <Select
      id={id}
      mode="multiple"
      allowClear
      maxTagCount="responsive"
      placeholder="不额外指定"
      showSearch={{ filterOption: false, onSearch }}
      onOpenChange={onOpenChange}
      loading={searching}
      notFoundContent={searching ? <Spin size="small" /> : '没有匹配的人员'}
      options={selectOptions}
      // 下拉项：姓名和工号不截断（同名的人靠工号区分），放不下的只截部门
      optionRender={(option) => {
        const person = option.data.person as GrantPerson
        return (
          <span className="flex items-baseline gap-2">
            <span className="shrink-0">{person.name || person.employee_number}</span>
            {person.name && (
              <span className="shrink-0 text-xs text-[var(--color-steel)]">{person.employee_number}</span>
            )}
            <span className="min-w-0 truncate text-xs text-[var(--color-steel)]">{person.department}</span>
          </span>
        )
      }}
      listHeight={440}
      value={value}
      onChange={(next) => onChange?.(next)}
    />
  )
}

export default function DeptAccessSettings() {
  const { message } = App.useApp()
  const [form] = Form.useForm<GrantFormValues>()
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const [records, setRecords] = useState<UserDeptAccessRecord[]>([])
  const [scopeOptions, setScopeOptions] = useState<GrantScopeOption[]>([])
  const [varietyOptions, setVarietyOptions] = useState<string[]>([])
  const [depts, setDepts] = useState<string[]>([])
  const [admins, setAdmins] = useState<TrainingAdmin[]>([])
  // 行内「修改」：一次只改一条授权的可管理内容、品种限定与指定人员
  const [editing, setEditing] = useState<UserDeptAccessRecord | null>(null)
  const [editScopes, setEditScopes] = useState<string[]>([])
  const [editVarieties, setEditVarieties] = useState<string[]>([])
  const [editPeople, setEditPeople] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  // 「指定人员」的候选：全名单搜索，不按部门限制。添加表单与修改弹窗共用这一份候选
  const [personOptions, setPersonOptions] = useState<GrantPerson[]>([])
  const [personsSearching, setPersonsSearching] = useState(false)
  const personSearchSeq = useRef(0)

  const loadData = useCallback(async () => {
    setLoading(true)
    try {
      const [res, deptRes, adminRes] = await Promise.all([
        fetchUserDeptAccess({ page_size: 200 }),
        fetchHrDepartments(),
        fetchTrainingAdmins(),
      ])
      setRecords((res.data || []) as UserDeptAccessRecord[])
      // 可管理内容的目录与品种选项随列表下发，前后端只维护后端这一份
      const meta = (res.meta || {}) as { grant_scopes?: GrantScopeOption[]; grant_varieties?: string[] }
      setScopeOptions(meta.grant_scopes || [])
      setVarietyOptions(meta.grant_varieties || [])
      const deptList: string[] = (deptRes?.data || []).map((d: { name?: string } | string) => (typeof d === 'string' ? d : d.name || ''))
      setDepts(deptList)
      setAdmins((adminRes?.data || []) as TrainingAdmin[])
    } catch (err: unknown) {
      message.error('加载数据失败: ' + (err instanceof Error ? err.message : '未知错误'))
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => {
    // 加载函数入口处会同步置 loading（沿用原「部门权限」的写法）
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadData()
  }, [loadData])

  // 指定人员的候选搜索。请求序号由调用方给：防抖只能减少请求，慢请求晚归仍会覆盖新结果，
  // 序号在防抖回调里现取的话会被后来的搜索「认领」
  const loadPersons = async (keyword: string, seq: number) => {
    try {
      const rows = await fetchGrantPersonOptions(keyword)
      if (seq === personSearchSeq.current) setPersonOptions(rows)
    } catch (err) {
      if (seq !== personSearchSeq.current) return
      setPersonOptions([])
      message.error('搜索人员失败: ' + (err instanceof Error ? err.message : '未知错误'))
    } finally {
      if (seq === personSearchSeq.current) setPersonsSearching(false)
    }
  }
  const { run: debouncedLoadPersons, cancel: cancelPendingPersonSearch } = useDebouncedCallback(loadPersons, 300)

  const handlePersonSearch = (raw: string) => {
    const seq = ++personSearchSeq.current
    const keyword = raw.trim()
    // 新搜索一开始就清掉上一次的结果：不然新结果回来之前，下拉里挂着的是旧关键字的匹配
    setPersonOptions([])
    setPersonsSearching(true)
    if (keyword) debouncedLoadPersons(keyword, seq)
    else void loadPersons('', seq)
  }

  const handlePersonOpen = (open: boolean) => {
    // 每次打开都回到未搜索的初始候选：上一次的搜索结果不该留在下拉里
    if (!open) return
    cancelPendingPersonSearch()
    const seq = ++personSearchSeq.current
    setPersonsSearching(true)
    void loadPersons('', seq)
  }

  const handleAdd = async () => {
    // 校验失败只走行内提示
    let values: GrantFormValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    if (!values.user_id || !values.department) return
    setAdding(true)
    try {
      const added = await createUserDeptAccess({
        user_id: values.user_id,
        department: values.department,
        // 不选就是全部内容 / 不限定 / 不指定，不传对应字段
        ...(values.scopes && values.scopes.length > 0 ? { scopes: values.scopes } : {}),
        ...(values.varieties && values.varieties.length > 0 ? { varieties: values.varieties } : {}),
        ...(values.employee_numbers && values.employee_numbers.length > 0
          ? { employee_numbers: values.employee_numbers }
          : {}),
      })
      if (!added.ok) {
        message.error(added.error)
        return
      }
      message.success('授权已添加')
      form.resetFields()
      void loadData()
    } finally {
      setAdding(false)
    }
  }

  const handleDelete = async (id: string) => {
    const removed = await deleteUserDeptAccess(id)
    if (removed.ok) {
      message.success('授权已移除')
      void loadData()
    } else {
      message.error(removed.error)
    }
  }

  const openEdit = (record: UserDeptAccessRecord) => {
    setEditScopes(record.scopes || [])
    setEditVarieties(record.varieties || [])
    setEditPeople(record.employee_numbers || [])
    setEditing(record)
  }

  const handleSaveEdit = async () => {
    if (!editing) return
    setSaving(true)
    try {
      const saved = await updateUserDeptAccess(editing.id, editScopes, editVarieties, editPeople)
      if (!saved.ok) {
        message.error(saved.error)
        return
      }
      message.success('授权已保存')
      setEditing(null)
      void loadData()
    } finally {
      setSaving(false)
    }
  }

  const scopeLabel = (key: string) => scopeOptions.find((s) => s.key === key)?.label || key
  const scopeSelectOptions = scopeOptions.map((s) => ({ value: s.key, label: s.label }))
  // 「——」= 没填品种的行：仅名单页管理口径生效（SOP/厂级/花名册等场景仍按品种取人）
  const varietySelectOptions = varietyOptions.map((v) => ({
    value: v,
    label: v === '——' ? '——（没有品种）' : v,
  }))
  const varietyLabel = (v: string) => (v === '——' ? '——（没有品种）' : v)

  const peopleTags = (record: UserDeptAccessRecord) => {
    const people: GrantPerson[] = record.people?.length
      ? record.people
      : (record.employee_numbers || []).map((number) => ({ employee_number: number, name: '', department: '' }))
    if (people.length === 0) return <Tag>不指定</Tag>
    const shown = people.slice(0, PEOPLE_CELL_MAX)
    const rest = people.slice(PEOPLE_CELL_MAX)
    return (
      <Space size={[4, 4]} wrap>
        {shown.map((person) => (
          <Tag
            key={person.employee_number}
            title={person.department ? `${person.employee_number} · ${person.department}` : person.employee_number}
          >
            {person.name || person.employee_number}
          </Tag>
        ))}
        {rest.length > 0 && (
          <Tag title={rest.map((person) => person.name || person.employee_number).join('、')}>
            +{rest.length}
          </Tag>
        )}
      </Space>
    )
  }

  // 列宽合计要留出「可管理内容」的弹性空间：定宽加多了，「可访问部门」会被挤到只剩省略号。
  // 不设 scroll.x：这页内容栏约 850px，加起来超了就出横向滚动条，「操作」里的移除按钮会被滚到屏幕外
  const columns: TableColumnsType<UserDeptAccessRecord> = [
    { title: '培训管理员', dataIndex: 'user_name', key: 'user_name', width: 104, ellipsis: true },
    { title: '可访问部门', dataIndex: 'department', key: 'department', width: 132, ellipsis: true },
    {
      title: '可管理内容',
      dataIndex: 'scopes',
      key: 'scopes',
      render: (scopes: string[] | null | undefined, record) => {
        const list = scopes || []
        return (
          <Space size={[4, 4]} wrap>
            {list.length === 0 ? <Tag>全部</Tag> : list.map((k) => <Tag key={k}>{scopeLabel(k)}</Tag>)}
            <Button size="small" type="link" onClick={() => openEdit(record)}>修改</Button>
          </Space>
        )
      },
    },
    {
      title: '品种限定',
      dataIndex: 'varieties',
      key: 'varieties',
      width: 116,
      render: (varieties: string[] | null | undefined) => {
        const list = varieties || []
        return (
          <Space size={[4, 4]} wrap>
            {list.length === 0 ? <Tag>全部人员</Tag> : list.map((v) => <Tag key={v}>{varietyLabel(v)}</Tag>)}
          </Space>
        )
      },
    },
    {
      title: '指定人员',
      key: 'people',
      width: 150,
      render: (_, record) => peopleTags(record),
    },
    {
      title: '授权时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 140,
      render: (v: string | null) => (v ? new Date(v).toLocaleString('zh-CN') : '—'),
    },
    {
      title: '操作',
      key: 'actions',
      width: 64,
      render: (_, record) => (
        <Popconfirm title="确认移除该授权？" okText="移除" okButtonProps={{ danger: true }} onConfirm={() => void handleDelete(record.id)}>
          <Button danger size="small" type="text">移除</Button>
        </Popconfirm>
      ),
    },
  ]

  const peopleSelectProps = {
    options: personOptions,
    searching: personsSearching,
    onSearch: handlePersonSearch,
    onOpenChange: handlePersonOpen,
  }

  return (
    <SettingsSection
      title="部门数据权限"
      description="为培训管理员等用户授予指定部门的数据范围。「可管理内容」不选表示全部内容，选了则该部门只在所选内容里生效；「品种限定」不选表示不限定，选了则该部门里只能看到所选品种关联的人员，没填品种的人也看不到——不在培训人员名单上的人按员工档案的部门判，落在其它不受限的授权部门里照常可见（授权的部门就是这个人的本部门时同样生效）；「指定人员」选了的人在这个部门下始终可见，不受品种限定和部门限制。培训人员名单不受「可管理内容」限制。无档案读取权限的用户仍看不到档案。数据范围为「全部」的角色（如超管、人事）不受这里的限制。"
      actions={<Button icon={<ReloadOutlined />} onClick={() => void loadData()} loading={loading}>刷新</Button>}
    >
      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>添加授权</h3>
            <p className={styles.panelMeta}>选择人员、可访问的部门、可管理内容、品种限定和指定人员后添加。</p>
          </div>
        </div>
        <Form form={form} layout="vertical" className={styles.formGrid}>
          <Form.Item name="user_id" label="培训管理员" rules={[{ required: true, message: '请选择培训管理员' }]}>
            <Select
              showSearch
              placeholder="按姓名搜索培训管理员"
              optionFilterProp="label"
              options={admins.map(a => ({
                value: a.id,
                label: `${a.name}${a.employee_no ? ` (${a.employee_no})` : ''}`,
              }))}
            />
          </Form.Item>
          <Form.Item name="department" label="可访问的部门" rules={[{ required: true, message: '请选择部门' }]}>
            <Select
              showSearch
              placeholder="选择部门"
              optionFilterProp="label"
              options={depts.map(d => ({ value: d, label: d }))}
            />
          </Form.Item>
          <Form.Item name="scopes" label="可管理内容" className={styles.formSpan2} extra={SCOPE_HINT}>
            <Select
              mode="multiple"
              allowClear
              maxTagCount="responsive"
              placeholder="全部内容"
              optionFilterProp="label"
              options={scopeSelectOptions}
              // 目录 9 项、每项 44px：默认高度 256 只显示得下 6 项左右，要滚动才看得到最后一项
              listHeight={440}
            />
          </Form.Item>
          <Form.Item name="varieties" label="品种限定" className={styles.formSpan2} extra={VARIETY_HINT}>
            <Select
              mode="multiple"
              allowClear
              maxTagCount="responsive"
              placeholder="全部人员"
              optionFilterProp="label"
              options={varietySelectOptions}
              listHeight={440}
            />
          </Form.Item>
          <Form.Item name="employee_numbers" label="指定人员" className={styles.formSpan2} extra={PEOPLE_HINT}>
            <NamedPeopleSelect id="grant-people" selected={[]} {...peopleSelectProps} />
          </Form.Item>
        </Form>
        <div className={`${styles.footer} ${styles.footerFlush}`}>
          <Button type="primary" icon={<PlusOutlined />} loading={adding} onClick={() => void handleAdd()}>
            添加授权
          </Button>
        </div>
      </div>

      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>已有授权</h3>
            <p className={styles.panelMeta}>共 {records.length} 条。</p>
          </div>
        </div>
        <Table
          rowKey="id"
          size="small"
          columns={columns}
          dataSource={records}
          loading={loading}
          pagination={{ pageSize: 10, hideOnSinglePage: true, size: 'small', showSizeChanger: false }}
          locale={{ emptyText: '还没有授权记录' }}
        />
      </div>

      <Modal
        title={editing ? `修改授权：${editing.user_name} · ${editing.department}` : '修改授权'}
        open={editing !== null}
        okText="保存"
        confirmLoading={saving}
        onOk={() => void handleSaveEdit()}
        onCancel={() => setEditing(null)}
        destroyOnHidden
      >
        <div className="flex flex-col gap-2 pt-2">
          <Select
            mode="multiple"
            allowClear
            maxTagCount="responsive"
            placeholder="全部内容"
            optionFilterProp="label"
            options={scopeSelectOptions}
            listHeight={440}
            value={editScopes}
            onChange={(v) => setEditScopes(v)}
          />
          <span className="text-[12px] text-[var(--color-steel)]">{SCOPE_HINT}</span>
          <Select
            mode="multiple"
            allowClear
            maxTagCount="responsive"
            placeholder="全部人员"
            optionFilterProp="label"
            options={varietySelectOptions}
            listHeight={440}
            value={editVarieties}
            onChange={(v) => setEditVarieties(v)}
          />
          <span className="text-[12px] text-[var(--color-steel)]">{VARIETY_HINT}</span>
          <NamedPeopleSelect
            value={editPeople}
            onChange={setEditPeople}
            selected={editing?.people || []}
            {...peopleSelectProps}
          />
          <span className="text-[12px] text-[var(--color-steel)]">{PEOPLE_HINT}</span>
        </div>
      </Modal>
    </SettingsSection>
  )
}
