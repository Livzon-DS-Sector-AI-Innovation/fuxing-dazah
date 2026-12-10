'use client'

// 调阅记录：谁在什么时候查看、下载、上传、更正、删除过哪份证件，供有审计权限的人核对原件的流向。
// 记录只增不改：每次页签被看到时重拉当前页（别处刚查看过的原件要及时出现在这里）。
// 点员工打开这个人的证件夹；原件本身不在这里重复显示。

import { useEffect, useState } from 'react'
import { Button, Empty, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { fetchCertificateAccessLogs } from '@/actions/hr'
import {
  CERTIFICATE_CATEGORY_LABELS,
  type CertificateAccessLog,
  type CertificateCategory,
} from '@/types/hr'
import { PersonCell, ToneTag } from '../labor-contract/ContractCells'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import type { CertificateDetailTarget } from './CertificateDetailDrawer'
import styles from './certificates.module.css'

/** 操作的文字：接口给的是动作名，界面上说人话 */
const ACTION_LABELS: Record<string, string> = {
  certificate_view: '查看原件',
  certificate_download: '下载',
  certificate_upload: '上传',
  certificate_update: '更正',
  certificate_delete: '删除',
  certificate_view_self: '本人查看（飞书机器人）',
}

const PAGE_SIZE = 20

interface Props {
  /** 页签是否在前台：只在被看到时取数，离开后不白刷 */
  active: boolean
  /** 页面里发生过查看 / 下载 / 更正等操作后的计数：变了就重拉 */
  refreshSeq: number
  onOpenDetail: (target: CertificateDetailTarget) => void
}

export default function CertificateAccessLogsTab({ active, refreshSeq, onOpenDetail }: Props) {
  const [logs, setLogs] = useState<CertificateAccessLog[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  // 屏上这批数据对应的查询条件；null = 还没加载过
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  // 加载失败不能显示成「还没有记录」：单独记下来，表格里说明并给重试
  const [failed, setFailed] = useState(false)
  // 刷新按钮：条件不变也要重拉
  const [refreshTick, setRefreshTick] = useState(0)

  // 正在加载 = 页签在前台、且屏上数据对应的条件已不是当前条件（翻页 / 刷新 / 别处有过操作）。
  // 条件一变渲染时就是「加载中」，不用在 effect 里同步 setLoading(true)
  const queryKey = JSON.stringify([page, refreshSeq, refreshTick])
  const loading = active && loadedKey !== queryKey

  // 页签激活、翻页、别处有过操作 → 重拉当前页。setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    if (!active) return
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchCertificateAccessLogs({ page, page_size: PAGE_SIZE })
        if (cancelled) return
        setLogs(r.data || [])
        setTotal(r.meta?.total ?? 0)
        setFailed(false)
      } catch {
        if (!cancelled) setFailed(true)
      } finally {
        if (!cancelled) setLoadedKey(queryKey)
      }
    })()
    return () => { cancelled = true }
  }, [active, page, refreshSeq, refreshTick, queryKey])

  const columns: ColumnsType<CertificateAccessLog> = [
    {
      title: '时间',
      key: 'time',
      width: 168,
      // 同一分钟里常有连续几条操作，精确到秒
      render: (_, r) => <span className={styles.cellNum}>{dayjs(r.created_at).format('YYYY-MM-DD HH:mm:ss')}</span>,
    },
    {
      title: '操作',
      key: 'action',
      width: 190,
      // 只有删除要留神，其余都是日常动作：不逐行上色
      render: (_, r) => (r.action === 'certificate_delete'
        ? <ToneTag tone="risk">{ACTION_LABELS[r.action] ?? r.action}</ToneTag>
        : <span>{ACTION_LABELS[r.action] ?? r.action}</span>),
    },
    {
      title: '员工',
      key: 'employee',
      width: 240,
      render: (_, r) => {
        const employeeId = r.employee_id
        if (!employeeId || !r.employee_name) return <span className={styles.cellMuted}>—</span>
        return (
          <PersonCell
            name={r.employee_name}
            onOpen={() => onOpenDetail({ employeeId })}
          />
        )
      },
    },
    {
      title: '证件',
      key: 'certificate',
      render: (_, r) => {
        if (!r.category) return <span className={styles.cellMuted}>—</span>
        return (
          <span className={styles.cellLine}>
            <span className={styles.cellMain}>{CERTIFICATE_CATEGORY_LABELS[r.category as CertificateCategory] || r.category}</span>
            {r.version_no != null && <span className={styles.cellCode}>第 {r.version_no} 版</span>}
          </span>
        )
      },
    },
    {
      title: '操作人',
      key: 'operator',
      width: 220,
      // user_id 为空 = 飞书机器人通道（员工本人查自己的证件）；有 ID 但查不到用户 = 用户已被删除
      render: (_, r) => (r.user_name || (r.user_id ? `已删除的用户（${r.user_id.slice(0, 8)}）` : '机器人通道')),
    },
  ]

  const emptyDescription = failed ? '调阅记录没有加载出来。' : '还没有调阅记录。'

  return (
    <div className="flex flex-col gap-4">
      <div className={styles.toolbar}>
        <p className={styles.toolbarNote}>
          每次查看、下载证件原件，以及上传、更正、删除，都会记在这里。点员工姓名可以打开这个人的证件夹。
        </p>
        <Tooltip title="刷新">
          <Button
            aria-label="刷新调阅记录"
            icon={<ReloadOutlined />}
            onClick={() => setRefreshTick((n) => n + 1)}
          />
        </Tooltip>
      </div>

      <div className={styles.table}>
        <Table<CertificateAccessLog>
          rowKey="id"
          size="middle"
          sticky={STICKY_HEADER}
          loading={loading}
          columns={columns}
          // 失败时不拿上一次的数据冒充最新结果
          dataSource={failed ? [] : logs}
          scroll={{ x: 900 }}
          locale={{
            emptyText: loading ? null : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyDescription}>
                {failed && <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>}
              </Empty>
            ),
          }}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total,
            showSizeChanger: false,
            showTotal: (t) => `共 ${t} 条`,
            onChange: setPage,
          }}
        />
      </div>
    </div>
  )
}
