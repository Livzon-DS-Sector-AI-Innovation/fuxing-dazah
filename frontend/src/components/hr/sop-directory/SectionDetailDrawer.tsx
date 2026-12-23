'use client'

// 板块文件抽屉：一个板块下要培训的文件，按适用对象分组显示。
// 「添加文件」从 SOP 目录里挑（只能引用）；「移除」只解除这个板块与文件的关联。

import { useEffect, useState, type ReactNode } from 'react'
import { App, Button, Drawer, Empty, Popconfirm, Skeleton, Spin, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { EditOutlined, PlusOutlined } from '@ant-design/icons'
import { removeSopSectionItem } from '@/actions/hr'
import { fetchSopSectionDetail } from '@/lib/api/hr/sopDirectory'
import type {
  SopSection,
  SopSectionDetail,
  SopSectionItem,
} from '@/types/hr/sopDirectory'
import AddItemsModal from './AddItemsModal'
import { DocumentNameCell, FileTypeTag, ItemSourceTag } from './SopCells'
import { formatDate } from './helpers'
import styles from './sopDirectory.module.css'

export interface SectionTarget {
  id: string
  name: string
  department: string
}

interface Props {
  /** 最后一次打开的板块；关闭后不清空（关闭动画期间还要显示） */
  target: SectionTarget | null
  open: boolean
  canManage: boolean
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
  onClose: () => void
  /** 抽屉里发生了写操作 */
  onChanged: () => void
  onRename: (section: SopSection) => void
}

/** 组内表格的总宽：抽屉 1080px 减去左右内边距后还绰绰有余；窗口更窄时表格自己横向滚动 */
const TABLE_WIDTH = 880

const fileColumns: ColumnsType<SopSectionItem> = [
  {
    title: '文件编号',
    key: 'number',
    width: 170,
    // 编号不显示版本段
    render: (_, r) => <span className={styles.cellMono}>{r.sop_number}</span>,
  },
  {
    title: '文件名称',
    key: 'name',
    render: (_, r) => <DocumentNameCell name={r.file_name} nameEn={r.file_name_en} />,
  },
  { title: '类型', key: 'type', width: 108, render: (_, r) => <FileTypeTag type={r.file_type} /> },
  {
    title: '生效日期',
    key: 'date',
    width: 118,
    render: (_, r) => <span className={styles.cellNum}>{formatDate(r.effective_date)}</span>,
  },
  // 手工添加的文件可以并入上传带入的组，所以来源要逐份标
  { title: '来源', key: 'source', width: 104, render: (_, r) => <ItemSourceTag source={r.source} /> },
]

export default function SectionDetailDrawer({
  target, open, canManage, refreshSeq, onClose, onChanged, onRename,
}: Props) {
  const { message } = App.useApp()
  const [detail, setDetail] = useState<SopSectionDetail | null>(null)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  const [removingIds, setRemovingIds] = useState<string[]>([])
  // 「添加文件」弹窗每打开一次换一个 key：搜索条件和勾选从头上
  const [addOpen, setAddOpen] = useState(false)
  const [addKey, setAddKey] = useState(0)

  const queryKey = JSON.stringify([target?.id, refreshSeq, refreshTick])
  const loading = open && loadedKey !== queryKey

  useEffect(() => {
    if (!open || !target) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopSectionDetail(target.id)
        if (cancelled) return
        setDetail(r.data)
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [open, target, queryKey])

  // 换了一个板块打开时，不拿上一个板块的内容垫一下
  const shown = detail && detail.section.id === target?.id ? detail : null
  const section = shown?.section ?? null
  const itemTotal = shown ? shown.groups.reduce((sum, group) => sum + group.items.length, 0) : null
  // 2026-12-23 起培训管理员看得到全部部门的板块，写操作仍限授权部门：
  // 抽屉里的「改名 / 添加文件 / 移除」按详情下发的 can_manage 收口（undefined 兼容旧响应）
  const writable = canManage && (section?.can_manage ?? true)

  const openAdd = () => {
    setAddKey((k) => k + 1)
    setAddOpen(true)
  }

  const handleRemove = async (item: SopSectionItem) => {
    if (!target) return
    setRemovingIds((ids) => [...ids, item.id])
    const res = await removeSopSectionItem(target.id, item.id)
    setRemovingIds((ids) => ids.filter((id) => id !== item.id))
    if (!res.ok) {
      message.error(res.error)
      return
    }
    message.success(`已从板块移除「${item.file_name}」`)
    onChanged()
  }

  const actionColumn: ColumnsType<SopSectionItem> = [
    {
      title: '操作',
      key: 'actions',
      width: 76,
      render: (_, r) => (
        <Popconfirm
          title="从这个板块移除？"
          description="只解除这个板块与文件的关联，SOP 目录和别的板块不受影响；之后可以再添加回来。"
          okText="移除"
          cancelText="取消"
          onConfirm={() => { void handleRemove(r) }}
        >
          <Button
            type="text"
            size="small"
            danger
            loading={removingIds.includes(r.id)}
          >
            移除
          </Button>
        </Popconfirm>
      ),
    },
  ]
  const columns = writable ? [...fileColumns, ...actionColumn] : fileColumns

  let body: ReactNode
  if (!shown) {
    body = failed ? (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="板块文件没有加载出来。">
        <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
      </Empty>
    ) : (
      <Skeleton active paragraph={{ rows: 8 }} />
    )
  } else if (shown.groups.length === 0) {
    body = (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="这个板块下还没有文件。"
      >
        {writable && (
          <Button type="primary" icon={<PlusOutlined />} onClick={openAdd}>
            添加文件
          </Button>
        )}
      </Empty>
    )
  } else {
    body = shown.groups.map((group) => (
      <section
        key={`${group.label}|${group.subject ?? ''}|${group.variant ?? ''}`}
        className={styles.group}
        data-sop-group={group.label}
      >
        <header className={styles.groupHead}>
          <span className={styles.groupTitle} title={group.label}>{group.label}</span>
          <ItemSourceTag source={group.source} />
          <span className={styles.groupMeta}>{group.items.length} 份文件</span>
        </header>
        <Table<SopSectionItem>
          rowKey="id"
          size="small"
          columns={columns}
          dataSource={group.items}
          pagination={false}
          // 列宽定死：文件名称列吃掉剩余宽度，英文名过长时省略，不把「操作」列顶出抽屉
          tableLayout="fixed"
          scroll={{ x: TABLE_WIDTH }}
        />
      </section>
    ))
  }

  const title = (
    <div className={styles.drawerHead}>
      <span className={styles.drawerTitle} data-drawer-name="">
        {section?.name ?? target?.name}
      </span>
      <span className={styles.drawerMeta} data-drawer-meta="">
        {target?.department}
        {itemTotal !== null && ` · ${shown?.groups.length ?? 0} 个适用对象 · ${itemTotal} 份文件`}
        {/* 已有内容在屏上、后台正在重拉时，转个圈说明一下 */}
        {shown && loading && <Spin size="small" className="ml-2" />}
      </span>
    </div>
  )

  return (
    <>
      <Drawer
        open={open}
        onClose={onClose}
        size="min(1080px, 96vw)"
        destroyOnHidden
        title={title}
        extra={writable && section ? (
          <div className={styles.cellLine}>
            <Button icon={<EditOutlined />} onClick={() => section && onRename(section)}>
              改名
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openAdd}>
              添加文件
            </Button>
          </div>
        ) : undefined}
      >
        {body}
        {shown && shown.groups.length > 0 && (
          <p className={styles.note}>
            上传带入的文件以 QA 下发的目录为准：重新上传同一份目录时，旧版有、新版没有的文件会按过时处理。
            手工添加的文件不属于任何一份目录，重新上传不会动它们。
          </p>
        )}
      </Drawer>

      <AddItemsModal
        key={addKey}
        open={addOpen}
        section={shown}
        onClose={() => setAddOpen(false)}
        onAdded={() => { setAddOpen(false); onChanged() }}
      />
    </>
  )
}
