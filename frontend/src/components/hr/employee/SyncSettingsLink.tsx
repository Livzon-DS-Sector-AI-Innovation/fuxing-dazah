'use client'

import Link from 'next/link'
import { useHasPermission } from '@/hooks/hr'
import styles from './employee.module.css'

/** 页头副标题里的「同步设置」入口：多维表格同步的配置在系统配置页，只有系统配置权限的人看得到 */
export function SyncSettingsLink() {
  const canManage = useHasPermission('hr:settings:manage')
  if (!canManage) return null
  return (
    <Link href="/hr/settings?section=sync" className={styles.subtitleLink}>
      同步设置
    </Link>
  )
}
