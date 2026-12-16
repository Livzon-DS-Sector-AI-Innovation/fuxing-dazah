import type { ReactNode } from 'react'

import styles from './settings.module.css'

interface SettingsSectionProps {
  title: string
  /** 一句话说清这个分区管什么 */
  description?: ReactNode
  /** 标题行右侧的操作（刷新等） */
  actions?: ReactNode
  children: ReactNode
}

/** 配置分区的外壳：标题 + 一句话说明 + 内容（若干面板） */
export default function SettingsSection({ title, description, actions, children }: SettingsSectionProps) {
  return (
    <section aria-label={title}>
      <header className={styles.sectionHead}>
        <div>
          <h2 className={styles.sectionTitle}>{title}</h2>
          {description && <p className={styles.sectionDesc}>{description}</p>}
        </div>
        {actions && <div className={styles.panelActions}>{actions}</div>}
      </header>
      {children}
    </section>
  )
}
