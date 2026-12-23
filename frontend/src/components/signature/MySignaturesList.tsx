'use client'

// 「我发起的签字」公共列表：当前登录用户在各个业务里发起的签字，标明是哪个业务发起的。
// 点开一行（整行就是 details/summary）看签署详情；待签署的记录可以在详情里撤销。
// 待签署的记录在查询时由后端向签字服务刷新（签字服务没有回调，后端另有每小时一轮的
// 定时刷新），这里不轮询；要最新状态点「刷新」。

import { useState, type ReactNode } from 'react'
import { Alert, Button, Empty, Pagination, Skeleton } from 'antd'
import { useQuery } from '@tanstack/react-query'
import dayjs from 'dayjs'
import { ReloadOutlined, RightOutlined } from '@ant-design/icons'
import { fetchMySignatures, signatureKeys } from '@/lib/api/signature'
import type { BusinessSignature } from '@/types/signature'
import { SignatureBusinessTag, SignatureStatusPill } from './SignatureCells'
import { SignatureDetail } from './SignatureDetail'
import styles from './signature.module.css'

const fmt = (iso?: string | null): string => (iso ? dayjs(iso).format('YYYY-MM-DD HH:mm') : '—')

/** 一条记录：整行可点展开（原生 details/summary），展开后是签署详情 */
function SignatureRow({ row }: { row: BusinessSignature }) {
  const timeLabel = row.status === 'signed' ? '签署' : '有效期至'
  const time = row.status === 'signed' ? fmt(row.signed_at) : fmt(row.expires_at)

  return (
    <details className={styles.record}>
      <summary className={styles.recordSummary}>
        <span className={styles.chevron} aria-hidden="true">
          <RightOutlined />
        </span>
        <span className={styles.recordMain}>
          <span className={styles.recordHead}>
            <span className={styles.recordTitle}>{row.title}</span>
            <span className={styles.recordStatus}>
              <SignatureStatusPill status={row.status} />
            </span>
          </span>
          <span className={styles.recordMeta}>
            <SignatureBusinessTag label={row.business_label} />
            <span className={styles.metaItem}>
              <span className={styles.metaLabel}>签署人：</span>
              <span className={styles.metaValue}>
                {row.signer_name}
                {row.signer_id ? `（${row.signer_id}）` : ''}
              </span>
            </span>
            <span className={styles.metaItem}>
              <span className={styles.metaLabel}>发起：</span>
              <span className={styles.metaValue}>{fmt(row.created_at)}</span>
            </span>
            <span className={styles.metaItem}>
              <span className={styles.metaLabel}>{timeLabel}：</span>
              <span className={styles.metaValue}>{time}</span>
            </span>
          </span>
        </span>
      </summary>
      <div className={styles.recordDetail}>
        <SignatureDetail row={row} />
      </div>
    </details>
  )
}

function ListSkeleton() {
  return (
    <div aria-hidden="true">
      {[0, 1, 2].map((index) => (
        <div key={index} className={styles.skeletonRow}>
          <Skeleton active title={{ width: '36%' }} paragraph={{ rows: 1, width: ['64%'] }} />
        </div>
      ))}
    </div>
  )
}

export function MySignaturesList() {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)

  const params = { page, page_size: pageSize }
  const query = useQuery({
    queryKey: signatureKeys.mine(params),
    queryFn: () => fetchMySignatures(params),
    // 待签署的记录每次打开都要向签字服务刷新，不吃缓存
    staleTime: 0,
  })

  const rows = query.data?.items ?? []
  const total = query.data?.total ?? 0
  const loading = query.isPending
  const hasData = query.data != null

  let body: ReactNode
  if (query.isError && !hasData) {
    // 首屏失败：上面的 Alert 已说明原因，工具栏仍可点刷新
    body = null
  } else if (loading) {
    body = <ListSkeleton />
  } else if (rows.length === 0) {
    body = (
      <div className={styles.emptyWrap}>
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={(
            <span className={styles.emptyCopy}>
              <span className={styles.emptyTitle}>
                {total > 0 ? '这一页没有签字记录' : '还没有发起的签字'}
              </span>
              <span className={styles.emptyHint}>
                {total > 0 ? '请切换页码或刷新重试。' : '在业务页面发起签字后，记录会出现在这里。'}
              </span>
            </span>
          )}
        />
      </div>
    )
  } else {
    body = (
      <section className={styles.records} aria-label="签字记录">
        {rows.map((row) => <SignatureRow key={row.token} row={row} />)}
      </section>
    )
  }

  return (
    <div className={styles.page}>
      <div className={styles.ledger}>
        <div className={styles.toolbar}>
          <span className={styles.total}>
            {hasData ? `共 ${total} 条记录` : query.isError ? '签字记录' : '正在加载…'}
          </span>
          <Button
            type="text"
            size="small"
            icon={<ReloadOutlined />}
            loading={query.isFetching}
            className={styles.refresh}
            onClick={() => void query.refetch()}
          >
            刷新
          </Button>
        </div>
        {query.isError && (
          <div className={styles.alert}>
            <Alert type="error" showIcon title={query.error?.message || '签字记录加载失败'} />
          </div>
        )}
        {body}
        {hasData && total > 0 && (
          <div className={styles.footer}>
            <Pagination
              current={page}
              pageSize={pageSize}
              total={total}
              size="small"
              showSizeChanger
              onChange={(nextPage, nextSize) => {
                setPage(nextPage)
                setPageSize(nextSize)
              }}
            />
          </div>
        )}
      </div>
    </div>
  )
}
