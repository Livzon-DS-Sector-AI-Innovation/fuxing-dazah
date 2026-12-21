'use client'

// 岗位详情抽屉：上半是「挂载的板块」勾选（培训管理员可改，文件清单 = 所挂板块文件的并集），
// 下半是文件清单预览（按板块 → 适用对象分组，只读；要调整文件去「文件板块」页签）。

import { useEffect, useState, type ReactNode } from 'react'
import { App, Button, Checkbox, Drawer, Empty, Skeleton, Spin, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { EditOutlined, FileTextOutlined, SaveOutlined } from '@ant-design/icons'
import { setSopPositionSections } from '@/actions/hr'
import { fetchSopPositionDetail, fetchSopSections } from '@/lib/api/hr/sopDirectory'
import type {
  SopPosition,
  SopPositionDetail,
  SopSectionItem,
} from '@/types/hr/sopDirectory'
import { DocumentNameCell, FileTypeTag, ItemSourceTag } from './SopCells'
import { formatDate } from './helpers'
import styles from './sopDirectory.module.css'

export interface PositionTarget {
  id: string
  name: string
  department: string
}

interface Props {
  /** 最后一次打开的岗位；关闭后不清空（关闭动画期间还要显示） */
  target: PositionTarget | null
  open: boolean
  canManage: boolean
  /** 页面里发生过写操作后的计数：变了就重拉 */
  refreshSeq: number
  onClose: () => void
  /** 抽屉里发生了写操作 */
  onChanged: () => void
  onRename: (position: SopPosition) => void
  /** 打开这个岗位的目录清单（另一份可自由编辑、按模板导出的清单） */
  onOpenCatalog?: (position: PositionTarget) => void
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
  { title: '来源', key: 'source', width: 104, render: (_, r) => <ItemSourceTag source={r.source} /> },
]

export default function PositionDetailDrawer({
  target, open, canManage, refreshSeq, onClose, onChanged, onRename, onOpenCatalog,
}: Props) {
  const { message } = App.useApp()
  const [detail, setDetail] = useState<SopPositionDetail | null>(null)
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)
  // 可勾选的板块（勾选项）：全部部门（2026-12-18 起可跨部门挂载，不再只列本部门）
  const [deptSections, setDeptSections] = useState<{ id: string; name: string; department: string; file_count: number }[]>([])
  const [sectionsLoaded, setSectionsLoaded] = useState(false)
  const [sectionsFailed, setSectionsFailed] = useState(false)
  // 勾选的板块 ID：打开时跟详情对齐，之后本地暂存、点保存才提交
  const [checkedIds, setCheckedIds] = useState<string[]>([])
  const [savingSections, setSavingSections] = useState(false)

  const queryKey = JSON.stringify([target?.id, refreshSeq, refreshTick])
  const loading = open && loadedKey !== queryKey

  useEffect(() => {
    if (!open || !target) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopPositionDetail(target.id)
        if (cancelled) return
        setDetail(r.data)
        setCheckedIds(r.data.sections.map((s) => s.id))
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [open, target, queryKey])

  // 可勾选的板块 = 全部板块（2026-12-18 起岗位可挂任意部门的板块，不再限本部门）
  useEffect(() => {
    if (!open || !target) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchSopSections({})
        if (cancelled) return
        setDeptSections((r.data || []).map((s) => ({
          id: s.id, name: s.name, department: s.department, file_count: s.item_count,
        })))
        setSectionsLoaded(true)
        setSectionsFailed(false)
      } catch {
        if (!cancelled) setSectionsFailed(true)
      }
    })()
    return () => { cancelled = true }
    // review 2nd-6：依赖带上 refreshTick——「重新加载」按钮改的是它，之前这里不依赖它，
    // 板块列表永远不重拉，加载失败后只能关掉抽屉重开
  }, [open, target, refreshTick])

  // 换了一个岗位打开时，不拿上一个岗位的内容垫一下
  const shown = detail && detail.position.id === target?.id ? detail : null
  const position = shown?.position ?? null
  const itemTotal = shown ? shown.groups.reduce((sum, group) => sum + group.items.length, 0) : null

  // 勾选相对已保存的顺序有增删才允许保存；排序不在抽屉里调（按勾选先后）
  const initial = shown?.sections.map((s) => s.id) ?? []
  const dirty =
    shown !== null &&
    (checkedIds.length !== initial.length || checkedIds.some((id) => !initial.includes(id)))

  const handleSaveSections = async () => {
    if (!target) return
    setSavingSections(true)
    try {
      const res = await setSopPositionSections(target.id, checkedIds)
      if (!res.ok) {
        message.error(res.error)
        return
      }
      message.success(res.message || '已保存')
      setDetail(res.data)
      setCheckedIds(res.data.sections.map((s) => s.id))
      onChanged()
    } catch (err) {
      // review 2nd-7：请求本身没跑成时不卡加载态
      message.error(err instanceof Error ? err.message : '请求失败，请重试')
    } finally {
      setSavingSections(false)
    }
  }

  let body: ReactNode
  if (!shown) {
    body = failed ? (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="岗位文件没有加载出来。">
        <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
      </Empty>
    ) : (
      <Skeleton active paragraph={{ rows: 8 }} />
    )
  } else {
    const sectionsBlock = (
      <section className={styles.group} data-sop-position-sections="">
        <header className={styles.groupHead}>
          <span className={styles.groupTitle}>挂载的板块</span>
          <span className={styles.groupMeta}>
            {shown.sections.length} 个板块 · 文件清单 {shown.position.file_count} 份（板块并集，同一份文件只算一次）
          </span>
        </header>
        <div className={styles.groupBody}>
          {canManage && (
            <p className={styles.hint}>
              勾选文件板块（可跨部门），岗位的培训文件清单就是这些板块文件的并集；板块里的文件变了，清单跟着变。
            </p>
          )}
          {!sectionsLoaded && !sectionsFailed && <Skeleton active paragraph={{ rows: 2 }} />}
          {sectionsFailed && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="板块列表没有加载出来。">
              <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
            </Empty>
          )}
          {sectionsLoaded && deptSections.length === 0 && (
            <p className={styles.hint}>还没有文件板块：先到「文件板块」页签上传目录文件或新增板块。</p>
          )}
        </div>
        {sectionsLoaded && deptSections.length > 0 && (
          <>
            {/* 一块磁贴一个板块：整块可点，勾上的换主色描边 + 浅紫底；跨部门的板块带上部门名 */}
            <div className={styles.sectionGrid} data-sop-section-checkboxes="">
              {deptSections.map((s) => {
                const checked = checkedIds.includes(s.id)
                return (
                  <div
                    key={s.id}
                    className={`${styles.sectionTile} ${checked ? styles.sectionTileChecked : ''}`}
                  >
                    <Checkbox
                      checked={checked}
                      disabled={!canManage}
                      onChange={(e) => {
                        setCheckedIds((ids) =>
                          e.target.checked ? [...ids, s.id] : ids.filter((id) => id !== s.id),
                        )
                      }}
                    >
                      <span className={styles.tileName} title={s.name}>
                        {s.name}
                        {s.department !== target?.department && (
                          <span className={styles.cellMuted}>（{s.department}）</span>
                        )}
                      </span>
                      <span className={styles.tileCount}>（{s.file_count} 份文件）</span>
                    </Checkbox>
                  </div>
                )
              })}
            </div>
            {canManage && (
              <div className="px-4 pb-4">
                <Tooltip title={dirty ? '' : '勾选没有变化'}>
                  <Button
                    type="primary"
                    icon={<SaveOutlined />}
                    disabled={!dirty}
                    loading={savingSections}
                    onClick={() => { void handleSaveSections() }}
                  >
                    保存板块勾选
                  </Button>
                </Tooltip>
              </div>
            )}
          </>
        )}
      </section>
    )
    const filesBlock = shown.groups.length === 0 ? (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="还没有文件：勾选上面的板块，清单就是板块文件的并集。"
      />
    ) : (
      shown.groups.map((group) => (
        <section
          key={`${group.section_id}|${group.label}|${group.subject ?? ''}|${group.variant ?? ''}`}
          className={styles.group}
          data-sop-group={group.label}
        >
          <header className={styles.groupHead}>
            <span className={styles.groupTitle} title={`${group.section_name}${group.subject ? ` · ${group.label}` : ''}`}>
              {group.section_name}
              {group.subject && (
                <span className={styles.cellMuted}> · {group.label}</span>
              )}
            </span>
            <ItemSourceTag source={group.source} />
            <span className={styles.groupMeta}>{group.items.length} 份文件</span>
          </header>
          <Table<SopSectionItem>
            rowKey="id"
            size="small"
            columns={fileColumns}
            dataSource={group.items}
            pagination={false}
            // 列宽定死：文件名称列吃掉剩余宽度，英文名过长时省略，不把内容顶出抽屉
            tableLayout="fixed"
            scroll={{ x: TABLE_WIDTH }}
          />
        </section>
      ))
    )
    body = (
      <>
        {sectionsBlock}
        {filesBlock}
        {shown.groups.length > 0 && (
          <p className={styles.note}>
            文件清单由挂载的板块决定：同一份文件挂在多个板块里时只出现一次。要在板块里增删文件，
            到「文件板块」页签操作；上传目录文件时板块里的文件会跟着 QA 的目录更新。
          </p>
        )}
      </>
    )
  }

  const title = (
    <div className={styles.drawerHead}>
      <span className={styles.drawerTitle} data-drawer-name="">
        {position?.name ?? target?.name}
      </span>
      <span className={styles.drawerMeta} data-drawer-meta="">
        {target?.department}
        {itemTotal !== null && ` · ${shown?.sections.length ?? 0} 个板块 · ${itemTotal} 份文件`}
        {/* 已有内容在屏上、后台正在重拉时，转个圈说明一下 */}
        {shown && loading && <Spin size="small" className="ml-2" />}
      </span>
    </div>
  )

  return (
    <Drawer
      open={open}
      onClose={onClose}
      size="min(1080px, 96vw)"
      destroyOnHidden
      title={title}
      extra={position ? (
        <div className={styles.cellLine}>
          {onOpenCatalog && (
            <Button icon={<FileTextOutlined />} onClick={() => onOpenCatalog(position)}>
              目录清单
            </Button>
          )}
          {canManage && (
            <Button icon={<EditOutlined />} onClick={() => onRename(position)}>
              改名
            </Button>
          )}
        </div>
      ) : undefined}
    >
      {body}
    </Drawer>
  )
}
