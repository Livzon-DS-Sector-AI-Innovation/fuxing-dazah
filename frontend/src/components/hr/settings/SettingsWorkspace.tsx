'use client'

// 系统配置页外壳：左侧按「数据 / 提醒 / 业务流程 / 邮件」分组的导航 + 右侧当前分区的配置。
// 当前分区写进网址（?section=），编制页「尚未绑定定编数表」之类的提示可以深链过来。
// 看过的分区保持挂载（同 antd Tabs 的行为）：切到别的分区再回来，没保存的输入还在。
// 「多维表格同步」需要系统配置权限，没有该权限的人看不到这一项。

import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { usePathname, useSearchParams } from 'next/navigation'
import { useHasPermission } from '@/hooks/hr'
import type { EmployeeSyncConfig } from '@/types/hr'
import ContractRenewalSettings from './ContractRenewalSettings'
import DataManagement from './DataManagement'
import DeptAccessSettings from './DeptAccessSettings'
import EmployeeSyncSettings from './EmployeeSyncSettings'
import OffboardingSettings from './OffboardingSettings'
import ReminderSettings from './ReminderSettings'
import SmtpSettings from './SmtpSettings'
import styles from './settings.module.css'

type SectionKey = 'sync' | 'data' | 'dept-access' | 'reminder' | 'contract' | 'offboarding' | 'mail'

interface SectionDef {
  key: SectionKey
  group: string
  label: string
  /** 只有具备系统配置权限才出现在导航里 */
  syncOnly?: boolean
}

const SECTIONS: SectionDef[] = [
  { key: 'sync', group: '数据', label: '多维表格同步', syncOnly: true },
  { key: 'data', group: '数据', label: '数据管理' },
  { key: 'dept-access', group: '数据', label: '部门数据权限' },
  { key: 'reminder', group: '提醒', label: '转正与合同到期提醒' },
  { key: 'contract', group: '业务流程', label: '劳动合同续签' },
  { key: 'offboarding', group: '业务流程', label: '离职办理' },
  { key: 'mail', group: '邮件', label: '发件邮箱' },
]

const DEFAULT_SECTION: SectionKey = 'sync'

const readSection = (raw: string | null, allowed: SectionDef[]): SectionKey => {
  const fallback = allowed.some((s) => s.key === DEFAULT_SECTION) ? DEFAULT_SECTION : allowed[0].key
  return allowed.some((s) => s.key === raw) ? (raw as SectionKey) : fallback
}

interface SettingsWorkspaceProps {
  /** 服务端直取的同步配置，传给「多维表格同步」分区作初始值 */
  initialSyncConfig: EmployeeSyncConfig | null
}

export default function SettingsWorkspace({ initialSyncConfig }: SettingsWorkspaceProps) {
  const pathname = usePathname()
  const searchParams = useSearchParams()
  const canSync = useHasPermission('hr:settings:manage')
  const sections = canSync ? SECTIONS : SECTIONS.filter((s) => !s.syncOnly)
  const active = readSection(searchParams.get('section'), sections)

  // 看过的分区记下来，之后只隐藏不卸载
  const [mounted, setMounted] = useState<SectionKey[]>(() => [active])
  if (!mounted.includes(active)) setMounted([...mounted, active])

  const workspaceRef = useRef<HTMLDivElement>(null)
  const isFirstRun = useRef(true)
  // 切换分区后回到页头（页面由外层 main 滚动，长表单滚到一半切分区不该停在一半）
  useEffect(() => {
    if (isFirstRun.current) {
      isFirstRun.current = false
      return
    }
    workspaceRef.current?.closest('main')?.scrollTo({ top: 0 })
  }, [active])

  // 原生 pushState：Next 会同步到 useSearchParams，不触发一次服务端渲染
  const go = (key: SectionKey) => {
    const target = `${pathname}?section=${encodeURIComponent(key)}`
    if (window.location.search !== `?section=${encodeURIComponent(key)}`) {
      window.history.pushState(null, '', target)
    }
  }

  const handleNavClick = (event: MouseEvent<HTMLAnchorElement>, key: SectionKey) => {
    // 修饰键 / 中键交给浏览器（新标签页打开）
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    go(key)
  }

  const renderSection = (key: SectionKey): ReactNode => {
    switch (key) {
      case 'sync': return <EmployeeSyncSettings initialConfig={initialSyncConfig} />
      case 'data': return <DataManagement />
      case 'dept-access': return <DeptAccessSettings />
      case 'reminder': return <ReminderSettings />
      case 'contract': return <ContractRenewalSettings />
      case 'offboarding': return <OffboardingSettings />
      case 'mail': return <SmtpSettings />
    }
  }

  return (
    <div ref={workspaceRef} className={styles.workspace}>
      <div className={styles.layout}>
        <nav className={styles.nav} aria-label="配置分区">
          <ul className={styles.navList}>
            {sections.map((s, index) => {
              // 分组标题挂在每组第一项上，窄容器下整列收成一行时随之一并隐藏
              const startsGroup = index === 0 || sections[index - 1].group !== s.group
              return (
                <li key={s.key}>
                  {startsGroup && <span className={styles.navGroupTitle}>{s.group}</span>}
                  <a
                    href={`${pathname}?section=${encodeURIComponent(s.key)}`}
                    className={active === s.key ? `${styles.navItem} ${styles.navItemActive}` : styles.navItem}
                    aria-current={active === s.key ? 'location' : undefined}
                    onClick={(event) => handleNavClick(event, s.key)}
                  >
                    {s.label}
                  </a>
                </li>
              )
            })}
          </ul>
        </nav>

        <div className={styles.content}>
          {mounted.map((key) => (
            <div key={key} hidden={key !== active}>
              {renderSection(key)}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
