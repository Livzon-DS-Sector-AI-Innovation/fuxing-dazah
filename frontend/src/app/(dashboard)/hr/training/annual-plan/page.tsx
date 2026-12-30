'use client'

import { Suspense, useEffect, useState, useMemo } from 'react'
import { useSearchParams, useRouter } from 'next/navigation'
import { App, Card, Row, Col, Select, Input, Upload, Button, Space, Spin, Table, Popconfirm, Modal, Form, DatePicker, InputNumber, Tooltip } from 'antd'
import { UploadOutlined, SearchOutlined, ReloadOutlined, DeleteOutlined, EditOutlined, ArrowLeftOutlined, BellOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { logError, sortByTrainingDepartment } from '@/lib/hr'
import { useDebounce } from '@/hooks/hr'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import { uploadAnnualTrainingPlans } from '@/lib/api/hr'
import {
  fetchAnnualPlanItems,
  fetchPlanItems,
  fetchAnnualTrainingPlans,
  deleteAnnualPlanItem,
  createAnnualPlanItem,
  updateAnnualPlanItem,
  fetchSopDepartments,
  fetchTrainers,
} from '@/actions/hr'
import FactoryTrainingClient from '@/components/hr/FactoryTrainingClient'
import type { PlanItemLite } from '@/components/hr/FactoryTrainingClient'
import type { PlanBatchSyncResult, PlanUploadBatchSync } from '@/types/hr/factoryTraining'

// ─── 列表视图：按部门卡片 ───
function PlanListView({ year, keyword, reloadKey, onYearChange, onKeywordChange, onReload }: {
  year: number; keyword: string
  /** 父组件的刷新信号（回车搜索/刷新按钮/上传成功）；变化即重新加载 */
  reloadKey: number
  onYearChange: (y: number) => void; onKeywordChange: (k: string) => void; onReload: () => void
}) {
  const { message, modal } = App.useApp()
  const router = useRouter()
  const [data, setData] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  // 关键词防抖 300ms 后再查（每敲一个字发一次请求）
  const debouncedKeyword = useDebounce(keyword.trim(), 300)

  // 上传（Excel 或 Word 模板）带到培训执行的结果：有项目没带过去（如新日期晚于已登记的二级场次、
  // 没有执行批次的管理权限）就弹窗逐条说明——上传提示里只报几项。不说的话，上传的人不知道执行页还是旧值
  const notifyUploadSync = (sync: PlanUploadBatchSync | undefined) => {
    if (!sync?.skipped?.length) return
    modal.warning({
      title: '有项目没同步到培训执行',
      width: 560,
      content: (
        <div className="space-y-1">
          <ul className="list-disc pl-5">
            {sync.skipped.map((item) => (
              <li key={`${item.row}-${item.field}`}>第 {item.row} 行 · {item.label}：{item.reason}</li>
            ))}
          </ul>
          <div>
            进入这场培训的执行页，顶部会列出与年度计划不一致的项，可以在那里点「同步年度计划」按年度计划覆盖。
          </div>
        </div>
      ),
    })
  }

  const load = async () => {
    setLoading(true)
    try {
      const d = await fetchAnnualPlanItems({ year: year || undefined, keyword: debouncedKeyword || undefined })
      setData(d.data || [])
    } catch (err: any) {
      logError('加载年度计划列表失败', { error: err.message })
      message.error('加载失败: ' + (err.message || '未知错误'))
    } finally { setLoading(false) }
  }

  // 年份/关键词/刷新信号任一变化都重新加载（此前只依赖 year：搜索、刷新按钮、上传后刷新都是空操作）
  useEffect(() => { load() }, [year, debouncedKeyword, reloadKey])

  // 按部门+plan_id 分组
  const plans = useMemo(() => {
    const map: Record<string, { dept: string; planId: string; count: number; year: number }> = {}
    for (const item of data) {
      const key = item.plan_id
      if (!map[key]) map[key] = { dept: item.department, planId: item.plan_id, count: 0, year: item.year }
      map[key].count++
    }
    // 部门计划卡片按培训系统的部门顺序排
    return sortByTrainingDepartment(Object.values(map), (plan) => plan.dept)
  }, [data])

  // 厂级计划单独归类：固定卡片常显，与部门计划分开展示
  const factoryPlans = plans.filter((p) => p.dept === '厂级')
  const deptPlans = plans.filter((p) => p.dept !== '厂级')

  return (
    <div className="space-y-6">
      <PageHeader
        title="年度培训计划"
        description="按部门管理年度培训计划，支持上传计划明细、新建与删除计划"
        actions={
          <Space>
            <span suppressHydrationWarning>
              <Upload accept=".xlsx,.doc,.docx" showUploadList={false} customRequest={async ({ file }) => {
                const fd = new FormData(); fd.append('file', file as File)
                try {
                  const r = await uploadAnnualTrainingPlans(fd)
                  if (r.ok) {
                    message.success(r.message)
                    notifyUploadSync(r.batchSync)
                    onReload()
                  } else {
                    message.error(r.error)
                  }
                } catch (err) { message.error((err as Error)?.message || '上传失败') }
              }}>
                <Button icon={<UploadOutlined />}>上传计划明细</Button>
              </Upload>
            </span>
            <Button icon={<ReloadOutlined />} onClick={onReload}>刷新</Button>
            <PageGuideButton />
          </Space>
        }
      />

      <div className="flex gap-3 items-center">
        <Select value={year} onChange={onYearChange} style={{ width: 100 }}
          options={(() => { const cy = dayjs().year(); return [cy - 2, cy - 1, cy, cy + 1, cy + 2].map(y => ({ label: `${y}年`, value: y })) })()} />
        <Input prefix={<SearchOutlined />} placeholder="搜索培训内容" value={keyword}
          onChange={e => onKeywordChange(e.target.value)} onPressEnter={onReload} style={{ width: 250 }} allowClear />
        <span className="text-gray-400 text-sm">共 {plans.length} 个部门计划</span>
      </div>

      {loading ? (
        <div className="flex justify-center py-20"><Spin size="large" /></div>
      ) : (
        <>
          {/* 厂级培训：固定卡片常显（无计划时点击进入创建）；两级口径见 /hr/training/factory */}
          <div className="mb-2 text-sm font-medium text-[var(--color-charcoal)]">
            厂级培训（一级集中培训 + 部门二级转训，所有部门可见）
          </div>
          <Row gutter={[16, 16]} className="mb-6">
            <Col xs={24} sm={12} lg={8}>
              <Card hoverable className="h-full border-blue-300"
                onClick={() => {
                  if (factoryPlans.length > 0) {
                    router.push(`/hr/training/annual-plan?id=${factoryPlans[0].planId}`)
                  } else {
                    // 带上列表上选的年份：新建页的年度默认值是当前年份，不带的话容易建到别的年度去
                    router.push(`/hr/training/annual-plan/new?year=${year}&department=${encodeURIComponent('厂级')}`)
                  }
                }}>
                <div className="flex items-start gap-4">
                  <div className="w-10 h-10 rounded-lg bg-blue-500 flex items-center justify-center text-white text-lg font-bold shrink-0">厂</div>
                  <div className="min-w-0">
                    <h3 className="text-[16px] font-semibold text-[var(--color-charcoal)] mb-1">厂级培训</h3>
                    <p className="text-[14px] text-[var(--color-steel)]">
                      {factoryPlans.length > 0
                        ? `${year} 年度 · ${factoryPlans[0].count} 条培训计划`
                        : '暂无厂级计划，点击新建'}
                    </p>
                  </div>
                </div>
              </Card>
            </Col>
          </Row>

          <div className="mb-2 text-sm font-medium text-[var(--color-charcoal)]">部门计划</div>
          {deptPlans.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 text-gray-400">
              <p>{year}年暂无部门培训计划</p>
              <p className="text-sm mt-2">点击上方按钮上传 Excel 导入</p>
            </div>
          ) : (
            <Row gutter={[16, 16]}>
              {deptPlans.map((plan) => (
                <Col xs={24} sm={12} lg={8} key={plan.planId}>
                  <Card hoverable className="h-full"
                    onClick={() => router.push(`/hr/training/annual-plan?id=${plan.planId}`)}>
                    <div className="flex items-start gap-4">
                      <div className="w-10 h-10 rounded-lg bg-blue-50 flex items-center justify-center text-blue-500 text-lg font-bold shrink-0">
                        {plan.dept.charAt(0)}
                      </div>
                      <div className="min-w-0">
                        <h3 className="text-[16px] font-semibold text-[var(--color-charcoal)] mb-1 truncate">{plan.dept}</h3>
                        <p className="text-[14px] text-[var(--color-steel)]">{plan.year} 年度 · {plan.count} 条培训计划</p>
                      </div>
                    </div>
                  </Card>
                </Col>
              ))}
            </Row>
          )}
        </>
      )}
    </div>
  )
}

