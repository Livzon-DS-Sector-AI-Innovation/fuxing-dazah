'use client'

import { Badge, Card, Empty, theme } from 'antd'

interface StandardsCodeListProps {
  productName?: string
  /** 该产品下的产品代码（去重） */
  codes: string[]
  countOf: (code: string) => number
  active?: string
  onSelect: (code: string) => void
}

/** 产品标准第二栏：选中产品下的产品代码。 */
export function StandardsCodeList({ productName, codes, countOf, active, onSelect }: StandardsCodeListProps) {
  const { token } = theme.useToken()
  return (
    <Card size="small" title={productName ? `产品代码（${codes.length}）` : '产品代码'}>
      {!productName ? (
        <Empty description="先在左侧选择产品名称" />
      ) : (
        <div style={{ maxHeight: 520, overflowY: 'auto' }}>
          {codes.map((c) => (
            <div
              key={c}
              onClick={() => onSelect(c)}
              style={{
                cursor: 'pointer', padding: '6px 12px', display: 'flex',
                justifyContent: 'space-between', alignItems: 'center',
                borderRadius: 4, marginBottom: 2,
                background: c === active ? token.colorPrimaryBg : undefined,
              }}
            >
              <span style={{ flex: 1 }}>{c}</span>
              <Badge count={countOf(c)} showZero color={token.colorPrimary} />
            </div>
          ))}
        </div>
      )}
    </Card>
  )
}
