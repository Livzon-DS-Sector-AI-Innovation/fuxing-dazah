'use client'

import { Badge, Card, Empty, Input, theme } from 'antd'

interface StandardsProductListProps {
  /** 过滤后的产品名称列表 */
  products: string[]
  /** 未过滤的产品总数 */
  total: number
  countOf: (product: string) => number
  active?: string
  search: string
  onSearchChange: (v: string) => void
  /** 回车 / 点搜索按钮 */
  onSearch: (v: string) => void
  onSelect: (product: string) => void
}

/** 产品标准第一栏：产品名称（去重），带搜索框。 */
export function StandardsProductList({ products, total, countOf, active, search, onSearchChange, onSearch, onSelect }: StandardsProductListProps) {
  const { token } = theme.useToken()
  return (
    <Card size="small" title={`产品名称（${products.length}）`}>
      <Input.Search
        placeholder="搜产品/代码/文件编号（回车直达）"
        allowClear
        value={search}
        onChange={(e) => onSearchChange(e.target.value)}
        onSearch={onSearch}
        style={{ marginBottom: 8 }}
      />
      {total === 0 ? (
        <Empty description="暂无标准文档，请导入" />
      ) : (
        <div style={{ maxHeight: 520, overflowY: 'auto' }}>
          {products.map((p) => (
            <div
              key={p}
              onClick={() => onSelect(p)}
              style={{
                cursor: 'pointer', padding: '6px 12px', display: 'flex',
                justifyContent: 'space-between', alignItems: 'center',
                borderRadius: 4, marginBottom: 2,
                background: p === active ? token.colorPrimaryBg : undefined,
              }}
            >
              <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{p}</span>
              <Badge count={countOf(p)} showZero color={token.colorPrimary} />
            </div>
          ))}
          {products.length === 0 && <Empty description="无匹配产品" />}
        </div>
      )}
    </Card>
  )
}
