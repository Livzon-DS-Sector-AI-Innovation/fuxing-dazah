'use client'

import { useQuery } from '@tanstack/react-query'
import { App, Button, Spin, Timeline } from 'antd'
import type { TimelineItemProps } from 'antd'
import { DownloadOutlined, ExclamationCircleFilled } from '@ant-design/icons'
import { downloadCoaRenderFile, fetchCoaRenders, fetchCoaReportLogs } from '@/lib/api/qa'
import type { CoaRenderRecord, CoaReport } from '@/types/qa'
import { formatVerifyTime } from './coaVerifyModel'
import { saveBlob } from './CoaVerifyModal'
import {
  buildHistoryNodes,
  changeRows,
  LOG_META,
  logSummary,
  type HistoryNode,
  type RenderAction,
  type RenderNode,
} from './coaReportHistoryModel'
import styles from './CoaReportHistory.module.css'

/** 留档分页大小：接口上限 200。历史气泡取全量，不能只看第一页把最早的出具记录截掉。 */
const RENDER_HISTORY_PAGE_SIZE = 200

async function fetchAllRenders(reportId: string): Promise<CoaRenderRecord[]> {
  const first = await fetchCoaRenders({
    report_id: reportId,
    page_size: RENDER_HISTORY_PAGE_SIZE,
  })
  const items = [...first.items]
  const pages = Math.ceil(first.total / RENDER_HISTORY_PAGE_SIZE)
  for (let page = 2; page <= pages; page += 1) {
    const next = await fetchCoaRenders({
      report_id: reportId,
      page,
      page_size: RENDER_HISTORY_PAGE_SIZE,
    })
    items.push(...next.items)
  }
  return items
}

/** 留档节点的标题：出具 / 重开 / 同号再次出具（重复打印、下载）。 */
const RENDER_LABEL: Record<RenderAction, string> = {
  issue: '出具',
  reissue: '重开',
  repeat: '再次出具',
}

/** 操作人和时间各占一格并排，不拼成一串。 */
function NodeMeta({ node }: { node: HistoryNode }) {
  return (
    <div className={styles.meta}>
      <span>{node.actor ?? '—'}</span>
      <time dateTime={node.at}>{formatVerifyTime(node.at)}</time>
    </div>
  )
}

function nodeItem(node: HistoryNode, onDownload: (node: RenderNode) => void): TimelineItemProps {
  if (node.kind === 'render') {
    return {
      color: 'green',
      content: (
        <div className={styles.node}>
          <div className={styles.title}>
            <span>{RENDER_LABEL[node.action]}</span>
            <span className={styles.serial}>{node.serialNo ?? '未写入流水号'}</span>
            <Button
              className={styles.download}
              type="link"
              size="small"
              icon={<DownloadOutlined />}
              onClick={() => onDownload(node)}
            >
              下载原件
            </Button>
          </div>
          <NodeMeta node={node} />
        </div>
      ),
    }
  }
  const meta = LOG_META[node.log.action]
  const summary = logSummary(node.log)
  const { rows, hidden } = changeRows(node.log)
  return {
    color: meta?.color ?? 'gray',
    content: (
      <div className={styles.node}>
        <div className={styles.title}>
          <span>{meta?.label ?? node.log.action}</span>
          {summary && <span className={styles.summary}>{summary}</span>}
        </div>
        <NodeMeta node={node} />
        {rows.length > 0 && (
          <dl className={styles.changes}>
            {rows.map((row) => (
              <div key={row.label} className={styles.change}>
                <dt>{row.label}</dt>
                <dd>
                  <span className={styles.before}>{row.before}</span>
                  <span aria-hidden="true">→</span>
                  <span className={styles.after}>{row.after}</span>
                </dd>
              </div>
            ))}
          </dl>
        )}
        {hidden > 0 && <div className={styles.more}>另有 {hidden} 处没列出</div>}
      </div>
    ),
  }
}

/**
 * 一份登记的历史气泡内容：出具留档（带每次的流水号、可下载原件）与修改记录
 * （谁在什么时候登记/编辑/作废、逐格改了什么）合成一条时间线，新的在前。
 * 出具看留档接口，修改看记录自己的日志接口，两者按时间归并。
 */
export function CoaReportHistory({ report }: { report: CoaReport }) {
  const { message } = App.useApp()
  const renders = useQuery({
    queryKey: ['qa', 'coa', 'renders', 'report', report.id],
    queryFn: () => fetchAllRenders(report.id),
  })
  const logs = useQuery({
    queryKey: ['qa', 'coa', 'logs', report.id],
    queryFn: () => fetchCoaReportLogs(report.id),
  })
  const download = async (node: RenderNode) => {
    try {
      saveBlob(await downloadCoaRenderFile(node.recordId), node.filename)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '下载系统原件失败')
    }
  }

  const loading = renders.isPending || logs.isPending
  const failed = renders.isError || logs.isError
  const nodes = renders.data && logs.data ? buildHistoryNodes(renders.data, logs.data) : null

  return (
    <div className={styles.wrap}>
      {loading && (
        <div className={styles.state}>
          <Spin size="small" />
          <span>正在读取历史</span>
        </div>
      )}
      {!loading && failed && (
        <div className={styles.state} role="alert">
          <ExclamationCircleFilled className={styles.errorIcon} />
          <span className={styles.errorText}>历史读取失败</span>
          <Button
            size="small"
            onClick={() => {
              void renders.refetch()
              void logs.refetch()
            }}
          >
            重试
          </Button>
        </div>
      )}
      {nodes && nodes.length === 0 && <div className={styles.state}>这条登记还没有历史</div>}
      {nodes && nodes.length > 0 && (
        <Timeline items={nodes.map((node) => nodeItem(node, download))} />
      )}
    </div>
  )
}
