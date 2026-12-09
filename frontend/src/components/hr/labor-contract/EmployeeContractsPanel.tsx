'use client'

// 员工档案「劳动合同」页签（一人一事一档）：这位员工的历次合同（最新一份在最上面并默认展开）
// + 各份扫描件 + 归档状态，与「证件档案」页签并列，数据与合同台账同源。
// 展开一行即该份合同的电子档案区（版本 / 上传换版 / 原件预览下载 / 调阅记录）。

import { useCallback, useEffect, useState } from 'react'
import { App, Empty, Table } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { fetchEmployeeContracts } from '@/actions/hr'
import type { EmployeeContractsView, LaborContract } from '@/types/hr'
import ContractArchivePanel from './ContractArchivePanel'
import { ArchiveStatusTag, ContractCell, ContractStatusTag } from './ContractCells'
import styles from './laborContract.module.css'

export default function EmployeeContractsPanel({ employeeNumber }: { employeeNumber: string }) {
  const { message } = App.useApp()
  const [view, setView] = useState<EmployeeContractsView | null>(null)
  const [loading, setLoading] = useState(true)

  // 首次加载：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchEmployeeContracts(employeeNumber)
        if (!cancelled) setView(r.data)
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载劳动合同失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [employeeNumber])

  // 归档后的刷新（事件驱动）
  const load = useCallback(async () => {
    try {
      const r = await fetchEmployeeContracts(employeeNumber)
      setView(r.data)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '加载劳动合同失败')
    }
  }, [employeeNumber, message])

  // 最新一份排最上面（与合同详情里的「历次合同」同一顺序）
  const contracts = [...(view?.contracts || [])].reverse()
  const latest = contracts[0]

  const columns: ColumnsType<LaborContract> = [
    { title: '合同', key: 'contract', render: (_, c) => <ContractCell contract={c} /> },
    { title: '签订日', dataIndex: 'sign_date', width: 120, render: (v: string | null) => v || '—' },
    {
      title: '状态', key: 'status', width: 124,
      render: (_, c) => <ContractStatusTag status={c.status} label={c.status_label} />,
    },
    { title: '归档', key: 'archive', width: 100, render: (_, c) => <ArchiveStatusTag status={c.archive_status} /> },
  ]

  return (
    // 数据到了再挂表格：默认展开的是最新一份合同，首次渲染时就得有数据
    <Table<LaborContract>
      key={view ? 'ready' : 'loading'}
      rowKey="id"
      size="middle"
      loading={loading}
      pagination={false}
      dataSource={contracts}
      columns={columns}
      expandable={{
        defaultExpandedRowKeys: latest ? [latest.id] : [],
        expandedRowRender: (c) => (
          <div className={styles.expandBody}>
            <ContractArchivePanel
              contractId={c.id}
              archiveStatus={c.archive_status}
              canManage={!!view?.can_archive}
              canAccessFile={!!view?.can_access_file}
              onChanged={() => void load()}
            />
          </div>
        ),
      }}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这位员工还没有劳动合同记录" /> }}
    />
  )
}
