'use client'

import { useEffect, useRef, useState } from 'react'
import { Button, Input, Select, Skeleton, Tooltip } from 'antd'
import { PlusOutlined, SearchOutlined, SettingOutlined } from '@ant-design/icons'
import type { CoaProduct, CoaStandard, CoaTemplateStatus } from '@/types/qa'
import styles from './CoaStandardIndex.module.css'

/** 目录里一行标准的状态：文字与 TemplateStatusTag 同口径，读屏不能只靠色点。 */
export type CoaStandardTone = 'ready' | 'attention' | 'idle'

export interface CoaStandardStatusMeta {
  label: string
  tone: CoaStandardTone
}

const TEMPLATE_STATUS_LABEL: Record<CoaTemplateStatus, string> = {
  none: '未上传模板',
  unbound: '模板待标注',
  bound: '可生成 COA',
  stale: '需重新核对',
}

/**
 * 目录条目和详情页状态胶囊共用的一份判定。
 * 停用的标准只说「已停用」：模板标没标注是启用中的模板才关心的事。
 * 「已绑定但结论位未标注」不算可生成——有超限数据的批次会被拦，标出来让人先补齐。
 */
export function getCoaStandardStatus(
  standard: Pick<CoaStandard, 'template_status' | 'conclusion_bound' | 'is_active'>
): CoaStandardStatusMeta {
  if (!standard.is_active) return { label: '已停用', tone: 'idle' }
  const status = standard.template_status ?? 'none'
  if (status === 'bound' && standard.conclusion_bound === false) {
    return { label: '结论位未标注', tone: 'attention' }
  }
  return {
    label: TEMPLATE_STATUS_LABEL[status],
    tone: status === 'bound' ? 'ready' : status === 'none' ? 'idle' : 'attention',
  }
}

/**
 * 客户标准目录：产品切换 + 该产品全部标准的索引。
 *
 * 和详情并排而不是塞进顶部两个下拉——标准名普遍很长，下拉里选起来只能看到开头；
 * 一列目录能同时露出编号、名称和模板就绪状态，选标准时不必先打开再记住。
 */
