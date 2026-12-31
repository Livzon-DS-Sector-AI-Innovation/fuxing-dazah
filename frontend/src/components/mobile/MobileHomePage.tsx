'use client'

import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useQuery } from '@tanstack/react-query'
import { ArrowUpRight } from 'lucide-react'
import { IdentityQueryProvider } from '@/components/identity'
import { fetchCurrentUser } from '@/lib/api/identity'
import { mobileApps } from './mobileApps'
import type { MobileAppEntry } from './mobileApps'
import styles from './mobileHome.module.css'

const MobileIndexGlass = lazy(() => import('./MobileIndexGlass'))

interface MobileHomePageProps {
  /** 默认读取导航入口表；单独传入用于多入口滑动场景的预览与验收 */
  apps?: readonly MobileAppEntry[]
}

/**
 * 移动端导航页：所有移动端页面的统一入口，入口 /apps/<前缀> 经网关过渡页落到这里。
 * 和 COA 填报页一样在 (dashboard) 之外，根布局不带 Provider，React Query 的上下文在这里自己包。
 * 只读一个接口（当前登录人，取姓名），页面地址在网关只放通 GET。
 *
 * 视觉：浅色实验记录纸底 + 深墨蓝的 COA 单据卡，紫/薄荷/桃色只做功能强调。
 * 动效集中在一次“单据打印”式的入场、缓慢转动的刻度环和卡片按压反馈；
 * 多入口索引栏使用按需加载的玻璃透镜。
 * 多个入口时切换为原生横向滚动 + scroll-snap 的卡片组，当前卡从卡片堆里抬升回正。
 */
export function MobileHomePage({ apps = mobileApps }: MobileHomePageProps) {
  return (
    <IdentityQueryProvider>
      <MobileHomeContent apps={apps} />
    </IdentityQueryProvider>
  )
}

