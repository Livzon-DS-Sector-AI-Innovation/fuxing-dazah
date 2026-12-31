'use client'

import GlassSurface, { GlassLens } from '@/components/GlassSurface'
import type { MobileAppEntry } from './mobileApps'
import styles from './mobileHome.module.css'

interface MobileIndexGlassProps {
  apps: readonly MobileAppEntry[]
  activeIndex: number
  onSelect: (index: number) => void
}

/** 多入口索引栏；拆成独立模块，单入口页面只在需要时加载 GlassSurface。 */
export default function MobileIndexGlass({
  apps,
  activeIndex,
  onSelect,
}: MobileIndexGlassProps) {
  return (
    <GlassSurface
      className={styles.indexGlass}
      width="100%"
      height={48}
      borderRadius={24}
      tint="auto"
      tintOpacity={0.62}
      frost={10}
      refraction={1}
      depth={20}
      zoom={1}
      dispersion={0}
      shine={1}
      lightAngle={0}
      shadow={0.35}
      saturation={1}
      brightness={1}
      elasticity={1}
      adaptive={false}
      followPointer={false}
      intro={false}
    >
      <div className={styles.index} role="group" aria-label="全部功能入口">
        {apps.map((app, index) => (
          <button
            key={app.key}
            type="button"
            className={styles.indexButton}
            aria-current={activeIndex === index ? 'true' : undefined}
            onClick={() => onSelect(index)}
          >
            {app.title}
          </button>
        ))}
      </div>
      <GlassLens
        control="segments"
        inset={2}
        value={activeIndex}
        onChange={onSelect}
      >
        <div className={styles.index} aria-hidden="true">
          {apps.map((app) => (
            <span key={app.key} className={styles.indexCopyItem}>
              {app.title}
            </span>
          ))}
        </div>
      </GlassLens>
    </GlassSurface>
  )
}
