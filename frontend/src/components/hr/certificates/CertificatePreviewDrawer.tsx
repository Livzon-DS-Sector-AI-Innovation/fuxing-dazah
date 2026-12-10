'use client'

// 证件原件预览抽屉：取回文件后用 blob URL 展示（PDF 走浏览器内置阅读器，图片直接显示，点一下按原始像素放大）。
// 原件属于敏感资料：只在明确点了「查看原件」时才取回，每取回一次后端记一条调阅记录——
// 所以打开详情抽屉时不自动预览。
// 台账行的「查看原件」和证件详情抽屉共用。

import { useEffect, useRef, useState } from 'react'
import { App, Button, Drawer, Empty, Spin } from 'antd'
import { DownloadOutlined, ZoomInOutlined, ZoomOutOutlined } from '@ant-design/icons'
import { downloadCertificateFile, previewCertificateFile } from '@/actions/hr'
import { base64ToObjectUrl, downloadBase64File } from '@/lib/hr'
import styles from './certificates.module.css'

export interface CertificatePreviewTarget {
  id: string
  filename: string
  contentType: string
  /** 抽屉标题，如「叶海斌 · 身份证（第 2 版）」 */
  title?: string
}

interface Loaded {
  kind: 'pdf' | 'image' | 'other'
  url: string
  name: string
}

/** 最近一次取回的结果；key = 证件 id，用来判断是不是当前要看的这份 */
type FetchState =
  | { key: string; ok: true; loaded: Loaded }
  | { key: string; ok: false }
  | null

export default function CertificatePreviewDrawer({ target, open, onClose, onAccessed }: {
  /** 最后一次要查看的证件：关闭后不清空（关闭动画期间还要显示它）；从没打开过是 null */
  target: CertificatePreviewTarget | null
  /** 抽屉是否开着 */
  open: boolean
  onClose: () => void
  /** 这次查看 / 下载记了调阅记录（调阅记录页签据此刷新） */
  onAccessed: () => void
}) {
  const { message } = App.useApp()
  const [state, setState] = useState<FetchState>(null)
  // 放大状态跟着证件走：换一份看时回到适应宽度
  const [zoom, setZoom] = useState<{ key: string; zoomed: boolean } | null>(null)
  const [downloading, setDownloading] = useState(false)
  const urlRef = useRef<string | null>(null)

  const release = () => {
    if (urlRef.current) window.URL.revokeObjectURL(urlRef.current)
    urlRef.current = null
  }

  // 每次打开、换了要看的文件就取回新文件（每取回一次后端记一条调阅记录）；blob URL 在换文件 / 卸载时释放。
  // 关闭时不取回：关闭动画期间接着显示上一次那一份，标题和内容不会先闪成空的
  useEffect(() => {
    if (!open || !target) return
    const key = target.id
    let cancelled = false
    ;(async () => {
      try {
        const r = await previewCertificateFile(target.id)
        const mime = target.contentType || 'application/octet-stream'
        const url = base64ToObjectUrl(r.base64, mime)
        if (cancelled) {
          // 已经切到别的文件：这份没人看了，立刻释放
          window.URL.revokeObjectURL(url)
          return
        }
        release()
        urlRef.current = url
        setState({
          key,
          ok: true,
          loaded: {
            kind: mime === 'application/pdf' ? 'pdf' : mime.startsWith('image/') ? 'image' : 'other',
            url,
            name: r.filename || target.filename,
          },
        })
        onAccessed()
      } catch (e) {
        if (cancelled) return
        setState({ key, ok: false })
        message.error(e instanceof Error ? e.message : '原件没有取回来')
      }
    })()
    return () => { cancelled = true }
    // message / onAccessed 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, target])

  useEffect(() => () => release(), [])

  const key = target?.id ?? null
  const current = state?.ok && key && state.key === key ? state.loaded : null
  const failed = !!key && !!state && !state.ok && state.key === key
  const loading = !!key && !current && !failed
  const zoomed = !!key && zoom?.key === key && zoom.zoomed

  const toggleZoom = () => {
    if (key) setZoom({ key, zoomed: !zoomed })
  }

  const close = () => {
    release()
    onClose()
  }

  const handleDownload = async () => {
    if (!target) return
    setDownloading(true)
    try {
      const r = await downloadCertificateFile(target.id)
      downloadBase64File(r.base64, r.filename || target.filename)
      onAccessed()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '下载失败')
    } finally {
      setDownloading(false)
    }
  }

  return (
    <Drawer
      open={open}
      onClose={close}
      size={820}
      // 可能从证件详情抽屉上再打开，要压在它上面
      zIndex={1010}
      title={target?.title ?? target?.filename ?? '证件原件'}
      destroyOnHidden
      extra={(
        <Button icon={<DownloadOutlined />} loading={downloading} onClick={() => void handleDownload()}>
          下载
        </Button>
      )}
    >
      {loading && (
        <div className={styles.previewStatus}>
          <Spin />
          <span>正在读取原件…</span>
        </div>
      )}
      {failed && <Empty description="原件没有取回来。关闭后重试；仍然不行说明文件缺失，请联系管理员。" className="py-16" />}
      {current?.kind === 'pdf' && (
        <iframe src={current.url} title="证件原件预览" className={styles.previewFrame} />
      )}
      {current?.kind === 'image' && (
        <>
          <div className={styles.previewBar}>
            <span className={styles.previewHint}>{zoomed ? '已放大到原始大小，可以拖动查看' : '点图片或「原始大小」放大查看小字'}</span>
            {/* 开关按钮：文字固定是「原始大小」，开 / 关靠 aria-pressed 和反白表示。
                文字跟着状态换成「适应宽度」的话，读屏会念成「适应宽度，已按下」，和实际状态正好相反 */}
            <button
              type="button"
              className={styles.chip}
              aria-pressed={zoomed}
              onClick={toggleZoom}
            >
              {zoomed ? <ZoomOutOutlined /> : <ZoomInOutlined />}
              原始大小
            </button>
          </div>
          <div className={styles.previewScroll}>
            {/* blob URL 的位图，尺寸运行时才知道，不适用 next/image；键盘走右上角的「原始大小」按钮 */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={current.url}
              alt={current.name}
              className={zoomed ? styles.previewImageZoomed : styles.previewImage}
              onClick={toggleZoom}
            />
          </div>
        </>
      )}
      {current?.kind === 'other' && (
        <Empty description="这个文件类型不能在线预览，请点右上角「下载」后查看" className="py-16" />
      )}
      <p className={styles.previewFoot}>每次查看、下载原件都会记入「调阅记录」。</p>
    </Drawer>
  )
}