// ─── 明细视图：某个部门的计划明细 ───
function PlanDetailView({ planId }: { planId: string }) {
  const { message, modal } = App.useApp()
  const router = useRouter()
  const [items, setItems] = useState<any[]>([])
  const [planInfo, setPlanInfo] = useState<{ dept: string; year: number } | null>(null)
  const [loading, setLoading] = useState(true)

  const load = async () => {
    setLoading(true)
    try {
      const d = await fetchPlanItems(planId)
      setItems(d.data || [])

      const plans = await fetchAnnualTrainingPlans({ page_size: 200 })
      const plan = (plans.data || []).find((p: any) => p.id === planId)
      if (plan) setPlanInfo({ dept: plan.department, year: plan.year })
    } catch (err: any) {
      logError('加载计划明细失败', { planId, error: err.message })
      message.error('加载失败: ' + (err.message || '未知错误'))
    } finally { setLoading(false) }
  }

  useEffect(() => { load() }, [planId])

  const handleDelete = async (itemId: string) => {
    try {
      await deleteAnnualPlanItem(planId, itemId)
      message.success('已删除'); load()
    } catch { message.error('删除失败') }
  }

  const [createOpen, setCreateOpen] = useState(false)
  // 非空 = 编辑模式（复用新建弹窗回填原值）
  const [editingItem, setEditingItem] = useState<any>(null)
  const [createForm] = Form.useForm()
  const [creating, setCreating] = useState(false)
  const [deptOptions, setDeptOptions] = useState<{value:string,label:string}[]>([])
  const [trainerOptions, setTrainerOptions] = useState<{value:string,label:string}[]>([])

  // 加载部门选项和培训师选项
  useEffect(() => {
    fetchSopDepartments()
      .then(d => setDeptOptions([...(d.data||[]).map((v:string)=>({value:v,label:v})), { value: '厂级', label: '厂级' }]))
      .catch(() => {})
    fetchTrainers({ page_size: 200 })
      .then(d => setTrainerOptions((d.data||[]).map((t:any)=>({value:t.name,label:`${t.name}(${t.department})`}))))
      .catch(() => {})
  }, [])

  const openCreate = () => {
    setEditingItem(null)
    setCreateOpen(true)
  }

  const openEdit = (record: any) => {
    setEditingItem(record)
    setCreateOpen(true)
  }

  // 弹窗预填：Form 元素在弹窗里、首次 open 那次提交才挂载，点击回调里对未挂载实例
  // resetFields/setFieldsValue 会触发 antd「useForm is not connected」告警（2026-12-14），
  // 挪到 open 之后的 effect 回填。弹窗没配 destroyOnHidden，重开还留着旧值，所以每次
  // 打开先 reset；编辑（editingItem 非空）再整行带出。
  useEffect(() => {
    if (!createOpen) return
    createForm.resetFields()
    const record = editingItem
    if (!record) return
    // 月份/实施日期存量有「2026-03」这类可解析的，也有 Excel 导入的「3月」这类——解析不了就留空让人重选
    const month = record.month && dayjs(record.month).isValid() ? dayjs(record.month) : undefined
    // 培训对象存的是「，」连接的串（Excel 导入可能是逗号/顿号），拆回数组供多选下拉回显
    const audience = String(record.target_audience || '').split(/[，,、]/).map((s: string) => s.trim()).filter(Boolean)
    createForm.setFieldsValue({
      month,
      duration_hours: record.duration_hours ?? undefined,
      training_method: record.training_method || undefined,
      assessment_method: record.assessment_method || undefined,
      content_and_textbook: record.content_and_textbook || undefined,
      target_audience: audience,
      position_and_count: record.position_and_count || undefined,
      location: record.location || undefined,
      confirm_date: record.confirm_date && dayjs(record.confirm_date).isValid() ? dayjs(record.confirm_date) : undefined,
      notes: record.notes || undefined,
      remarks: record.remarks || undefined,
    })
    // editingItem 取打开那一刻的行，刻意不进依赖
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [createOpen])

  // 已发起厂级培训执行的明细：保存后培训主题 / 一级培训日期 / 授课人 会跟着带到培训执行。
  // 带过去了几项、哪几项没带（及原因）由后端随保存结果回传，这里原样告诉保存的人——
  // 不说的话，保存成功但进入执行看到的还是旧值，会以为没存上
  const notifyBatchSync = (sync: PlanBatchSyncResult | undefined) => {
    if (!sync) return
    if (sync.synced.length > 0) message.success(`已保存，培训执行的${sync.synced.join('、')}已同步`)
    else message.success('已保存')
    if (sync.skipped.length === 0) return
    modal.warning({
      title: '培训执行里有没跟着改的项',
      width: 560,
      content: (
        <div className="space-y-1">
          <ul className="list-disc pl-5">
            {sync.skipped.map((item) => (
              <li key={item.field}>{item.label}：{item.reason}</li>
            ))}
          </ul>
          <div>
            进入这场培训的执行页，顶部会列出与年度计划不一致的项，可以在那里点「同步年度计划」按年度计划覆盖。
          </div>
        </div>
      ),
    })
  }

  const handleOk = async () => {
    const vals = await createForm.validateFields()
    setCreating(true)
    try {
      // 整行回传：清空的字段显式传 null（undefined 会被 JSON.stringify 丢掉，「清空」就存不上了）
      const payload: Record<string, unknown> = {
        // 月份：存量 Excel 导入的「3月」这类解析不了的值，编辑弹窗回显为空；用户没动它就保存时
        // 原值带回，不然动个别的字段月份就被清掉。解析得了的值回显在控件里，清空 = 真清空传 null
        month: vals.month
          ? vals.month.format('YYYY-MM')
          : (editingItem && editingItem.month && !dayjs(editingItem.month).isValid() ? editingItem.month : null),
        duration_hours: vals.duration_hours ?? null,
        training_method: vals.training_method ?? null,
        assessment_method: vals.assessment_method ?? null,
        content_and_textbook: vals.content_and_textbook ?? null,
        target_audience: Array.isArray(vals.target_audience) && vals.target_audience.length > 0 ? vals.target_audience.join('，') : null,
        position_and_count: vals.position_and_count ?? null,
        location: vals.location ?? null,
        confirm_date: vals.confirm_date ? vals.confirm_date.format('YYYY-MM-DD') : null,
        notes: vals.notes ?? null,
        remarks: vals.remarks ?? null,
      }
      if (editingItem) {
        const res = await updateAnnualPlanItem(planId, editingItem.id, payload)
        notifyBatchSync(res?.data?.batch_sync as PlanBatchSyncResult | undefined)
      } else {
        await createAnnualPlanItem(planId, payload)
        message.success('创建成功')
      }
      setCreateOpen(false)
      setEditingItem(null)
      createForm.resetFields()
      load()
    } catch (err) { message.error((err as Error)?.message || '保存失败') }
    finally { setCreating(false) }
  }

  const dept = planInfo?.dept || ''
  const isFactoryPlan = dept === '厂级'

  const goToNotification = (record: PlanItemLite) => {
    const params = new URLSearchParams()
    const set = (k: string, v: any) => { if (v) params.set(k, encodeURIComponent(String(v))) }
    set('dept', dept)
    set('subject', record.content_and_textbook)
    set('method', record.training_method)
    set('assessment', record.assessment_method)
    set('location', record.location)
    set('trainer', record.position_and_count)
    set('confirm_date', record.confirm_date)
    // 厂级计划：带上计划与明细 ID——通知页据此取这条计划在「培训执行」发起的批次（一条明细=一场培训），
    // 一级名单与二级转训登记用同一份；没发起执行时再按规则现算
    if (isFactoryPlan) {
      set('plan_id', planId)
      set('plan_item_id', record.id)
    }
    router.push(`/hr/training/notification?${params.toString()}`)
  }

  const columns = [
    { title: '月份', dataIndex: 'month', width: 55 },
    { title: '培训内容', dataIndex: 'content_and_textbook', width: 200, ellipsis: true },
    { title: '培训对象', dataIndex: 'target_audience', width: 90 },
    { title: '培训师', dataIndex: 'position_and_count', width: 110, ellipsis: true },
    { title: '培训方式', dataIndex: 'training_method', width: 70 },
    { title: '考核方式', dataIndex: 'assessment_method', width: 70 },
    { title: '培训地点', dataIndex: 'location', width: 100, ellipsis: true },
    { title: '课时', dataIndex: 'duration_hours', width: 50 },
    { title: '实施日期', dataIndex: 'confirm_date', width: 95 },
    { title: '注意事项', dataIndex: 'notes', width: 100, ellipsis: true },
    { title: '备注', dataIndex: 'remarks', width: 80, ellipsis: true },
    {
      title: '操作', width: 180, fixed: 'right' as const,
      render: (_: any, record: any) => (
        <Space size="small">
          <Button type="link" size="small" icon={<EditOutlined />}
            onClick={() => openEdit(record)}>编辑</Button>
          <Button type="link" size="small" icon={<BellOutlined />}
            onClick={() => goToNotification(record)}>通知</Button>
          <Popconfirm title="确认删除？" onConfirm={() => handleDelete(record.id)}>
            <Tooltip title="删除">
              <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="删除" />
            </Tooltip>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  const createModal = (
    <Modal
      title={editingItem ? '编辑培训计划' : '新建培训计划'}
      open={createOpen}
      onCancel={() => { setCreateOpen(false); setEditingItem(null); createForm.resetFields() }}
      onOk={handleOk}
      confirmLoading={creating}
      okText={editingItem ? '保存' : '创建'}
      width={600}
    >
        <Form form={createForm} layout="vertical" className="mt-4">
          <div className="grid grid-cols-2 gap-x-4">
            <Form.Item name="month" label="月份"><DatePicker picker="month" className="w-full" /></Form.Item>
            <Form.Item name="duration_hours" label="课时"><InputNumber min={0} step={0.5} className="w-full" /></Form.Item>
            <Form.Item name="training_method" label="培训方式">
              <Select options={['面授','自学','面授+自学','自学+面授'].map(v=>({value:v,label:v}))} allowClear />
            </Form.Item>
            <Form.Item name="assessment_method" label="考核方式">
              <Select options={['笔试','问答','笔试+问答'].map(v=>({value:v,label:v}))} allowClear />
            </Form.Item>
          </div>
          <Form.Item name="content_and_textbook" label="培训内容"><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="target_audience" label="培训对象">
            <Select mode="multiple" placeholder="选择部门" options={deptOptions} showSearch
              filterOption={(i,o) => (o?.label??'').includes(i)} />
          </Form.Item>
          <Form.Item name="position_and_count" label="培训师">
            <Select placeholder="选择培训师" options={trainerOptions} showSearch allowClear
              filterOption={(i,o) => (o?.label??'').includes(i)} />
          </Form.Item>
          <div className="grid grid-cols-2 gap-x-4">
            <Form.Item name="location" label="培训地点"><Input /></Form.Item>
            <Form.Item name="confirm_date" label="实施日期"><DatePicker className="w-full" /></Form.Item>
          </div>
          <Form.Item name="notes" label="注意事项"><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="remarks" label="备注"><Input /></Form.Item>
        </Form>
    </Modal>
  )

  return (
    <div className="space-y-6">
      <PageHeader
        title={planInfo ? `${planInfo.dept} · ${planInfo.year}年度培训计划` : '年度培训计划'}
        description={`共 ${items.length} 条明细`}
        actions={
          <Space>
            <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => router.push('/hr/training/annual-plan')}>返回计划列表</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建计划</Button>
            <PageGuideButton />
          </Space>
        }
      />

      {/* 厂级计划只有培训执行一页：直接列计划明细条目，行内「编辑」「执行/进入」「删除」
          （12-16 用户：行内「通知」去掉了，材料在批次详情里生成）；部门计划保持只有明细。
          批次按计划年份过滤。 */}
      {/* 是不是厂级计划要等计划信息取到才知道：加载期间只出转圈，
          免得先按部门计划闪一下明细表、再切成执行页 */}
      {loading && !planInfo ? (
        <div className="flex justify-center py-20"><Spin size="large" /></div>
      ) : isFactoryPlan ? (
        <>
          {planInfo ? (
            <FactoryTrainingClient
              year={planInfo.year}
              embedded
              // 「通知培训管理员转训」按计划 ID 汇总这份计划的待转训内容
              planId={planId}
              planItems={items.map((it: any): PlanItemLite => ({
                id: it.id,
                month: it.month,
                content_and_textbook: it.content_and_textbook,
                target_audience: it.target_audience,
                position_and_count: it.position_and_count,
                training_method: it.training_method,
                assessment_method: it.assessment_method,
                location: it.location,
                duration_hours: it.duration_hours,
                confirm_date: it.confirm_date,
                notes: it.notes,
                remarks: it.remarks,
              }))}
              onEdit={(item) => openEdit(item)}
              onDelete={(item) => handleDelete(item.id)}
            />
          ) : null}
          {createModal}
        </>
      ) : (
        <>
          <Table
            dataSource={items}
            rowKey="id"
            loading={loading}
            size="small"
            scroll={{ x: 1050 }}
            pagination={false}
            columns={columns}
          />
          {createModal}
        </>
      )}

    </div>
  )
}

// ─── 路由入口 ───
function AnnualPlanContent() {
  const searchParams = useSearchParams()
  const planId = searchParams.get('id')
  // 默认跟随当前年，跨年自动切（选项在 PlanListView 里按当前年 ±2 延伸，不写死年份表）
  const [year, setYear] = useState(() => dayjs().year())
  const [keyword, setKeyword] = useState('')
  const [reloadKey, setReloadKey] = useState(0)

  if (planId) {
    return <PlanDetailView planId={planId} />
  }

  return (
    <PlanListView
      year={year} keyword={keyword} reloadKey={reloadKey}
      onYearChange={(y) => { setYear(y); setReloadKey(k => k + 1) }}
      onKeywordChange={setKeyword}
      onReload={() => setReloadKey(k => k + 1)}
    />
  )
}

export default function AnnualPlanPage() {
  return (
    <Suspense fallback={<div className="flex justify-center py-20"><Spin size="large" /></div>}>
      <AnnualPlanContent />
    </Suspense>
  )
}
