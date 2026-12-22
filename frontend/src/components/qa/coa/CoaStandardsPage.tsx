'use client'

import { useState } from 'react'
import type { ReactNode } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Dropdown, Form, Input, Modal, Select, Skeleton, Space, Table, Tag } from 'antd'
import type { MenuProps } from 'antd'
import {
  AimOutlined,
  DeleteOutlined,
  FileAddOutlined,
  LinkOutlined,
  MoreOutlined,
  PlusOutlined,
  SettingOutlined,
} from '@ant-design/icons'
import { actionError, EmptyState, qaPageStyle } from '@/components/qa/deviation/shared'
import { PageHeading } from '@/components/shared/PageHeading'
import { usePermission } from '@/hooks/usePermission'
import {
  createCoaProduct,
  createCoaStandard,
  deleteCoaStandard,
  replaceCoaProductFields,
  replaceCoaStandardItems,
  updateCoaStandard,
} from '@/actions/qa'
import {
  fetchCoaProductFields,
  fetchCoaProducts,
  fetchCoaStandardDetail,
  fetchCoaStandards,
} from '@/lib/api/qa'
import type { CoaProduct, CoaProductField, CoaStandard } from '@/types/qa'
import { confirmAsync, DANGER_OK_PROPS, TemplateStatusTag } from './CoaShared'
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
import { CoaStandardItemsEditor } from './CoaStandardItemsEditor'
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
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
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
  // 导入建标准时没接着标注的那份 docx：留给这个标准之后那次「模板标注」，刷新页面就没了
  const [keptDocx, setKeptDocx] = useState<{ standardId: string; file: File } | null>(null)
  const [savingItems, setSavingItems] = useState(false)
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

  /** 导入 docx 建完标准：页面落到新建的标准上，勾了「接着标注」就打开标注抽屉。 */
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
    } else {
      setKeptDocx({ standardId: standard.id, file: imported.file })
    }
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

  /** 快捷跳转：带着当前产品与模板码去出具登记页，落地就是同一套标准。 */
  const openIssuance = () => {
    if (!activeProduct || !currentStandard) return
    router.push(
      `/qa/coa/issuance?product=${encodeURIComponent(activeProduct.code)}&standard=${encodeURIComponent(currentStandard.code)}`
    )
  }

  /** 打开模板标注抽屉：导入时留着的那份 docx 还在就直接用，不用再传一次。 */
  const openBinding = (standard: CoaStandard, filter?: ReviewFilter) => {
    const file = keptDocx?.standardId === standard.id ? keptDocx.file : null
    setBindingTarget({
      standardId: standard.id,
      label: `${standard.code} ${standard.name}`,
      file,
      filter,
    })
    if (file) setKeptDocx(null)
  }

  // 低频操作收进 ⋯：新建标准一个月用几次，产品管理更低频，都不该占首屏按钮位；
  // 「导入 docx」留在明面——从历史 COA 建标准是这里最常用的入口
  const scopeMenu: MenuProps['items'] = [
    { key: 'create', label: '新建标准', icon: <PlusOutlined /> },
    { key: 'products', label: '产品管理', icon: <SettingOutlined /> },
  ]
  const templateStatusOf = detail?.template_status ?? currentStandard?.template_status
  const conclusionBoundOf = detail?.conclusion_bound ?? currentStandard?.conclusion_bound
  // 还没标注 / 需重新核对 / 没标结论位：这几种都挡着「生成 COA」，把直达按钮提到明面
  const templateAction = templateAttention(templateStatusOf, conclusionBoundOf)
  const standardMenu: MenuProps['items'] = [
    ...(templateStatusOf === 'bound'
      ? [{ key: 'annotate', label: '模板标注', icon: <AimOutlined /> }]
      : []),
    { type: 'divider' as const },
    { key: 'delete', label: '删除标准', icon: <DeleteOutlined />, danger: true },
  ]

  return (
    <div className={styles.page} style={qaPageStyle} data-coa-standards>
      <PageHeading
        title="COA 客户标准配置"
        subtitle="一个产品多套客户标准；按模板维护批次信息字段与检测项目。"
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
          <div className={styles.scopeBar}>
            <div className={styles.scopeFieldProduct}>
              <label className={styles.scopeLabel} htmlFor="coa-standard-product">
                产品
              </label>
              <Select
                id="coa-standard-product"
                size="small"
                className={styles.scopeSelect}
                aria-label="当前产品"
                placeholder="选择产品"
                value={activeProduct?.id}
                showSearch={{ optionFilterProp: 'label' }}
                options={products.map((p) => ({ value: p.id, label: `${p.code} ${p.name}` }))}
                onChange={(id) => {
                  setPickedProductId(id)
                  setPickedStandardId(null)
                  // 切产品清模板参数：旧模板码不属于新产品，回落其第一个（派生不写 URL）
                  syncUrl({
                    product: products.find((p) => p.id === id)?.code ?? null,
                    standard: null,
                  })
                }}
              />
            </div>

            <div className={styles.scopeFieldStandard}>
              <label className={styles.scopeLabel} htmlFor="coa-standard-choice">
                标准
              </label>
              <Select
                id="coa-standard-choice"
                size="small"
                className={styles.scopeSelect}
                aria-label="客户标准"
                placeholder={standards.length === 0 ? '该产品暂无标准' : '选择客户标准'}
                value={currentStandard?.id}
                disabled={standardsQuery.isLoading || standards.length === 0}
                loading={standardsQuery.isLoading}
                showSearch={{ optionFilterProp: 'label' }}
                options={standards.map((s) => ({ value: s.id, label: `${s.code} ${s.name}` }))}
                onChange={(id) => {
                  setPickedStandardId(id)
                  syncUrl({ standard: standards.find((s) => s.id === id)?.code ?? null })
                }}
              />
              <span className={styles.scopeCount}>
                {standardsQuery.isLoading ? '—' : `${standards.length} 套`}
              </span>
            </div>

            {canManage && (
              <div className={styles.scopeActions}>
                <Button size="small" type="primary" icon={<FileAddOutlined />} onClick={() => setImportOpen(true)}>
                  导入 docx
                </Button>
                <Dropdown
                  menu={{
                    items: scopeMenu,
                    onClick: ({ key }) => {
                      if (key === 'create') handleOpenCreate()
                      if (key === 'products') setProductModalOpen(true)
                    },
                  }}
                  trigger={['click']}
                  placement="bottomRight"
                >
                  <Button size="small" type="text" icon={<MoreOutlined />} aria-label="标准与产品管理" />
                </Dropdown>
              </div>
            )}
          </div>

          <div className={styles.sheet}>
            {currentStandard ? (
              <>
                <header className={styles.sheetHead}>
                  <div className={styles.sheetIdentity}>
                    <div className={styles.sheetTopline}>
                      <span className={styles.sheetCode}>模板 {currentStandard.code}</span>
                      <SourcePill source={currentStandard.source} />
                      <TemplateStatusTag status={templateStatusOf} conclusionBound={conclusionBoundOf} />
                    </div>
                    <h2 className={styles.sheetTitle} title={currentStandard.name}>
                      {currentStandard.name}
                    </h2>
                    <dl className={styles.sheetMeta}>
                      {/* 三项都没填时收成一句，不再并排三个"未指定" */}
                      {currentStandard.customer && (
                        <MetaItem label="客户">{currentStandard.customer}</MetaItem>
                      )}
                      {currentStandard.market && (
                        <MetaItem label="药典">{currentStandard.market}</MetaItem>
                      )}
                      {currentStandard.version && (
                        <MetaItem label="版本">{currentStandard.version}</MetaItem>
                      )}
                      {!currentStandard.customer &&
                        !currentStandard.market &&
                        !currentStandard.version && (
                          <span className={styles.metaEmpty}>客户 / 药典 / 版本 未填写</span>
                        )}
                      <MetaItem label="已登记 COA">{currentStandard.report_count ?? 0} 份</MetaItem>
                    </dl>
                  </div>
                  {(canIssue || canManage) && (
                    <div className={styles.sheetActions}>
                      {canIssue && (
                        <Button
                          size="small"
                          icon={<LinkOutlined />}
                          title="跳到这套模板的出具登记"
                          onClick={openIssuance}
                        >
                          出具登记
                        </Button>
                      )}
                      {canManage && (
                        <>
                          {templateAction.action && (
                            <Button
                              size="small"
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
                          <Button
                            size="small"
                            onClick={() => setEditingStandard(currentStandard)}
                          >
                            编辑信息
                          </Button>
                          <Dropdown
                            menu={{
                              items: standardMenu,
                              onClick: ({ key }) => {
                                if (key === 'annotate') openBinding(currentStandard)
                                if (key === 'delete') handleDeleteStandard(currentStandard)
                              },
                            }}
                            trigger={['click']}
                            placement="bottomRight"
                          >
                            <Button
                              size="small"
                              type="text"
                              icon={<MoreOutlined />}
                              aria-label="更多模板操作"
                            />
                          </Dropdown>
                        </>
                      )}
                    </div>
                  )}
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
                    <CoaStandardItemsEditor
                      key={detail.id + String(detail.item_count)}
                      initialItems={detail.items ?? []}
                      canManage={canManage}
                      title="检测项目"
                      hint={`共 ${detail.items?.length ?? currentStandard.item_count ?? 0} 项，顺序即 COA 报告顺序`}
                      saving={savingItems}
                      onSave={async (items) => {
                        setSavingItems(true)
                        try {
                          const result = await replaceCoaStandardItems(detail.id, items)
                          if (!result.success) {
                            message.error(actionError(result))
                            return false
                          }
                          message.success(`已保存 ${items.length} 个项目`)
                          invalidate()
                          return true
                        } finally {
                          setSavingItems(false)
                        }
                      }}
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
              </>
            ) : standardsQuery.isLoading ? (
              <div className={styles.sheetLoading}>
                <Skeleton active paragraph={{ rows: 4 }} />
              </div>
            ) : (
              <div className={styles.sheetEmpty}>
                <EmptyState
                  title="这个产品还没有客户标准"
                  hint="用上方「新建标准」手工建，或「导入 docx」从历史 COA 报告生成草稿再确认。"
                />
              </div>
            )}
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
          onClose={() => setImportOpen(false)}
          products={products}
          onSaved={handleImported}
        />
      )}

      {bindingTarget && (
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