export function CoaStandardIndex({
  products,
  activeProduct,
  standards,
  standardsLoading,
  activeStandardId,
  canManage,
  onProductChange,
  onStandardChange,
  onManageProducts,
  onCreateStandard,
}: {
  products: CoaProduct[]
  activeProduct: CoaProduct
  standards: CoaStandard[]
  standardsLoading: boolean
  activeStandardId: string | null
  canManage: boolean
  onProductChange: (id: string) => void
  onStandardChange: (id: string) => void
  onManageProducts: () => void
  onCreateStandard: () => void
  }) {
  const listRef = useRef<HTMLElement>(null)
  const didInitialScroll = useRef(false)
  const [query, setQuery] = useState('')

  // 标准多起来（例如上百套）靠滚动找不现实：按编号、名称、客户、药典、版本、执行标准做多词筛选。
  const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const visibleStandards = tokens.length
    ? standards.filter((standard) => {
        const haystack = [
          standard.code,
          standard.name,
          standard.customer ?? '',
          standard.market ?? '',
          standard.version ?? '',
          standard.execution_standard ?? '',
        ]
          .join(' ')
          .toLowerCase()
        return tokens.every((token) => haystack.includes(token))
      })
    : standards
  const handleQueryChange = (value: string) => {
    setQuery(value)
    if (listRef.current) {
      listRef.current.scrollTop = 0
      listRef.current.scrollLeft = 0
    }
  }

  // 直链打开靠后的标准时，把当前项滚进视口：目录本身可能比窗口还高，
  // 只滚 list 容器不够，交给浏览器找最近的滚动祖先（block: nearest 不会大幅跳页）。
  // 只在首次落位居中；之后人为点选由页面滚回顶部，不再把页面拉回选中项。
  useEffect(() => {
    if (didInitialScroll.current) return
    const active = listRef.current?.querySelector<HTMLElement>('[aria-current="true"]')
    if (!active) return
    didInitialScroll.current = true
    active.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [activeStandardId, standards])

  return (
    <aside className={styles.index} aria-label="产品与客户标准">
      <div className={styles.productPanel}>
        <div className={styles.productTop}>
          <span className={styles.productLabel}>当前产品</span>
          {canManage && (
            <Tooltip title="产品管理">
              <Button
                type="text"
                size="small"
                className={styles.gear}
                icon={<SettingOutlined />}
                aria-label="产品管理"
                onClick={onManageProducts}
              />
            </Tooltip>
          )}
        </div>
        <Select
          id="coa-standard-product"
          variant="borderless"
          className={styles.productSelect}
          aria-label="当前产品"
          value={activeProduct.id}
          showSearch={{ optionFilterProp: 'label' }}
          popupMatchSelectWidth={360}
          options={products.map((product) => ({
            value: product.id,
            label: `${product.code} ${product.name}`,
          }))}
          onChange={(id) => {
            setQuery('')
            onProductChange(id)
          }}
        />
      </div>

      <div className={styles.listHead}>
        <div className={styles.listHeading}>
          <span className={styles.listTitle}>客户标准</span>
          <span className={styles.listCount}>
            {standardsLoading
              ? '…'
              : tokens.length
                ? `${visibleStandards.length} / ${standards.length} 套`
                : `${standards.length} 套`}
          </span>
        </div>
        {canManage && (
          <Button
            type="text"
            size="small"
            className={styles.newButton}
            icon={<PlusOutlined />}
            onClick={onCreateStandard}
          >
            新建标准
          </Button>
        )}
      </div>

      {!standardsLoading && standards.length > 0 && (
        <div className={styles.filter}>
          <Input
            allowClear
            size="small"
            prefix={<SearchOutlined />}
            aria-label="筛选客户标准"
            placeholder={`在 ${standards.length} 套标准中筛选`}
            value={query}
            onChange={(event) => handleQueryChange(event.target.value)}
          />
        </div>
      )}

      {standardsLoading ? (
        <div className={styles.indexSkeleton} aria-busy="true">
          <Skeleton active title={false} paragraph={{ rows: 4 }} />
        </div>
      ) : standards.length === 0 ? (
        <p className={styles.indexEmpty}>这个产品还没有客户标准。</p>
      ) : (
        <nav ref={listRef} className={styles.listWrap} aria-label="客户标准目录">
          {visibleStandards.length === 0 ? (
            <div className={styles.filterEmpty}>
              <p>没有匹配的标准。</p>
              <Button type="link" size="small" onClick={() => handleQueryChange('')}>
                清除筛选
              </Button>
            </div>
          ) : (
            <ul className={styles.list}>
              {visibleStandards.map((standard) => {
                const status = getCoaStandardStatus(standard)
                const active = standard.id === activeStandardId
                const reports = standard.report_count ?? 0
                const summary = `${standard.code} ${standard.name}，${status.label}${reports > 0 ? `，已登记 COA ${reports} 份` : ''}`
                return (
                  <li key={standard.id}>
                    <button
                      type="button"
                      className={`${styles.item}${active ? ` ${styles.itemActive}` : ''}`}
                      aria-current={active ? 'true' : undefined}
                      aria-label={summary}
                      title={summary}
                      onClick={() => onStandardChange(standard.id)}
                    >
                      <span className={styles.itemCode} aria-hidden>
                        {standard.code}
                      </span>
                      <span className={styles.itemName} aria-hidden>
                        {standard.name}
                      </span>
                      <span className={styles.itemMeta} aria-hidden>
                        <span className={`${styles.dot} ${styles[status.tone]}`} />
                        <span>{status.label}</span>
                        {reports > 0 && <span className={styles.itemReports}>{reports} 份</span>}
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </nav>
      )}
    </aside>
  )
}
