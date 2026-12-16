'use client'

// 证件资料库：页签外壳 + 跨页签共用的抽屉。
// 四个页签各管各的数据——证件台账、缺件清单、调阅记录、应交配置；切走的页签保持挂载，
// 回来时筛选条件和滚动位置都还在。
// 缺件清单在外层整份加载：页签上的人数、应交配置里的「目前未交」都用它。
// 证件详情抽屉和原件预览抽屉挂在外层：台账点行、缺件清单点人、调阅记录点人都开到同一处。

import { useCallback, useEffect, useState } from 'react'
import { App, Tabs, type TabsProps } from 'antd'
import { fetchMissingCertificates } from '@/actions/hr'
import { useHasPermission, useHrFilterOptions } from '@/hooks/hr'
import type { MissingCertificateItem } from '@/types/hr'
import CertificateAccessLogsTab from './CertificateAccessLogsTab'
import CertificateDetailDrawer, { type CertificateDetailTarget } from './CertificateDetailDrawer'
import CertificateLedgerTab from './CertificateLedgerTab'
import CertificatePreviewDrawer, { type CertificatePreviewTarget } from './CertificatePreviewDrawer'
import CertificateRequirementsTab from './CertificateRequirementsTab'
import MissingCertificatesTab from './MissingCertificatesTab'
import { useDrawerTarget } from './useDrawerTarget'

type TabKey = 'ledger' | 'missing' | 'logs' | 'reqs'

export default function CertificatesLedgerClient() {
  const { message } = App.useApp()
  // 水合安全的权限判断：应交配置、调阅记录两个页签按权限出现
  const canManage = useHasPermission('hr:certificate:manage')
  const canAudit = useHasPermission('hr:certificate:audit')
  // 部门下拉取员工档案里部门的现有取值：筛选的就是员工身上的部门字段
  const { filterOptions } = useHrFilterOptions()
  const departments = filterOptions.department ?? []

  const [activeTab, setActiveTab] = useState<TabKey>('ledger')

  // 缺件清单整份：null = 还在加载或没加载出来（见 missingFailed）
  const [missing, setMissing] = useState<MissingCertificateItem[] | null>(null)
  const [missingFailed, setMissingFailed] = useState(false)
  const [missingTick, setMissingTick] = useState(0)

  // 抽屉的「开着」和「显示哪一份」分开存（见 useDrawerTarget）
  const detail = useDrawerTarget<CertificateDetailTarget>()
  const preview = useDrawerTarget<CertificatePreviewTarget>()
  // 台账重拉计数（详情抽屉里更正 / 删除之后）与调阅记录重拉计数（每次查看 / 下载 / 更正之后）
  const [ledgerTick, setLedgerTick] = useState(0)
  const [accessTick, setAccessTick] = useState(0)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchMissingCertificates()
        if (cancelled) return
        setMissing(r.data || [])
        setMissingFailed(false)
      } catch (e) {
        if (cancelled) return
        setMissing(null)
        setMissingFailed(true)
        message.error(e instanceof Error ? e.message : '加载缺件清单失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [missingTick])

  const reloadMissing = useCallback(() => setMissingTick((n) => n + 1), [])
  const reloadLedger = useCallback(() => setLedgerTick((n) => n + 1), [])
  const markAccessed = useCallback(() => setAccessTick((n) => n + 1), [])

  // 页签上的人数 = 还缺证件的员工数（后端按员工 × 类别逐行给）
  const missingPeople = missing ? new Set(missing.map((m) => m.employee_id)).size : null

  const items: TabsProps['items'] = [
    {
      key: 'ledger',
      label: '证件台账',
      children: (
        <CertificateLedgerTab
          departments={departments}
          canManage={canManage}
          refreshSeq={ledgerTick}
          onChanged={markAccessed}
          onImported={() => { markAccessed(); reloadMissing() }}
          onOpenDetail={detail.openWith}
          onOpenPreview={preview.openWith}
        />
      ),
    },
    {
      key: 'missing',
      label: `缺件清单${missingPeople !== null ? `（${missingPeople} 人）` : ''}`,
      children: (
        <MissingCertificatesTab
          missing={missing}
          failed={missingFailed}
          departments={departments}
          onRetry={reloadMissing}
          onOpenDetail={detail.openWith}
        />
      ),
    },
    // 调阅记录涉及原件流向，只对有审计权限的人显示
    ...(canAudit ? [{
      key: 'logs',
      label: '调阅记录',
      children: (
        <CertificateAccessLogsTab
          active={activeTab === 'logs'}
          refreshSeq={accessTick}
          onOpenDetail={detail.openWith}
        />
      ),
    }] : []),
    ...(canManage ? [{
      key: 'reqs',
      label: '应交配置',
      children: (
        <CertificateRequirementsTab missing={missing} onChanged={reloadMissing} />
      ),
    }] : []),
  ]

  return (
    <div className="flex flex-col gap-4">
      <Tabs
        activeKey={activeTab}
        onChange={(key) => setActiveTab(key as TabKey)}
        // 常驻：切回来时筛选条件和滚动位置都还在
        destroyOnHidden={false}
        items={items}
      />

      <CertificateDetailDrawer
        target={detail.target}
        open={detail.open}
        seq={detail.seq}
        canManage={canManage}
        onClose={detail.close}
        onChanged={reloadLedger}
        onRemoved={() => { reloadLedger(); reloadMissing() }}
        onAccessed={markAccessed}
      />

      <CertificatePreviewDrawer
        target={preview.target}
        open={preview.open}
        onClose={preview.close}
        onAccessed={markAccessed}
      />
    </div>
  )
}