function MobileHomeContent({ apps }: { apps: readonly MobileAppEntry[] }) {
  // 读不到（加载中、失败）就只留「欢迎回来」，不另出错误提示
  const me = useQuery({
    queryKey: ['identity', 'me'],
    queryFn: fetchCurrentUser,
    staleTime: 5 * 60_000,
  })
  const name = me.isSuccess ? me.data.name : ''

  const deckRef = useRef<HTMLUListElement>(null)
  const [activeIndex, setActiveIndex] = useState(0)
  const multi = apps.length > 1
  const safeActiveIndex = Math.min(activeIndex, Math.max(0, apps.length - 1))

  // 滚动时连续把每张卡离“停靠位”的距离写成 --focus（1 在正中，0 在旁边）：
  // 原生滚动负责惯性和吸附，这里只改合成层属性，所以拖到一半卡片的抬升也是连续的。
  useEffect(() => {
    const deck = deckRef.current
    if (!deck || apps.length < 2) return undefined

    const slides = Array.from(deck.querySelectorAll<HTMLElement>('[data-slide]'))
    if (slides.length < 2) return undefined

    let base = 0
    let step = 1
    let current = -1
    let raf = 0

    const measure = () => {
      base = slides[0].offsetLeft
      step = Math.max(1, slides[1].offsetLeft - slides[0].offsetLeft)
    }

    const update = () => {
      raf = 0
      const scroll = deck.scrollLeft

      for (let index = 0; index < slides.length; index += 1) {
        const progress = (scroll - (base + index * step)) / step
        const focus = Math.min(1, Math.max(0, 1 - Math.abs(progress)))
        slides[index].style.setProperty('--focus', focus.toFixed(3))
      }

      const nearest = Math.min(
        slides.length - 1,
        Math.max(0, Math.round((scroll - base) / step)),
      )
      if (nearest !== current) {
        current = nearest
        setActiveIndex(nearest)
      }
    }

    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(update)
    }

    measure()
    schedule()

    deck.addEventListener('scroll', schedule, { passive: true })
    const resizeObserver = new ResizeObserver(() => {
      measure()
      schedule()
    })
    resizeObserver.observe(deck)

    return () => {
      if (raf) cancelAnimationFrame(raf)
      resizeObserver.disconnect()
      deck.removeEventListener('scroll', schedule)
    }
  }, [apps.length])

  const goTo = (index: number, behavior: ScrollBehavior) => {
    const deck = deckRef.current
    const slide = deck?.querySelectorAll<HTMLElement>('[data-slide]')[index]
    if (!deck || !slide) return
    deck.scrollTo({ left: slide.offsetLeft, behavior })
  }

  const handleMarkerClick = (index: number) => {
    const reduceMotion =
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
    goTo(index, reduceMotion ? 'auto' : 'smooth')
  }

  return (
    <div className={styles.page}>
      {/* 仪器刻度环：只做背景，压住右上角的留白 */}
      <span className={styles.dial} aria-hidden="true" />

      <header className={styles.masthead}>
        <span className={styles.brand}>
          <span className={styles.brandMark} aria-hidden="true">
            API
          </span>
          <span className={styles.brandName}>原料药工厂管理平台</span>
        </span>
        <span className={styles.context}>移动工作台</span>
      </header>

      <main className={styles.main}>
        <section className={styles.intro} aria-labelledby="mobile-home-greeting">
          {/* 姓名没读到时，把「欢迎回来」放大顶上，不留一块空白 */}
          <h1
            id="mobile-home-greeting"
            className={styles.heading}
            aria-label={name ? `欢迎回来，${name}` : '欢迎回来'}
            aria-live="polite"
          >
            {name ? (
              <>
                <span className={styles.welcome} aria-hidden="true">
                  欢迎回来
                </span>
                <span className={styles.greeting} aria-hidden="true">
                  {name}
                </span>
              </>
            ) : (
              <span className={styles.greeting} aria-hidden="true">
                欢迎回来
              </span>
            )}
          </h1>
        </section>

        <nav
          className={styles.apps}
          aria-label={
            multi
              ? `移动端功能，共 ${apps.length} 个，点击目录或左右滑动切换`
              : '移动端功能'
          }
        >
          <ul
            ref={deckRef}
            className={multi ? styles.deck : `${styles.deck} ${styles.deckSingle}`}
          >
            {apps.map(({ key, title, href, kicker, mark, label, action, roles }, index) => (
              <li
                key={key}
                data-slide
                data-active={safeActiveIndex === index ? '' : undefined}
                className={styles.slide}
              >
                {/* 整张单据卡是唯一入口：卡片内部不再放第二个可点元素 */}
                <Link
                  href={href}
                  className={styles.card}
                  aria-label={`${title}${
                    multi ? `，第 ${index + 1} 个，共 ${apps.length} 个` : ''
                  }：${roles.map((role) => `${role.who}${role.does}`).join('，')}`}
                  onFocus={(event) => {
                    if (multi && event.currentTarget.matches(':focus-visible')) {
                      goTo(index, 'auto')
                    }
                  }}
                >
                  <article className={styles.cardBody}>
                    <header className={styles.cardHead}>
                      <span className={styles.kicker}>{kicker}</span>
                      <span className={styles.barcode} aria-hidden="true" />
                    </header>

                    <h2 className={styles.title} aria-label={title}>
                      <span className={styles.titleClip} aria-hidden="true">
                        <span className={styles.titleMark}>{mark}</span>
                      </span>
                      <span className={styles.titleClip} aria-hidden="true">
                        <span className={styles.titleLabel}>{label}</span>
                      </span>
                    </h2>

                    <span className={styles.rule} aria-hidden="true" />

                    <ul className={styles.roles}>
                      {roles.map((role) => (
                        <li
                          key={role.who}
                          className={`${styles.role} ${
                            role.tone === 'mint' ? styles.roleMint : styles.rolePeach
                          }`}
                        >
                          <span className={styles.roleTag}>{role.who}</span>
                          <span className={styles.roleDoes}>{role.does}</span>
                        </li>
                      ))}
                    </ul>

                    <footer className={styles.cardFoot}>
                      <span className={styles.cardAction}>
                        <span>{action}</span>
                        <span className={styles.actionArrow}>
                          <ArrowUpRight size={18} strokeWidth={2.25} aria-hidden="true" />
                        </span>
                      </span>
                    </footer>
                  </article>
                </Link>
              </li>
            ))}
          </ul>

          {multi ? (
            <Suspense
              fallback={<div className={styles.indexGlassPlaceholder} aria-hidden="true" />}
            >
              <MobileIndexGlass
                apps={apps}
                activeIndex={safeActiveIndex}
                onSelect={handleMarkerClick}
              />
            </Suspense>
          ) : null}

          <p className={styles.srOnly} role="status">
            {multi ? `${apps[safeActiveIndex]?.title ?? ''}，第 ${safeActiveIndex + 1} 个，共 ${apps.length} 个` : ''}
          </p>
        </nav>
      </main>

      <footer className={styles.colophon}>
        <span>原料药工厂管理平台</span>
        <span>内部使用</span>
      </footer>
    </div>
  )
}
