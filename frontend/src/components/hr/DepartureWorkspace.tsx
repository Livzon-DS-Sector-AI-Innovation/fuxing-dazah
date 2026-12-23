'use client'

// 离职管理页外壳：两个页签——离职台账（飞书离职人员管理表同步 + 补开证明）和离职合同台账。
// 网址参数 ?tab=contract 进来直接落在离职合同台账；旧的 ?stage= / ?case=（办理看板）已随看板一起停用。

import { useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { DepartureClient } from '@/components/hr'
import DepartureContractLedger from '@/components/hr/labor-contract/DepartureContractLedger'
import DepartureTabs, { type DepartureTabKey } from '@/components/hr/DepartureTabs'
import type { DepartureSyncInfo } from '@/components/hr/DepartureClient'

export default function DepartureWorkspace({ syncInfo }: { syncInfo?: DepartureSyncInfo }) {
  const searchParams = useSearchParams()
  const initialTab = searchParams.get('tab')
  const [tab, setTab] = useState<DepartureTabKey>(initialTab === 'contract' ? 'contract' : 'ledger')

  return (
    <DepartureTabs
      activeKey={tab}
      onChange={setTab}
      ledger={<DepartureClient initialRecords={[]} initialTotal={0} syncInfo={syncInfo} />}
      contract={<DepartureContractLedger />}
    />
  )
}
