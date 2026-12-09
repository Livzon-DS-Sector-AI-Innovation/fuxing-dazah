'use client'

// 劳动合同页的页签外壳（客户端组件：要读网址参数）。
// 两个页签是同一批合同的两个看法：「在职合同台账」管办理（流程走到哪、下一步做什么），
// 「电子档案库」管扫描件（归没归档、还差谁的）。页签常驻（切回来筛选、页码都还在），
// 用刷新计数互相通知；?todo=<口径> 进来就筛在某个环节（人事看板的待办栏用），不带参数进来看到全部合同。
// 页签行右侧放当前页签的操作（录入 / 导入、导出补扫清单 / 批量挂接），筛选行只留筛选。

import { useRef, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { Button, Space, Tabs } from 'antd'
import { DownloadOutlined, FileAddOutlined, InboxOutlined, UploadOutlined } from '@ant-design/icons'
import { useHasPermission } from '@/hooks/hr'
import type { ContractTodoKey } from '@/types/hr'
import ContractArchiveClient, { type ContractArchiveHandle } from './ContractArchiveClient'
import ContractLedgerClient, { type ContractLedgerHandle } from './ContractLedgerClient'

const TODO_KEYS: ContractTodoKey[] = [
  'attention', 'pending_dept_approval', 'to_renew', 'to_stamp', 'to_deliver', 'to_archive',
  'pending_renewal', 'expired_unrenewed',
]

type TabKey = 'ledger' | 'archive'

export default function ContractWorkspace() {
  const searchParams = useSearchParams()
  const canManage = useHasPermission('hr:contract:manage')
  const [tab, setTab] = useState<TabKey>('ledger')
  const [ledgerRefresh, setLedgerRefresh] = useState(0)
  const [archiveRefresh, setArchiveRefresh] = useState(0)
  // 电子档案库的「批量挂接」只对全量数据范围（HR）开放，由档案库读完概览后回传
  const [archiveHr, setArchiveHr] = useState(false)
  const [exporting, setExporting] = useState(false)
  const ledgerRef = useRef<ContractLedgerHandle>(null)
  const archiveRef = useRef<ContractArchiveHandle>(null)

  const todo = searchParams.get('todo')
  const initialTodo = todo && TODO_KEYS.includes(todo as ContractTodoKey) ? (todo as ContractTodoKey) : undefined

  const handleExport = async () => {
    setExporting(true)
    try {
      await archiveRef.current?.exportUnarchivedList()
    } finally {
      setExporting(false)
    }
  }

  const actions = tab === 'ledger' ? (
    canManage && (
      <Space>
        <Button icon={<UploadOutlined />} onClick={() => ledgerRef.current?.openImport()}>
          Excel导入
        </Button>
        <Button type="primary" icon={<FileAddOutlined />} onClick={() => ledgerRef.current?.openCreate()}>
          录入合同
        </Button>
      </Space>
    )
  ) : (
    archiveHr && (
      <Space>
        <Button icon={<DownloadOutlined />} loading={exporting} onClick={() => void handleExport()}>
          导出补扫清单
        </Button>
        <Button type="primary" icon={<InboxOutlined />} onClick={() => archiveRef.current?.openBatchImport()}>
          批量挂接
        </Button>
      </Space>
    )
  )

  return (
    <Tabs
      activeKey={tab}
      onChange={(key) => setTab(key as TabKey)}
      tabBarExtraContent={actions}
      // 常驻：在档案库归档后切回台账，「归档」列靠刷新计数更新，不必重新挂载丢掉筛选
      destroyOnHidden={false}
      items={[
        {
          key: 'ledger',
          label: '在职合同台账',
          children: (
            // 深链口径变了（如从看板待办栏再点进来）就按新口径重置这份台账
            <ContractLedgerClient
              key={initialTodo ?? 'default'}
              ref={ledgerRef}
              refreshKey={ledgerRefresh}
              initialTodo={initialTodo}
              onChanged={() => setArchiveRefresh((n) => n + 1)}
            />
          ),
        },
        {
          key: 'archive',
          label: '电子档案库',
          children: (
            <ContractArchiveClient
              ref={archiveRef}
              refreshKey={archiveRefresh}
              onHrChange={setArchiveHr}
              onChanged={() => setLedgerRefresh((n) => n + 1)}
            />
          ),
        },
      ]}
    />
  )
}
