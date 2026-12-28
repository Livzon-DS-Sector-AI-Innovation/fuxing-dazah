'use client'

import { useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Dropdown, Form, Input, Modal, Skeleton, Space, Table, Tag } from 'antd'
import type { MenuProps } from 'antd'
import {
  AimOutlined,
  CheckCircleOutlined,
  DeleteOutlined,
  EditOutlined,
  FileAddOutlined,
  LinkOutlined,
  MoreOutlined,
  PlusOutlined,
  StopOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import { actionError, EmptyState, qaPageStyle } from '@/components/qa/deviation/shared'
import { PageHeading } from '@/components/shared/PageHeading'
import { usePermission } from '@/hooks/usePermission'
import {
  createCoaProduct,
  createCoaStandard,
  deleteCoaStandard,
  replaceCoaProductFields,
  updateCoaStandard,
} from '@/actions/qa'
import {
  fetchCoaMatrix,
  fetchCoaProductFields,
  fetchCoaProducts,
  fetchCoaStandardDetail,
  fetchCoaStandards,
  migrateCoaReports,
} from '@/lib/api/qa'
import type {
  CoaMigrateSources,
  CoaProduct,
  CoaProductField,
  CoaReport,
  CoaStandard,
} from '@/types/qa'
import { confirmAsync, DANGER_OK_PROPS } from './CoaShared'
import {
  CoaBatchFieldsEditor,
  rowsToFieldPayload,
  stripBuiltinFields,
  toFieldRow,
  validateFieldRows,
  type CoaBatchFieldRow,
} from './CoaBatchFieldsEditor'
import { CoaImportStandardModal, type CoaImportedStandard } from './CoaImportStandardModal'
import { CoaTemplateBindingDrawer } from './CoaTemplateBindingDrawer'
import { templateAttention, type ReviewFilter } from './coaTemplateBindingModel'
import { CoaStandardFieldsSection } from './CoaStandardFieldsSection'
import { CoaStandardItemsSection } from './CoaStandardItemsSection'
import { CoaVersionMigrateModal } from './CoaVersionMigrateModal'
import { buildMigratePlan } from './coaVersionMigrateModel'
import {
  CoaStandardIndex,
  getCoaStandardStatus,
  type CoaStandardTone,
} from './CoaStandardIndex'
import {
  focusFirstError,
  standardCodeRule,
  STANDARD_CODE_VALIDATE_TRIGGER,
} from './coaStandardCode'
import styles from './CoaStandardsPage.module.css'

const TEMPLATE_ACTION_LABEL = {
  annotate: '去标注模板',
  review: '去核对模板标注',
  conclusion: '标注结论位',
} as const

/** 产品管理弹窗：新增 + 启停（产品删除有标准引用守卫，前端不提供入口）。 */
function ProductManageModal({
  onClose,
  products,
  canManage,
}: {
  onClose: () => void
  products: CoaProduct[]
  canManage: boolean
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [form] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const [creating, setCreating] = useState(false)
  // 字段配置编辑目标：独立弹窗（条件挂载，初始行集按已加载配置生成）
  const [fieldsProduct, setFieldsProduct] = useState<CoaProduct | null>(null)

  const handleCreate = async () => {
    // 校验失败由表单行内提示；吞掉 rejection，避免控制台未捕获错误
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    setSaving(true)
    try {
      const result = await createCoaProduct({
        code: values.code,
        name: values.name,
        name_en: values.name_en || null,
      })
      if (!result.success) {
        message.error(actionError(result))
        return
      }
      message.success('产品已创建')
      form.resetFields()
      setCreating(false)
      void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal title="产品管理" open onCancel={onClose} footer={null} width={600}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, marginBottom: 12 }}>
        <span style={{ color: 'var(--color-steel)', fontSize: 12 }}>共 {products.length} 个产品</span>
        {canManage && !creating && (
          <Button size="small" icon={<PlusOutlined />} onClick={() => setCreating(true)}>
            新增产品
          </Button>
        )}
      </div>

      {creating && (
        <Form
          form={form}
          layout="vertical"
          style={{
            marginBottom: 12,
            padding: 12,
            background: 'var(--color-surface)',
            border: '1px solid var(--color-hairline)',
            borderRadius: 10,
          }}
        >
          <div style={{ display: 'grid', gridTemplateColumns: '104px 1fr 1fr', gap: '0 12px' }}>
            <Form.Item name="code" label="短码" rules={[{ required: true, message: '短码必填' }]} style={{ marginBottom: 8 }}>
              <Input placeholder="如 HAF" />
            </Form.Item>
            <Form.Item name="name" label="产品中文名" rules={[{ required: true, message: '品名必填' }]} style={{ marginBottom: 8 }}>
              <Input placeholder="如 盐酸万古霉素" />
            </Form.Item>
            <Form.Item name="name_en" label="英文名（可选）" style={{ marginBottom: 8 }}>
              <Input placeholder="如 Vancomycin HCl" />
            </Form.Item>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <Button
              size="small"
              onClick={() => {
                setCreating(false)
                form.resetFields()
              }}
            >
              取消
            </Button>
            <Button size="small" type="primary" loading={saving} onClick={handleCreate}>
              创建
            </Button>
          </div>
        </Form>
      )}

      <Table<CoaProduct>
        rowKey="id"
        size="small"
        dataSource={products}
        pagination={false}
        scroll={{ y: 300 }}
        columns={[
          { title: '短码', dataIndex: 'code', width: 80 },
          { title: '品名', dataIndex: 'name' },
          { title: '标准数', dataIndex: 'standard_count', width: 76, align: 'center', render: (v) => v ?? 0 },
          {
            title: '状态',
            dataIndex: 'is_active',
            width: 76,
            render: (v: boolean) => (v ? <Tag color="success">启用</Tag> : <Tag>停用</Tag>),
          },
          ...(canManage
            ? [
                {
                  title: '操作',
                  width: 72,
                  render: (_v: unknown, product: CoaProduct) => (
                    <Button type="text" size="small" onClick={() => setFieldsProduct(product)}>
                      字段
                    </Button>
                  ),
                },
              ]
            : []),
        ]}
      />

      {fieldsProduct && (
        <ProductFieldsModal product={fieldsProduct} onClose={() => setFieldsProduct(null)} />
      )}
    </Modal>
  )
}

/** 字段配置编辑面板：持有可编辑行集，保存动作由自带底栏触发。 */
function FieldsPanel({
  initialFields,
  productId,
  onDone,
}: {
  initialFields: CoaProductField[]
  productId: string
  onDone: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  // 内置 3 字段（品名/批号/流水号）由编辑器恒定置顶展示，行集只留自定义
  const [rows, setRows] = useState<CoaBatchFieldRow[]>(() =>
    stripBuiltinFields(initialFields).map(toFieldRow)
  )
  const [saving, setSaving] = useState(false)

  const handleAdd = () =>
    setRows([...rows, toFieldRow({ key: '', label_cn: '', field_type: 'text' })])

  const handleSave = async () => {
    const problem = validateFieldRows(rows)
    if (problem) {
      message.warning(problem)
      return
    }
    setSaving(true)
    try {
      const result = await replaceCoaProductFields(productId, rowsToFieldPayload(rows))
      if (!result.success) {
        message.error(actionError(result))
        return
      }
      message.success('字段配置已保存')
      void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
      onDone()
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 10 }}>
        <Button size="small" icon={<PlusOutlined />} onClick={handleAdd}>
          新增字段
        </Button>
      </div>
      <CoaBatchFieldsEditor rows={rows} onChange={setRows} editable />
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
        <Button onClick={onDone}>关闭</Button>
        <Button type="primary" loading={saving} onClick={() => void handleSave()}>
          保存
        </Button>
      </div>
    </>
  )
}

/** 产品批次信息字段配置弹窗：查看/编辑/全量替换（可脱离 docx 导入独立维护）。 */
function ProductFieldsModal({
  product,
  onClose,
}: {
  product: CoaProduct
  onClose: () => void
}) {
  const { data: fields, isLoading } = useQuery({
    queryKey: ['qa', 'coa', 'product-fields', product.id],
    queryFn: () => fetchCoaProductFields(product.id),
    // 弹窗期短生命周期，关闭即弃；重开时拿最新配置做初始行集
    staleTime: 0,
  })

  return (
    <Modal
      title={`批次信息字段 — ${product.code} ${product.name}`}
      open
      onCancel={onClose}
      footer={null}
      width={760}
    >
      {isLoading || fields === undefined ? (
        <Skeleton active paragraph={{ rows: 4 }} />
      ) : (
        <FieldsPanel key={product.id} initialFields={fields} productId={product.id} onDone={onClose} />
      )}
    </Modal>
  )
}

/** 标准头信息编辑：低频操作收进弹窗，让标准单页保持文档式阅读。 */
function StandardInfoModal({
  standard,
  standards,
  productCode,
  onClose,
  onSaved,
}: {
  standard: CoaStandard
  /** 同产品下的全部标准：模板编号在产品内唯一，校验时排除自己 */
  standards: CoaStandard[]
  productCode: string
  onClose: () => void
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  const [saving, setSaving] = useState(false)

  const handleSave = async () => {
    const values = await form.validateFields().catch(() => {
      focusFirstError(form)
      return null
    })
    if (!values) return
    setSaving(true)
    try {
      const result = await updateCoaStandard(standard.id, {
        code: values.code,
        name: values.name,
        customer: values.customer || null,
        execution_standard: values.execution_standard || null,
        market: values.market || null,
        version: values.version || null,
      })
      if (!result.success) {
        message.error(actionError(result))
        return
      }
      message.success('标准信息已保存')
      onSaved()
      onClose()
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      title="编辑标准信息"
      open
      width={560}
      onCancel={onClose}
      // 底栏自己画：antd 的 onOk 一旦返回 Promise，校验没过时要么抛出没人接的
      // rejection，要么把弹窗关掉，两头都不对
      footer={[
        <Button key="cancel" onClick={onClose}>
          取消
        </Button>,
        <Button key="save" type="primary" loading={saving} onClick={() => void handleSave()}>
          保存
        </Button>,
      ]}
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{
          code: standard.code,
          name: standard.name,
          customer: standard.customer ?? '',
          execution_standard: standard.execution_standard ?? '',
          market: standard.market ?? '',
          version: standard.version ?? '',
        }}
      >
        <Form.Item
          name="code"
          label="模板编号"
          validateTrigger={STANDARD_CODE_VALIDATE_TRIGGER}
          rules={[
            { required: true, message: '模板编号必填' },
            standardCodeRule(standards, {
              productCode,
              excludeId: standard.id,
              fix: '请换一个编号',
            }),
          ]}
        >
          <Input />
        </Form.Item>
        <Form.Item name="name" label="标准名称" rules={[{ required: true, message: '标准名称必填' }]}>
          <Input />
        </Form.Item>
        <Form.Item name="customer" label="客户">
          <Input placeholder="可选" />
        </Form.Item>
        <div style={{ display: 'grid', gridTemplateColumns: '1.1fr 1fr 1fr', gap: 12 }}>
          <Form.Item name="execution_standard" label="执行标准">
            <Input placeholder="如 SOP.02.3205.006" />
          </Form.Item>
          <Form.Item name="market" label="药典">
            <Input placeholder="USP / EP" />
          </Form.Item>
          <Form.Item name="version" label="版本">
            <Input placeholder="如 2026" />
          </Form.Item>
        </div>
      </Form>
    </Modal>
  )
}

function SourcePill({ source }: { source: CoaStandard['source'] }) {
  return (
    <span className={`${styles.source} ${source === 'import' ? styles.sourceImport : styles.sourceManual}`}>
      {source === 'import' ? '导入' : '手工'}
    </span>
  )
}

function MetaItem({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className={styles.metaItem}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

const STATUS_TONE_CLASS: Record<CoaStandardTone, string> = {
  ready: styles.statusReady,
  attention: styles.statusAttention,
  idle: styles.statusIdle,
}

/** 模板就绪状态：统一的一句话，不把「可生成 COA」和「结论位未标注」并排成两个 Tag。 */
function StatusPill({ label, tone }: { label: string; tone: CoaStandardTone }) {
  return (
    <span className={`${styles.statusPill} ${STATUS_TONE_CLASS[tone]}`}>
      <span className={styles.statusDot} aria-hidden="true" />
      {label}
    </span>
  )
}

export function CoaStandardsPage() {
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const { hasPermission } = usePermission()
  // 无 manage 权限整页只读提示（配置页几乎全是写操作，apr 同口径）
  const canManage = hasPermission('qa:coa:manage')
  // 出具登记的反向入口：没有 issue 的人跳过去只能看，不给按钮
  const canIssue = hasPermission('qa:coa:issue')
  const router = useRouter()
  // 选择状态同步进 URL（?product=产品代码&standard=模板码），刷新/分享链接恢复
  // 现场。APR 录入页同款两层结构：picked* 只存显式切换的 ID，URL 字符在渲染期
  // 解析成 ID（列表异步加载，effect 镜像 state 被 eslint 禁）；派生回落（第一个）
  // 不写回 URL，用户显式切换时才同步链接。
  const searchParams = useSearchParams()
  const productParam = searchParams.get('product')
  const standardParam = searchParams.get('standard')
  const [pickedProductId, setPickedProductId] = useState<string | null>(null)
  const [pickedStandardId, setPickedStandardId] = useState<string | null>(null)
  const [productModalOpen, setProductModalOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [editingStandard, setEditingStandard] = useState<CoaStandard | null>(null)
  // 正在标注模板的标准；file 只在「导入 docx 建标准」后带过来
  const [bindingTarget, setBindingTarget] = useState<{
    standardId: string
    label: string
    file: File | null
    /** 抽屉打开时清单先看哪一页（为「标注结论位」进来时是「未标注」） */
    filter?: ReviewFilter
  } | null>(null)
  // 「更新版本」：正在导入新 docx 的旧标准；导入抽屉关掉即清空
  const [versionOf, setVersionOf] = useState<CoaStandard | null>(null)
  // 迁入确认：新旧两版的字段对不齐时要人看一眼。对得齐的直接迁，不进这个状态
  const [migrating, setMigrating] = useState<{
    old: CoaStandard
    next: CoaStandard
    pendingRows: CoaReport[]
  } | null>(null)
  // 点完“迁入”在等详情/计划返回的那一小段时间：按钮 loading，防双击发两次
  const [migrationStartingId, setMigrationStartingId] = useState<string | null>(null)
  const migrationStarting = useRef(false)
  const [savingCreate, setSavingCreate] = useState(false)
  const [createForm] = Form.useForm()

  /** 把局部改动合并进当前查询串；空值即删除该参数。 */
  const syncUrl = (patch: Record<string, string | null>) => {
    const params = new URLSearchParams(searchParams.toString())
    for (const [key, value] of Object.entries(patch)) {
      if (value == null || value === '') params.delete(key)
      else params.set(key, value)
    }
    const query = params.toString()
    router.replace(query ? `/qa/coa/standards?${query}` : '/qa/coa/standards', { scroll: false })
  }

  const productsQuery = useQuery({
    queryKey: ['qa', 'coa', 'products'],
    queryFn: () => fetchCoaProducts(false),
  })
  const products = productsQuery.data ?? []
  // 选中优先级：显式切换（ID 须仍存在）> URL 产品代码（不存在视为无效）> 第一个
  const pickedProduct = products.some((p) => p.id === pickedProductId) ? pickedProductId : null
  const urlProductId = productParam
    ? (products.find((p) => p.code === productParam)?.id ?? null)
    : null
  const activeProductId = pickedProduct ?? urlProductId ?? products[0]?.id ?? null
  const activeProduct = products.find((p) => p.id === activeProductId) ?? null

  const standardsQuery = useQuery({
    queryKey: ['qa', 'coa', 'standards', activeProduct?.id],
    queryFn: () => fetchCoaStandards(activeProduct!.id),
    enabled: !!activeProduct,
  })
  // 下拉按模板编号自然排序（数字段按数值比较），不依赖后端返回顺序
  const standards = [...(standardsQuery.data ?? [])].sort((a, b) =>
    a.code.localeCompare(b.code, 'en', { numeric: true })
  )
  // 标准选中：显式切换 > URL 模板码（仅在本产品的标准列表内解析）> 第一个
  const pickedStandard = standards.some((s) => s.id === pickedStandardId) ? pickedStandardId : null
  const urlStandardId = standardParam
    ? (standards.find((s) => s.code === standardParam)?.id ?? null)
    : null
  const currentStandardId = pickedStandard ?? urlStandardId ?? standards[0]?.id ?? null
  const currentStandard = standards.find((s) => s.id === currentStandardId) ?? null

  const detailQuery = useQuery({
    queryKey: ['qa', 'coa', 'standard-detail', currentStandard?.id],
    queryFn: () => fetchCoaStandardDetail(currentStandard!.id),
    enabled: !!currentStandard,
  })
  const detail = detailQuery.data ?? null
  // 被新版本接替的旧标准：它名下还有几条没出过报的登记没迁过去（页头「迁入」入口带着这个数）
  const successor = currentStandard?.superseded_by_id
    ? (standards.find((s) => s.id === currentStandard.superseded_by_id) ?? null)
    : null
  const oldMatrixQuery = useQuery({
    queryKey: ['qa', 'coa', 'matrix', activeProduct?.id, currentStandard?.id],
    queryFn: () => fetchCoaMatrix(activeProduct!.id, [currentStandard!.id]),
    enabled: !!activeProduct && !!successor,
  })
  const pendingToMigrate = (oldMatrixQuery.data?.rows ?? []).filter(
    (row) => !(row.issued_count ?? 0)
  ).length

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
  }

  /** 新建的标准先补进它所属产品的标准列表缓存：页面切过去时选中才有依托，不用等重新拉取。 */
  const seedStandard = (standard: CoaStandard) => {
    queryClient.setQueryData<CoaStandard[]>(
      ['qa', 'coa', 'standards', standard.product_id],
      (old) => (old?.some((s) => s.id === standard.id) ? old : [standard, ...(old ?? [])])
    )
  }

  const handleCreateStandard = async () => {
    const values = await createForm.validateFields().catch(() => {
      focusFirstError(createForm)
      return null
    })
    if (!values) return
    setSavingCreate(true)
    try {
      const result = await createCoaStandard({
        product_id: activeProduct!.id,
        code: values.code,
        name: values.name,
        customer: values.customer || null,
      })
      if (!result.success || !result.data) {
        message.error(actionError(result))
        return
      }
      message.success('标准已创建，请继续添加检测项目')
      createForm.resetFields()
      setCreateOpen(false)
      // 页面落到新建的标准上（含地址栏）：接着就是给它加项目
      seedStandard(result.data)
      setPickedStandardId(result.data.id)
      syncUrl({ standard: result.data.code })
      invalidate()
    } finally {
      setSavingCreate(false)
    }
  }

  /** 执行迁入并收尾。失败时异常原样抛出，由调用方提示。 */
  const runMigration = async (next: CoaStandard, sources: CoaMigrateSources) => {
    const result = await migrateCoaReports(next.id, sources)
    const kept = result.kept.length ? `，${result.kept.length} 条出过报的留在旧版本` : ''
    if (result.moved.length) {
      message.success(`已把 ${result.moved.length} 条未出报的登记迁入 ${next.code}${kept}`, 6)
    } else {
      message.info(`没有可迁入的登记${kept}`)
    }
    setMigrating(null)
    invalidate()
  }

  /** 迁入未出报登记：字段全能自动对应就无感直迁；有对不上/缺失的弹确认，等人在弹窗里定。 */
  const startMigration = async (old: CoaStandard, next: CoaStandard) => {
    if (!canManage || migrationStarting.current) return
    migrationStarting.current = true
    setMigrationStartingId(old.id)
    try {
      const [oldDetail, nextDetail, matrix] = await Promise.all([
        fetchCoaStandardDetail(old.id),
        fetchCoaStandardDetail(next.id),
        fetchCoaMatrix(next.product_id, [old.id]),
      ])
      const pendingRows = matrix.rows.filter((row) => !(row.issued_count ?? 0))
      if (!pendingRows.length) {
        message.info(`旧版本 ${old.code} 没有未出报的登记，无需迁入`)
        return
      }
      const plan = buildMigratePlan({
        newItems: nextDetail.items ?? [],
        newBatchFields: stripBuiltinFields(nextDetail.batch_fields ?? []),
        oldItems: oldDetail.items ?? [],
        oldBatchFields: stripBuiltinFields(oldDetail.batch_fields ?? []),
        pendingRows,
      })
      if (plan.needsConfirm) {
        setMigrating({ old: oldDetail, next: nextDetail, pendingRows })
        return
      }
      await runMigration(next, plan.sources)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '迁入失败，请稍后重试')
    } finally {
      migrationStarting.current = false
      setMigrationStartingId(null)
    }
  }

  /** 导入 docx 建完一份标准：页面落到新建的标准上；勾了「接着标注」的先记下，
   *  等导入抽屉关了再打开标注抽屉（只有单份导入才会要求接着标注，多份导入不标）。
   *  没勾的 docx 已在保存时传成模板文件。
   *  「更新版本」保存的：旧版本已随之停用，接着把它的未出报登记迁过来。 */
  const handleImported = (imported: CoaImportedStandard) => {
    const { product, standard } = imported
    // 顺手新建的产品同样先进缓存
    if (product) {
      queryClient.setQueryData<CoaProduct[]>(['qa', 'coa', 'products'], (old) =>
        old?.some((p) => p.id === product.id) ? old : [...(old ?? []), product]
      )
    }
    seedStandard(standard)
    setPickedProductId(standard.product_id)
    setPickedStandardId(standard.id)
    syncUrl({
      product: product?.code ?? products.find((p) => p.id === standard.product_id)?.code ?? null,
      standard: standard.code,
    })
    if (imported.annotate) {
      setBindingTarget({
        standardId: standard.id,
        label: `${standard.code} ${standard.name}`,
        file: imported.file,
      })
    }
    invalidate()
    if (imported.superseded) void startMigration(imported.superseded, standard)
  }

  const handleDeactivateStandard = (standard: CoaStandard) => {
    confirmAsync(modal, {
      title: `停用标准「${standard.code} ${standard.name}」？`,
      content: '停用后不能再登记新的出具记录；已登记的记录仍可修改、出具和重开。之后可以再启用。',
      okText: '停用',
      cancelText: '取消',
      okButtonProps: DANGER_OK_PROPS,
      onOk: async () => {
        const result = await updateCoaStandard(standard.id, { is_active: false })
        if (!result.success) {
          message.error(actionError(result))
          return
        }
        message.success('标准已停用')
        invalidate()
      },
    })
  }

  /** 启用是把停用撤回来，没有可误触的后果，直接执行。 */
  const handleActivateStandard = async (standard: CoaStandard) => {
    const result = await updateCoaStandard(standard.id, { is_active: true })
    if (!result.success) {
      message.error(actionError(result))
      return
    }
    message.success('标准已启用')
    invalidate()
  }

  const handleDeleteStandard = (standard: CoaStandard) => {
    confirmAsync(modal, {
      title: `删除标准「${standard.code} ${standard.name}」？`,
      content: '已有出具登记的标准不能删除（可停用）。',
      okText: '删除',
      cancelText: '取消',
      okButtonProps: DANGER_OK_PROPS,
      onOk: async () => {
        const result = await deleteCoaStandard(standard.id)
        if (!result.success) {
          message.error(actionError(result))
          return
        }
        message.success('标准已删除')
        // 删除后清模板参数：URL 里的码已失效，回落第一个（派生不写 URL）
        if (currentStandardId === standard.id) {
          setPickedStandardId(null)
          syncUrl({ standard: null })
        }
        invalidate()
      },
    })
  }

  const handleOpenCreate = () => {
    if (!activeProduct) return
    setCreateOpen(true)
  }

  /** 切产品：旧模板码不属于新产品，回落它的第一个标准（派生不写 URL）。 */
  const handleProductChange = (id: string) => {
    // 目录整列固定在侧边，从列表中间切标准/产品后要回到新标准的页头，而不是落在表中间。
    document.querySelector('main')?.scrollTo({ top: 0 })
    setPickedProductId(id)
    setPickedStandardId(null)
    syncUrl({
      product: products.find((p) => p.id === id)?.code ?? null,
      standard: null,
    })
  }

  /** 从目录切换标准：模板码写进地址栏，刷新或分享后仍落在同一套标准。 */
  const handleStandardChange = (id: string) => {
    document.querySelector('main')?.scrollTo({ top: 0 })
    setPickedStandardId(id)
    syncUrl({ standard: standards.find((s) => s.id === id)?.code ?? null })
  }

  /** 快捷跳转：带着当前产品与模板码去出具登记页，落地就是同一套标准。 */
  const openIssuance = () => {
    if (!activeProduct || !currentStandard) return
    router.push(
      `/qa/coa/issuance?product=${encodeURIComponent(activeProduct.code)}&standard=${encodeURIComponent(currentStandard.code)}`
    )
  }

  /** 打开模板标注抽屉。导入时留下的 docx 已经传成了该标准的模板文件，不用再传。 */
  const openBinding = (standard: CoaStandard, filter?: ReviewFilter) => {
    setBindingTarget({
      standardId: standard.id,
      label: `${standard.code} ${standard.name}`,
      file: null,
      filter,
    })
  }

  const templateStatusOf = detail?.template_status ?? currentStandard?.template_status
  const conclusionBoundOf = detail?.conclusion_bound ?? currentStandard?.conclusion_bound
  // 还没标注 / 需重新核对 / 没标结论位：这几种都挡着「生成 COA」，把直达按钮提到明面
  const templateAction = templateAttention(templateStatusOf, conclusionBoundOf)
  const statusMeta = getCoaStandardStatus({
    template_status: templateStatusOf,
    conclusion_bound: conclusionBoundOf,
    is_active: currentStandard?.is_active ?? true,
  })
  const standardActive = currentStandard?.is_active !== false
  // 有登记记录的标准删不掉（后端会拒）：退役用「停用」；一条记录都没有的才给「删除」
  const retireItems: MenuProps['items'] = standardActive
    ? currentStandard?.report_count
      ? [{ key: 'deactivate', label: '停用', icon: <StopOutlined /> }]
      : [{ key: 'delete', label: '删除标准', icon: <DeleteOutlined />, danger: true }]
    : [
        { key: 'activate', label: '启用', icon: <CheckCircleOutlined /> },
        ...(currentStandard?.report_count
          ? []
          : [
              { type: 'divider' as const },
              { key: 'delete', label: '删除标准', icon: <DeleteOutlined />, danger: true },
            ]),
      ]
  const standardMenu: MenuProps['items'] = [
    { key: 'edit', label: '编辑标准信息', icon: <EditOutlined /> },
    ...(templateStatusOf === 'bound'
      ? [{ key: 'annotate', label: '模板标注', icon: <AimOutlined /> }]
      : []),
    // 更新版本只对启用中的标准开放：已停用的多半是被接过一次
    ...(standardActive ? [{ key: 'upgrade', label: '更新版本', icon: <UploadOutlined /> }] : []),
    { type: 'divider' as const },
    ...retireItems,
  ]

  return (
    <div className={styles.page} style={qaPageStyle} data-coa-standards>
      <PageHeading
        className={styles.pageHeading}
        title="COA 客户标准配置"
        subtitle="每个产品可建多套客户标准，按标准维护批次信息字段、检测项目与检验方法。"
        actions={
          canManage ? (
            <Button type="primary" icon={<FileAddOutlined />} onClick={() => setImportOpen(true)}>
              导入 docx
            </Button>
          ) : undefined
        }
      />

      {!canManage && (
        <Alert type="info" showIcon title="只读模式：配置客户标准需要 qa:coa:manage 权限" style={{ marginBottom: 16 }} />
      )}

      {productsQuery.isLoading ? (
        <div className={styles.loadingPanel} aria-busy="true">
          <Skeleton active paragraph={{ rows: 6 }} />
        </div>
      ) : products.length === 0 ? (
        <div className={styles.sheet}>
          <div className={styles.sheetEmpty}>
            <EmptyState
              title="还没有产品"
              hint="COA 客户标准挂在产品下。先创建产品，再维护这个产品的客户标准；也可以直接从 docx 导入并建品。"
              action={
                <Space>
                  <Button onClick={() => setProductModalOpen(true)}>打开产品管理</Button>
                  {canManage && (
                    <Button type="primary" icon={<FileAddOutlined />} onClick={() => setImportOpen(true)}>
                      导入 docx
                    </Button>
                  )}
                </Space>
              }
            />
          </div>
        </div>
      ) : (
        <div className={styles.workspace}>
          <div className={styles.layout}>
            <div className={styles.indexSlot}>
              <CoaStandardIndex
                products={products}
                activeProduct={activeProduct!}
                standards={standards}
                standardsLoading={standardsQuery.isLoading}
                activeStandardId={currentStandardId}
                canManage={canManage}
                onProductChange={handleProductChange}
                onStandardChange={handleStandardChange}
                onManageProducts={() => setProductModalOpen(true)}
                onCreateStandard={handleOpenCreate}
              />
            </div>

            <div className={styles.detail}>
              {currentStandard ? (
                <article className={styles.sheet} aria-labelledby="coa-standard-title">
                  <header className={styles.sheetHead}>
                    <div className={styles.sheetTop}>
                      <div className={styles.identityLine}>
                        <span className={styles.sheetCode}>
                          <span className={styles.sheetCodePrefix}>模板</span>
                          <span className={styles.sheetCodeValue}>{currentStandard.code}</span>
                        </span>
                        <SourcePill source={currentStandard.source} />
                        <StatusPill label={statusMeta.label} tone={statusMeta.tone} />
                      </div>
                      {(canIssue || canManage) && (
                        <div className={styles.sheetActions}>
                          {canManage && templateAction.action && (
                            <Button
                              type="primary"
                              icon={<AimOutlined />}
                              onClick={() =>
                                // 只差结论位没标：清单直接落到「未标注」那一页
                                openBinding(
                                  currentStandard,
                                  templateAction.action === 'conclusion' ? 'unbound' : undefined
                                )
                              }
                            >
                              {TEMPLATE_ACTION_LABEL[templateAction.action]}
                            </Button>
                          )}
                          {canIssue && (
                            <Button
                              type={templateAction.action ? 'default' : 'primary'}
                              icon={<LinkOutlined />}
                              title="跳到这套模板的出具登记"
                              onClick={openIssuance}
                            >
                              出具登记
                            </Button>
                          )}
                          {canManage && (
                            <Dropdown
                              menu={{
                                items: standardMenu,
                                onClick: ({ key }) => {
                                  if (key === 'edit') setEditingStandard(currentStandard)
                                  if (key === 'annotate') openBinding(currentStandard)
                                  if (key === 'upgrade') {
                                    setVersionOf(currentStandard)
                                    setImportOpen(true)
                                  }
                                  if (key === 'deactivate') handleDeactivateStandard(currentStandard)
                                  if (key === 'activate') void handleActivateStandard(currentStandard)
                                  if (key === 'delete') handleDeleteStandard(currentStandard)
                                },
                              }}
                              trigger={['click']}
                              placement="bottomRight"
                            >
                              <Button
                                type="text"
                                icon={<MoreOutlined />}
                                aria-label="更多模板操作"
                              />
                            </Dropdown>
                          )}
                        </div>
                      )}
                    </div>

                    <h2
                      id="coa-standard-title"
                      className={styles.sheetTitle}
                      title={currentStandard.name}
                    >
                      {currentStandard.name}
                    </h2>

                    <dl className={styles.sheetMeta}>
                      {/* 四项都没填时收成一句，不再并排四个"未指定" */}
                      {currentStandard.customer && (
                        <MetaItem label="客户">{currentStandard.customer}</MetaItem>
                      )}
                      {currentStandard.execution_standard && (
                        <MetaItem label="执行标准">{currentStandard.execution_standard}</MetaItem>
                      )}
                      {currentStandard.market && (
                        <MetaItem label="药典">{currentStandard.market}</MetaItem>
                      )}
                      {currentStandard.version && (
                        <MetaItem label="版本">{currentStandard.version}</MetaItem>
                      )}
                      {!currentStandard.customer &&
                        !currentStandard.execution_standard &&
                        !currentStandard.market &&
                        !currentStandard.version && (
                          <span className={styles.metaEmpty}>
                            客户、执行标准、药典、版本未填写
                          </span>
                        )}
                      <MetaItem label="已登记 COA">{currentStandard.report_count ?? 0} 份</MetaItem>
                      {/* 被新版本接替：说清楚去了哪；旧版名下还有没出过报的登记时给迁入入口 */}
                      {successor && (
                        <MetaItem label="已被接替">
                          {successor.code}
                          {pendingToMigrate > 0 ? (
                            canManage ? (
                              <Button
                                type="link"
                                size="small"
                                className={styles.migrateLink}
                                loading={migrationStartingId === currentStandard.id}
                                onClick={() => void startMigration(currentStandard, successor)}
                              >
                                迁入未出报的登记（{pendingToMigrate}）
                              </Button>
                            ) : (
                              <span className={styles.metaEmpty}>
                                ，{pendingToMigrate} 条未出报的登记
                              </span>
                            )
                          ) : oldMatrixQuery.isSuccess ? (
                            <span className={styles.metaEmpty}>，没有未出报的登记</span>
                          ) : null}
                        </MetaItem>
                      )}
                    </dl>
                  </header>

                  <div className={styles.itemsSection}>
                    <div className={styles.sectionHead}>
                      <h3 className={styles.sectionTitle}>批次信息字段</h3>
                    </div>
                    {detail?.batch_fields ? (
                      <CoaStandardFieldsSection
                        key={detail.id + String(detail.batch_fields_custom) + detail.batch_fields.length}
                        standardId={detail.id}
                        fields={detail.batch_fields}
                        defaults={detail.product_fields ?? []}
                        custom={Boolean(detail.batch_fields_custom)}
                        canManage={canManage}
                        onSaved={invalidate}
                      />
                    ) : (
                      <Skeleton active paragraph={{ rows: 3 }} />
                    )}
                  </div>

                  <div className={styles.itemsSection}>
                    {detail ? (
                      // 检测项目一张表，连同每个项目对应的检验方法 SOP 号（按质量标准对齐后存在项目上）
                      <CoaStandardItemsSection
                        key={`${detail.id}:${(detail.items ?? []).map((item) => item.id).join(',')}`}
                        standard={detail}
                        canManage={canManage}
                        onSaved={invalidate}
                      />
                    ) : detailQuery.isError ? (
                      <EmptyState
                        title="标准详情加载失败"
                        hint="网络或服务异常，请重新加载。"
                        action={<Button onClick={() => void detailQuery.refetch()}>重新加载</Button>}
                      />
                    ) : (
                      <Skeleton active paragraph={{ rows: 6 }} />
                    )}
                  </div>
                </article>
              ) : standardsQuery.isLoading ? (
                <div className={styles.sheet}>
                  <div className={styles.sheetLoading}>
                    <Skeleton active paragraph={{ rows: 4 }} />
                  </div>
                </div>
              ) : (
                <div className={styles.sheet}>
                  <div className={styles.sheetEmpty}>
                    <EmptyState
                      title="这个产品还没有客户标准"
                      hint="「新建标准」可手工逐项维护；也可以从历史 COA 的 docx 导入，确认草稿后保存。"
                      action={
                        canManage ? (
                          <Space>
                            <Button icon={<PlusOutlined />} onClick={handleOpenCreate}>
                              新建标准
                            </Button>
                            <Button type="primary" icon={<FileAddOutlined />} onClick={() => setImportOpen(true)}>
                              导入 docx
                            </Button>
                          </Space>
                        ) : undefined
                      }
                    />
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {productModalOpen && (
        <ProductManageModal
          onClose={() => setProductModalOpen(false)}
          products={products}
          canManage={canManage}
        />
      )}

      {importOpen && (
        <CoaImportStandardModal
          onClose={() => {
            setImportOpen(false)
            setVersionOf(null)
          }}
          products={products}
          versionOf={versionOf ?? undefined}
          onSaved={handleImported}
        />
      )}

      {/* 导入抽屉还开着时先不挂标注抽屉：整批保存完、导入抽屉关了再打开；
          迁入要人确认时也排在标注前面——先把旧版本的登记安顿好，再去标新模板 */}
      {bindingTarget && !importOpen && !migrating && (
        <CoaTemplateBindingDrawer
          key={bindingTarget.standardId}
          standardId={bindingTarget.standardId}
          standardLabel={bindingTarget.label}
          pendingFile={bindingTarget.file}
          initialFilter={bindingTarget.filter}
          onClose={() => {
            // 抽屉里可能已经把模板文件传上去了（哪怕标注没保存）：列表上的模板状态要跟着刷新
            invalidate()
            setBindingTarget(null)
          }}
          onSaved={invalidate}
        />
      )}

      {migrating && (
        <CoaVersionMigrateModal
          old={migrating.old}
          next={migrating.next}
          pendingRows={migrating.pendingRows}
          onConfirm={(sources) => runMigration(migrating.next, sources)}
          onClose={() => setMigrating(null)}
        />
      )}

      {editingStandard && activeProduct && (
        <StandardInfoModal
          standard={editingStandard}
          standards={standards}
          productCode={activeProduct.code}
          onClose={() => setEditingStandard(null)}
          onSaved={invalidate}
        />
      )}

      {createOpen && activeProduct && (
        <Modal
          title={`新建客户标准（${activeProduct.code} ${activeProduct.name}）`}
          open
          onCancel={() => setCreateOpen(false)}
          footer={[
            <Button key="cancel" onClick={() => setCreateOpen(false)}>
              取消
            </Button>,
            <Button
              key="create"
              type="primary"
              loading={savingCreate}
              onClick={() => void handleCreateStandard()}
            >
              创建
            </Button>,
          ]}
        >
          <Form form={createForm} layout="vertical">
            <Form.Item
              name="code"
              label="模板编号"
              validateTrigger={STANDARD_CODE_VALIDATE_TRIGGER}
              rules={[
                { required: true, message: '模板编号必填（docx 导入登记时按它自动匹配）' },
                standardCodeRule(standards, { productCode: activeProduct.code, fix: '请换一个编号' }),
              ]}
            >
              <Input placeholder="如 3205" />
            </Form.Item>
            <Form.Item name="name" label="标准名称" rules={[{ required: true }]}>
              <Input placeholder="如 USP 内控版" />
            </Form.Item>
            <Form.Item name="customer" label="客户">
              <Input placeholder="可选" />
            </Form.Item>
          </Form>
        </Modal>
      )}
    </div>
  )
}
