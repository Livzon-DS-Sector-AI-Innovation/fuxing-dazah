'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { App, Card, Empty, Select, Tabs } from 'antd'
import { usePermission } from '@/hooks/usePermission'
import type { TitleReviewActivityListItem } from '@/types/hr'
import { fetchTitleActivities } from '@/actions/hr'
import PageHeader from '@/components/hr/PageHeader'
import { PageGuideButton } from '@/components/hr/shared/PageGuideButton'
import TitleReviewActivityTab from './TitleReviewActivityTab'
import TitleReviewApplicationTab from './TitleReviewApplicationTab'
import TitleReviewResultTab from './TitleReviewResultTab'

const STATUS_LABEL: Record<string, string> = {
  draft: '配置中',
  open: '申报中',
  reviewing: '评审中',
  closed: '已结束',
}

export default function TitleReviewClient() {
  const { message } = App.useApp()
  const { hasPermission } = usePermission()
  const [activities, setActivities] = useState<TitleReviewActivityListItem[]>([])
  const [selectedId, setSelectedId] = useState<string | undefined>()
  const [activeTab, setActiveTab] = useState('activity')

  const loadActivities = useCallback(() => {
    fetchTitleActivities({ page: 1, page_size: 100 })
      .then((d) => {
        const list = d?.data || []
        setActivities(list)
        setSelectedId((prev) => {
          // 刷新后原选中的活动可能已被删除：不在列表里就回退到第一个，
          // 否则「申报与评审/评审结果」页签仍指向已删活动
          if (prev && list.some((a) => a.id === prev)) return prev
          return list[0]?.id
        })
      })
      .catch((err: any) => message.error(err.message || '加载活动失败'))
  }, [message])

  useEffect(() => {
    loadActivities()
  }, [loadActivities])

  const selected = activities.find((a) => a.id === selectedId)

  // 纯评委（无管理/查看权限）引导到投票页面，避免看到一堆权限报错
  if (!hasPermission('hr:title:read')) {
    return (
      <div className="space-y-4">
        <PageHeader
          title="评审管理"
          description="您以评委身份进入，请前往「评审投票」页面完成投票任务。"
        />
        <Card>
          {/* 用 next/link 走客户端路由：原生 a 标签会触发整页刷新 */}
          <Link className="text-[var(--color-primary)]" href="/hr/title-judge">前往我的投票 →</Link>
        </Card>
      </div>
    )
  }

  const items = [
    {
      key: 'activity',
      label: '活动管理',
      children: (
        <TitleReviewActivityTab
          activities={activities}
          onRefresh={loadActivities}
          onSelectActivity={(id) => {
            setSelectedId(id)
            setActiveTab('applications')
          }}
        />
      ),
    },
    {
      key: 'applications',
      label: '申报与评审',
      disabled: !selectedId,
      children: selectedId ? (
        <TitleReviewApplicationTab activityId={selectedId} activityStatus={selected?.status} />
      ) : null,
    },
    {
      key: 'results',
      label: '评审结果',
      disabled: !selectedId,
      children: selectedId ? (
        <TitleReviewResultTab
          activityId={selectedId}
          canViewScores={hasPermission('hr:title:scores:read')}
        />
      ) : null,
    },
  ]

  return (
    <div className="space-y-4">
      <PageHeader
        title="评审管理"
        description="员工飞书审批申报（部门负责人→HR）→ 系统同步 → 评委内网匿名投票 → 票数判定 → 飞书通知结果"
        actions={<PageGuideButton />}
      />

      <Card>
        <div className="flex items-center gap-3 mb-4">
          <span className="text-[14px] text-[var(--color-steel)]">当前活动：</span>
          <Select
            style={{ width: 340 }}
            placeholder="选择评定活动"
            value={selectedId}
            onChange={setSelectedId}
            options={activities.map((a) => ({
              value: a.id,
              label: `${a.name}（${STATUS_LABEL[a.status] || a.status}）`,
            }))}
            notFoundContent={<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无活动，请先在“活动管理”中创建" />}
          />
        </div>
        <Tabs activeKey={activeTab} onChange={setActiveTab} items={items} />
      </Card>
    </div>
  )
}
