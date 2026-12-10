'use client'

// 导入核对时的扫描件预览。默认放大「识别时实际读的那两块」——封面的姓名 / 身份证号、
// 第二页的合同期限——录入人员拿识别值和手写原文一对；也可以切到整页逐页看。
// 图片取回后用 blob URL 显示，点图片或「放大」按原始像素出图（可滚动），再点还原。

import { useEffect, useRef, useState } from 'react'
import { Button, Segmented, Spin } from 'antd'
import { fetchContractScanCrop, fetchContractScanPage } from '@/actions/hr'
import { base64ToObjectUrl } from '@/lib/hr'
import type { ContractScanRegion } from '@/types/hr'
import styles from './laborContract.module.css'

/** 取回一张图并显示；换了文件或区域重新取。失败只在这一格里提示 */
function ScanImage({ storageKey, page, rect, alt, caption }: {
  storageKey: string
  page: number
  /** 空 = 整页 */
  rect?: [number, number, number, number]
  alt: string
  caption: string
}) {
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [zoomed, setZoomed] = useState(false)
  const x0 = rect?.[0]
  const y0 = rect?.[1]
  const x1 = rect?.[2]
  const y1 = rect?.[3]

  useEffect(() => {
    let cancelled = false
    let url: string | null = null
    ;(async () => {
      try {
        const r = rect
          ? await fetchContractScanCrop(storageKey, page, rect)
          : await fetchContractScanPage(storageKey, page)
        url = base64ToObjectUrl(r.base64, 'image/jpeg')
        if (cancelled) window.URL.revokeObjectURL(url)
        else setSrc(url)
      } catch {
        if (!cancelled) setFailed(true)
      }
    })()
    return () => {
      cancelled = true
      if (url) window.URL.revokeObjectURL(url)
    }
    // rect 四个分量已拆成基本量：区域变了才重新取
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storageKey, page, x0, y0, x1, y1])

  const toggleZoom = () => setZoomed((value) => !value)

  return (
    <figure className={styles.scanFigure}>
      <figcaption className={styles.scanCaption}>
        <span>{caption}</span>
        {src && (
          <Button size="small" type="link" className={styles.rowAction} onClick={toggleZoom} aria-pressed={zoomed}>
            {zoomed ? '还原' : '放大'}
          </Button>
        )}
      </figcaption>
      <div className={`${styles.scanFrame} ${zoomed ? styles.scanFrameZoomed : ''}`}>
        {src ? (
          // blob URL 的位图，尺寸运行时才知道，不适用 next/image；键盘走右上角「放大」按钮
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={src}
            alt={alt}
            className={zoomed ? styles.scanImgZoomed : styles.scanImg}
            onClick={toggleZoom}
          />
        ) : failed ? (
          <div className={styles.scanHint}>这块图取不出来，请切到「整页」查看</div>
        ) : (
          <div className={styles.scanLoading}><Spin size="small" /></div>
        )}
      </div>
    </figure>
  )
}

/** 进入视口后才挂载子内容：整页模式下一份合同有十几页时不必一次全取回来。
 *  没有 IntersectionObserver 的环境直接渲染，不做二次探测 */
function InView({ children }: { children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const [inView, setInView] = useState(false)

  useEffect(() => {
    const node = ref.current
    if (!node || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setInView(true)
        observer.disconnect()
      }
    }, { rootMargin: '600px 0px' })
    observer.observe(node)
    return () => observer.disconnect()
  }, [])

  if (typeof IntersectionObserver === 'undefined') return <div ref={ref}>{children}</div>
  return <div ref={ref}>{inView ? children : null}</div>
}

export default function ContractScanPreview({ storageKey, pageCount, regions }: {
  storageKey: string
  pageCount: number
  /** 识别时实际读的区域（封面姓名 / 身份证号、合同期限）；识别没做成时可能没有 */
  regions?: { person?: ContractScanRegion; term?: ContractScanRegion } | null
}) {
  const [mode, setMode] = useState<'key' | 'pages'>('key')
  const person = regions?.person
  const term = regions?.term
  const hasKey = !!person || !!term
  // 至少有一块关键区域才值得停在「关键信息」上；否则直接看整页
  const showKey = mode === 'key' && hasKey
  const pages = Array.from({ length: pageCount }, (_, index) => index + 1)

  return (
    <div className={styles.scanPreview}>
      <div className={styles.scanPreviewBar}>
        <Segmented
          value={showKey ? 'key' : 'pages'}
          onChange={(value) => setMode(value === 'key' ? 'key' : 'pages')}
          options={[{ value: 'key', label: '关键信息', disabled: !hasKey }, { value: 'pages', label: '整页预览' }]}
          aria-label="预览方式"
        />
        <span className={styles.sectionMeta}>点图片或「放大」看原始像素，再点还原</span>
      </div>

      {showKey ? (
        <div className={styles.scanList}>
          {person && (
            <ScanImage
              storageKey={storageKey}
              page={person.page}
              rect={person.rect}
              alt="封面上的职工姓名与身份证号码"
              caption="封面 · 职工姓名 / 身份证号码"
            />
          )}
          {term && (
            <ScanImage
              storageKey={storageKey}
              page={term.page}
              rect={term.rect}
              alt="合同期限条款"
              caption={`第 ${term.page} 页 · 合同期限`}
            />
          )}
        </div>
      ) : (
        <div className={styles.scanList}>
          {pages.map((page) => (
            <InView key={page}>
              <ScanImage storageKey={storageKey} page={page} alt={`第 ${page} 页`} caption={`第 ${page} 页`} />
            </InView>
          ))}
        </div>
      )}
    </div>
  )
}
