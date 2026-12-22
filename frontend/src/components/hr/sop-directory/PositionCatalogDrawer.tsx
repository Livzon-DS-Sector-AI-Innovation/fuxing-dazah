'use client'

// 岗位目录清单抽屉：培训管理员自己维护的一份清单明细，导出「员工培训目录清单」（TEM.01.1106.003）。
// 第一次打开按岗位所挂板块的文件并集带出草稿；保存后清单归岗位自己，板块再变不自动同步
// （「重新从板块带出」重新取并集）。清单不参与新员工入职培训取数——那里仍按板块并集。
// 没有编辑权限的人只读，照样能导出。

import { useEffect, useMemo, useRef, useState } from 'react'
import {
  App,
  AutoComplete,
  Button,
  Drawer,
  Empty,
  Input,
  Skeleton,
  Spin,
  Table,
  Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  DownloadOutlined,
  PlusOutlined,
  ReloadOutlined,
  SaveOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import { saveSopPositionCatalog } from '@/actions/hr'
import { downloadBlob } from '@/lib/hr/download'
import {
  exportSopPositionCatalog,
  fetchSopCatalogTrainingCategories,
  fetchSopPositionCatalog,
  fetchSopPositionCatalogDraft,
} from '@/lib/api/hr/sopDirectory'
import type {
  SopCatalogItemSource,
  SopDocument,
  SopPositionCatalog,
  SopPositionCatalogItem,
} from '@/types/hr/sopDirectory'
import type { PositionTarget } from './PositionDetailDrawer'
import CatalogDocumentPickerModal from './CatalogDocumentPickerModal'
import { ToneTag } from './SopCells'
import styles from './sopDirectory.module.css'

interface Props {
  /** 最后一次打开的岗位；关闭后不清空（关闭动画期间还要显示） */
  target: PositionTarget | null
  open: boolean
  /** 能否编辑（培训管理 或 独立的岗位目录权限）；只读的人只能看和导出 */
  canManage: boolean
  onClose: () => void
}

/** 清单里的一行：服务端的明细或本地还没保存的行；key 只给表格认行用 */
interface CatalogRow {
  key: string
  id: string | null
  sop_document_id: string | null
  sop_number: string
  file_name: string
  section_name: string | null
  source: SopCatalogItemSource
}

type LineFields = Pick<
  SopPositionCatalogItem,
  'id' | 'sop_document_id' | 'sop_number' | 'file_name' | 'section_name' | 'source'
>

/** 清单表的总宽：抽屉 1080px 装得下；窗口更窄时表格自己横向滚动 */
const TABLE_WIDTH = 940
/** 清单表上下方的固定高度（抽屉头尾、清单信息、工具条、表头），列表区吃掉窗口剩下的 */
const LIST_CHROME_HEIGHT = 470

// 本地行键（只做 React 列表 key，不上送后端）。crypto.randomUUID 只在安全上下文
// （HTTPS / localhost）可用——服务器部署走内网 HTTP 时它是 undefined，报
// 「crypto.randomUUID is not a function」（2026-12-18 服务器报错修复）：
// 用随机串 + 会话内自增序号兜底，唯一性够 key 用
let localKeySeq = 0
const newLocalKey = () => {
  localKeySeq += 1
  return `local-${Math.random().toString(36).slice(2, 10)}-${localKeySeq}`
}

/** 列表区高度：虚拟表格只认数字，按窗口高度算；小窗口保底 320px（多出来的抽屉自己滚） */
function listHeight(): number {
  if (typeof window === 'undefined') return 440
  return Math.max(320, window.innerHeight - LIST_CHROME_HEIGHT)
}

function toRows(items: SopPositionCatalogItem[]): CatalogRow[] {
  // 已有行用服务端 id 当键，草稿行和新增行用本地键
  return items.map((item) => ({ key: item.id ?? newLocalKey(), ...item }))
}

/** 没保存过时的默认培训类别：「岗位职责：部门名称」（仍可手改） */
function defaultCategory(department: string | undefined): string {
  return department ? `岗位职责：${department}` : ''
}

/** 打开时的培训类别：保存过用保存值（清空就是空，不填回默认）；没保存过才自动生成
 * ——已保存的空类别重新打开又被显示成默认值、再保存会把默认值写回去（review 18） */
function initialCategory(
  data: SopPositionCatalog, department: string | undefined,
): string {
  if (data.is_saved) return data.training_category ?? ''
  return data.training_category || defaultCategory(department)
}

/** 清单内容的指纹：培训类别 + 每行的内容与顺序（去空白后比），用来判断有没有未保存的修改 */
function signature(category: string, lines: readonly LineFields[]): string {
  return JSON.stringify([
    category.trim(),
    lines.map((line) => [
      line.id, line.sop_document_id, line.sop_number.trim(), line.file_name.trim(),
      line.section_name, line.source,
    ]),
  ])
}

function CatalogSourceTag({ row }: { row: CatalogRow }) {
  if (row.source === 'section') return <ToneTag tone="progress">{row.section_name || '板块带出'}</ToneTag>
  if (row.source === 'catalog') return <ToneTag tone="neutral">SOP 目录</ToneTag>
  return <ToneTag tone="neutral">手填</ToneTag>
}

export default function PositionCatalogDrawer({ target, open, canManage, onClose }: Props) {
  const { message, modal } = App.useApp()
  const [catalog, setCatalog] = useState<SopPositionCatalog | null>(null)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  // 屏上的明细：打开时跟服务端对齐，之后本地暂存、点保存才提交
  const [rows, setRows] = useState<CatalogRow[]>([])
  const [category, setCategory] = useState('')
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [keyword, setKeyword] = useState('')
  const [saving, setSaving] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [categoryOptions, setCategoryOptions] = useState<string[]>([])
  // 「从 SOP 目录添加」弹窗每打开一次换一个 key：搜索条件和勾选从头上
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerKey, setPickerKey] = useState(0)
  // 响应守卫用（review 2nd-5）：保存的序号与当前岗位，异步响应回来只认最新的
  const saveSeqRef = useRef(0)
  const targetRef = useRef(target)
  targetRef.current = target

  const queryKey = JSON.stringify([target?.id, refreshTick])
  const loading = open && loadedKey !== queryKey

  useEffect(() => {
    if (!open || !target) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopPositionCatalog(target.id)
        if (cancelled) return
        setCatalog(r.data)
        setRows(toRows(r.data.items))
        setCategory(initialCategory(r.data, target?.department))
        setSelectedKeys([])
        setKeyword('')
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [open, target, queryKey])

  // 关掉后清掉本地编辑态（动画走完再清）：下一次打开（哪怕是同一个岗位）重新取数，
  // 不拿上一次放弃的修改垫屏、失败时也能看到错误页而不是旧内容（review 18）
  const resetAfterClose = () => {
    setCatalog(null)
    setRows([])
    setCategory('')
    setSelectedKeys([])
    setKeyword('')
    setFailed(false)
    setLoadedKey(null)
  }

  // 培训类别默认自动生成为「岗位职责：部门名称」，仍可手改；联想拿别处用过的值
  useEffect(() => {
    if (!open || !canManage) return
    let cancelled = false
    ;(async () => {
      try {
        const options = await fetchSopCatalogTrainingCategories()
        if (!cancelled) setCategoryOptions(options)
      } catch {
        // 联想词拿不到就不给联想
      }
    })()
    return () => { cancelled = true }
  }, [open, canManage])

  // 换了一个岗位打开时，不拿上一个岗位的内容垫一下
  const shown = catalog && catalog.position.id === target?.id ? catalog : null
  const targetDepartment = target?.department
  const dirty = useMemo(
    () => shown !== null && signature(category, rows)
      // 没保存过时，自动生成的培训类别就是起点：一打开不算「有修改」；
      // 已保存的清单以保存值为基线（空类别存的就是空，别再跟默认值比出「有修改」）
      !== signature(
        shown.is_saved
          ? (shown.training_category ?? '')
          : (shown.training_category || defaultCategory(targetDepartment)),
        shown.items,
      ),
    [category, rows, shown, targetDepartment],
  )
  // 没保存过的清单（带出来的草稿）不改也能点保存：把自动生成的培训类别和明细存下来
  const canSave = canManage && shown !== null && (dirty || !shown.is_saved)

  // 行在整份清单里的位置：序号和上下移都按它算，搜索只影响看得见哪些行
  const fullIndex = useMemo(() => new Map(rows.map((row, index) => [row.key, index])), [rows])
  const filtering = keyword.trim() !== ''
  const visibleRows = useMemo(() => {
    const text = keyword.trim()
    if (!text) return rows
    return rows.filter((row) => row.sop_number.includes(text) || row.file_name.includes(text))
  }, [rows, keyword])

  const updateRow = (key: string, patch: Partial<CatalogRow>) =>
    setRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)))

  const removeRows = (keys: string[]) => {
    const drop = new Set(keys)
    setRows((prev) => prev.filter((row) => !drop.has(row.key)))
    setSelectedKeys((prev) => prev.filter((key) => !drop.has(key)))
  }

  const moveRow = (index: number, offset: -1 | 1) => setRows((prev) => {
    const to = index + offset
    if (to < 0 || to >= prev.length) return prev
    const next = [...prev]
    ;[next[index], next[to]] = [next[to], next[index]]
    return next
  })

  const addManualRow = () => {
    const row: CatalogRow = {
      key: newLocalKey(),
      id: null,
      sop_document_id: null,
      sop_number: '',
      file_name: '',
      section_name: null,
      source: 'manual',
    }
    setRows((prev) => [...prev, row])
  }

  const handlePicked = (documents: SopDocument[]) => {
    const additions: CatalogRow[] = documents.map((doc) => ({
      key: newLocalKey(),
      id: null,
      sop_document_id: doc.id,
      sop_number: doc.sop_number,
      file_name: doc.file_name,
      section_name: null,
      source: 'catalog',
    }))
    setRows((prev) => [...prev, ...additions])
    if (additions.length) message.success(`已加到清单末尾 ${additions.length} 行，保存后生效`)
  }

  // 有未保存的修改时关掉会丢：先问一句
  const handleClose = () => {
    if (!dirty) {
      onClose()
      return
    }
    modal.confirm({
      title: '有未保存的修改',
      content: '关掉后这次对清单明细和培训类别的修改会丢失。',
      okText: '放弃修改',
      okButtonProps: { danger: true },
      cancelText: '继续编辑',
      onOk: onClose,
    })
  }

  const handleReseed = () => {
    const position = target
    if (!position) return
    modal.confirm({
      title: '重新从板块带出？',
      content: '会用这个岗位当前所挂板块的文件并集替换清单里的全部明细，改过的内容会丢；培训类别不变。替换后要点「保存」才生效。',
      okText: '带出',
      cancelText: '取消',
      onOk: async () => {
        try {
          const r = await fetchSopPositionCatalogDraft(position.id)
          setRows(toRows(r.data.items))
          setSelectedKeys([])
          setKeyword('')
        } catch (err) {
          message.error(err instanceof Error ? err.message : '带出失败，请重试')
        }
      },
    })
  }

  const handleSave = async () => {
    if (!target) return
    const blankIndex = rows.findIndex((row) => !row.file_name.trim())
    if (blankIndex !== -1) {
      message.error(`第 ${blankIndex + 1} 行的文件名称不能为空`)
      return
    }
    // 本次保存的序号 + 保存时锁定的岗位（review 2nd-5）：响应回来时只认「屏上还是这个岗位、
    // 且这期间没有再保存过」的响应——handleSave 里的 target 是发起那次渲染的闭包，保存 A
    // 期间切到 B 时它恒等于 A，靠它比对是死代码，A 的响应照样覆盖 B 的屏
    const seq = saveSeqRef.current + 1
    saveSeqRef.current = seq
    const savedPositionId = target.id
    setSaving(true)
    try {
      const res = await saveSopPositionCatalog(savedPositionId, {
        training_category: category.trim() || null,
        items: rows.map((row, index) => ({
          id: row.id,
          sop_document_id: row.sop_document_id,
          sop_number: row.sop_number.trim(),
          file_name: row.file_name.trim(),
          section_name: row.section_name,
          source: row.source,
          sort_order: index,
        })),
        // 乐观版本（review 2nd-1）：打开时的版本原样带回（草稿传 'draft'），别人先保存过就是
        // 409，不能直接重试覆盖。保存只在清单加载出来后可点，shown 为 null 走不到这里
        base_version: shown && shown.is_saved ? shown.version : 'draft',
      })
      // 过期响应（保存期间换了岗位、又发起了新的保存）：丢弃，不覆盖屏上的内容
      if (seq !== saveSeqRef.current || targetRef.current?.id !== savedPositionId) return
      if (!res.ok) {
        // 409（他处已保存）：给「重新加载」入口，不能拿旧快照直接重试覆盖
        if (res.error.includes('重新加载')) {
          modal.confirm({
            title: '这份清单刚被别人保存过',
            content: '你打开之后别人先保存过这份清单。点「重新加载」拿最新的内容接着改——这次改的明细和培训类别会丢。',
            okText: '重新加载',
            cancelText: '先不管',
            onOk: () => setRefreshTick((n) => n + 1),
          })
          return
        }
        message.error(res.error)
        return
      }
      setCatalog(res.data)
      setRows(toRows(res.data.items))
      setCategory(res.data.training_category ?? '')
      setSelectedKeys([])
      message.success(res.message || '已保存')
    } catch (err) {
      // 请求本身没跑成（断网 / 重启 / 请求被拒）时不卡加载态
      message.error(err instanceof Error && err.message ? err.message : '保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  // 导出的是服务端上的清单：有未保存的修改时按钮先禁掉，免得导出的和屏上的对不上
  const handleExport = async () => {
    if (!target) return
    setExporting(true)
    try {
      const r = await exportSopPositionCatalog(target)
      downloadBlob(r.blob, r.filename)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导出失败，请重试')
    } finally {
      setExporting(false)
    }
  }

  const actionColumn: ColumnsType<CatalogRow> = [
    {
      title: '操作',
      key: 'actions',
      // 三个图标按钮要排得下一行：折行会把整行撑高（虚拟表格按首行高度排布）
      width: 150,
      render: (_, r) => {
        const index = fullIndex.get(r.key) ?? -1
        return (
          <div className={styles.rowActions}>
            <Tooltip title={filtering ? '清空搜索后可调整顺序' : ''}>
              <Button
                type="text"
                size="small"
                aria-label="上移"
                icon={<ArrowUpOutlined />}
                disabled={filtering || index <= 0}
                onClick={() => moveRow(index, -1)}
              />
            </Tooltip>
            <Tooltip title={filtering ? '清空搜索后可调整顺序' : ''}>
              <Button
                type="text"
                size="small"
                aria-label="下移"
                icon={<ArrowDownOutlined />}
                disabled={filtering || index >= rows.length - 1}
                onClick={() => moveRow(index, 1)}
              />
            </Tooltip>
            <Button
              type="text"
              size="small"
              danger
              aria-label="删除这一行"
              icon={<DeleteOutlined />}
              onClick={() => removeRows([r.key])}
            />
          </div>
        )
      },
    },
  ]

  const columns: ColumnsType<CatalogRow> = [
    {
      title: '序号',
      key: 'seq',
      width: 64,
      align: 'right',
      render: (_, r) => <span className={styles.cellNum}>{(fullIndex.get(r.key) ?? 0) + 1}</span>,
    },
    {
      title: '文件编号',
      key: 'number',
      width: 210,
      render: (_, r) => (canManage ? (
        <Input
          variant="borderless"
          aria-label="文件编号"
          maxLength={64}
          className={`${styles.cellMono} ${styles.catalogInput}`}
          placeholder="可空"
          value={r.sop_number}
          onChange={(e) => updateRow(r.key, { sop_number: e.target.value })}
        />
      ) : (
        <span className={styles.cellMono}>{r.sop_number || '—'}</span>
      )),
    },
    {
      title: '文件名称',
      key: 'name',
      render: (_, r) => (canManage ? (
        <Input
          variant="borderless"
          aria-label="文件名称"
          maxLength={256}
          className={styles.catalogInput}
          status={r.file_name.trim() ? undefined : 'error'}
          title={r.file_name}
          value={r.file_name}
          onChange={(e) => updateRow(r.key, { file_name: e.target.value })}
        />
      ) : (
        <span title={r.file_name}>{r.file_name}</span>
      )),
    },
    { title: '来源', key: 'source', width: 150, render: (_, r) => <CatalogSourceTag row={r} /> },
    ...(canManage ? actionColumn : []),
  ]

  // 有改动优先说改动：没保存过的草稿一旦动了，也得让人看出「和带出来的不一样了」
  const stateLabel = !shown
    ? ''
    : dirty
      ? '有未保存的修改'
      : shown.is_saved
        ? '已保存'
        : '未保存 · 按板块并集带出的草稿'

  let body
  if (!shown) {
    body = failed ? (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="岗位目录清单没有加载出来。">
        <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
      </Empty>
    ) : (
      <Skeleton active paragraph={{ rows: 8 }} />
    )
  } else {
    const tools = canManage && (
      <div className={styles.cellLine}>
        <Button icon={<PlusOutlined />} onClick={addManualRow}>添加一行</Button>
        <Button icon={<SearchOutlined />} onClick={() => { setPickerKey((k) => k + 1); setPickerOpen(true) }}>
          从 SOP 目录添加
        </Button>
        <Button icon={<ReloadOutlined />} onClick={handleReseed}>重新从板块带出</Button>
        <Button
          danger
          disabled={selectedKeys.length === 0}
          icon={<DeleteOutlined />}
          onClick={() => removeRows(selectedKeys)}
        >
          删除选中{selectedKeys.length > 0 ? `（${selectedKeys.length}）` : ''}
        </Button>
      </div>
    )
    body = (
      <>
        <section className={styles.group} data-sop-catalog="">
          <header className={styles.groupHead}>
            <span className={styles.groupTitle}>岗位目录清单</span>
            <span className={styles.groupMeta} data-catalog-state="">{stateLabel}</span>
          </header>
          <div className={styles.catalogHead}>
            <div className={styles.cellLine}>
              <span className={styles.fieldLabel}>部门</span>
              <span className={styles.cellMain}>{target?.department}</span>
              <span className={styles.fieldLabel}>岗位</span>
              <span className={styles.cellMain}>{target?.name}</span>
            </div>
            <div className={styles.cellLine}>
              <label className={styles.fieldLabel} htmlFor="sop-catalog-category">培训类别</label>
              <AutoComplete<string>
                id="sop-catalog-category"
                value={category}
                onChange={(value) => setCategory(typeof value === 'string' ? value : '')}
                options={categoryOptions.map((value) => ({ value }))}
                placeholder="手填，导出时写在表头（如：岗位培训）"
                maxLength={128}
                allowClear
                disabled={!canManage}
                popupMatchSelectWidth={false}
                style={{ width: 340 }}
              />
            </div>
            <p className={styles.hint}>
              第一次打开按这个岗位所挂板块的文件并集带出。保存后清单归岗位自己：板块里的文件再变，
              清单不会自动跟着变，想更新点「重新从板块带出」。清单只用来导出目录清单，不影响
              「新员工入职培训」带出的培训内容。
            </p>
          </div>
        </section>

        <div className={styles.toolbar}>
          {tools}
          <Input
            allowClear
            aria-label="搜索清单"
            placeholder="搜索编号 / 名称"
            prefix={<SearchOutlined />}
            style={{ width: 220 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
          <span className={styles.groupMeta} data-catalog-count="">
            共 {rows.length} 行{filtering ? `，搜到 ${visibleRows.length} 行` : ''}
          </span>
        </div>

        <div className={styles.table}>
          <Table<CatalogRow>
            rowKey="key"
            size="small"
            virtual
            tableLayout="fixed"
            scroll={{ x: TABLE_WIDTH, y: listHeight() }}
            columns={columns}
            dataSource={visibleRows}
            pagination={false}
            rowSelection={canManage ? {
              selectedRowKeys: selectedKeys,
              onChange: (keys) => setSelectedKeys(keys.map(String)),
              columnWidth: 48,
            } : undefined}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={filtering ? '没有搜到匹配的行。' : '清单是空的：可以添加一行、从 SOP 目录挑文件，或重新从板块带出。'}
                />
              ),
            }}
          />
        </div>

        <CatalogDocumentPickerModal
          key={pickerKey}
          open={pickerOpen}
          existingDocumentIds={rows.map((row) => row.sop_document_id).filter((id): id is string => Boolean(id))}
          onClose={() => setPickerOpen(false)}
          onConfirm={handlePicked}
        />
      </>
    )
  }

  const title = (
    <div className={styles.drawerHead}>
      <span className={styles.drawerTitle} data-drawer-name="">
        {target?.name}
      </span>
      <span className={styles.drawerMeta} data-drawer-meta="">
        {target?.department} · 岗位目录清单{shown && ` · ${rows.length} 行`}
        {/* 已有内容在屏上、后台正在重拉时，转个圈说明一下 */}
        {shown && loading && <Spin size="small" className="ml-2" />}
      </span>
    </div>
  )

  return (
    <Drawer
      open={open}
      onClose={handleClose}
      afterOpenChange={(visible) => { if (!visible) resetAfterClose() }}
      size="min(1080px, 96vw)"
      destroyOnHidden
      title={title}
      footer={shown && (
        <div className={styles.catalogFooter}>
          <span className={styles.cellMuted} data-catalog-footer-state="">
            {dirty
              ? '有未保存的修改'
              : shown.is_saved
                ? '已保存'
                : '还没保存过：现在显示的是按板块并集带出的草稿，导出用的也是它'}
          </span>
          <div className={styles.cellLine}>
            {canManage && (
              <Button
                type="primary"
                icon={<SaveOutlined />}
                loading={saving}
                disabled={!canSave}
                onClick={() => { void handleSave() }}
              >
                保存
              </Button>
            )}
            <Tooltip title={dirty ? '有未保存的修改，先保存再导出' : ''}>
              <Button
                icon={<DownloadOutlined />}
                loading={exporting}
                disabled={dirty || rows.length === 0}
                onClick={() => { void handleExport() }}
              >
                导出 Word
              </Button>
            </Tooltip>
            <Button onClick={handleClose}>关闭</Button>
          </div>
        </div>
      )}
    >
      {body}
    </Drawer>
  )
}
